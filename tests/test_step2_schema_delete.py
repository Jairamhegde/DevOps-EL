"""Unit tests for Step 2: UTC helpers, schema migrations, outbox enqueue, and delete route."""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

os.environ.setdefault("SECRET_KEY", "unit-test-secret-key")
os.environ["ADMIN_EMAILS"] = "admin@campus.edu"
if not os.environ.get("DATABASE_URL"):
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="lf-step2-"), "step2.db")

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import app as portal  # noqa: E402
import db_common  # noqa: E402


class TestUtcHelpers(unittest.TestCase):
    def test_utc_now_format_and_roundtrip(self):
        stamp = db_common.utc_now()
        parsed = db_common.parse_utc(stamp)
        self.assertEqual(parsed.tzinfo, timezone.utc)
        self.assertEqual(parsed.strftime(db_common.UTC_FMT), stamp)

    def test_utc_after_offsets_properly(self):
        base = "2026-12-01 10:00:00"
        self.assertEqual(db_common.utc_after(172800, base=base), "2026-12-03 10:00:00")
        self.assertEqual(db_common.utc_after(60, base=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)),
                         "2026-12-01 10:01:00")

    def test_parse_utc_handles_iso_z_and_empty(self):
        self.assertIsNone(db_common.parse_utc(""))
        self.assertIsNone(db_common.parse_utc(None))
        dt = db_common.parse_utc("2026-12-01T10:30:45Z")
        self.assertEqual((dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second),
                         (2026, 12, 1, 10, 30, 45))


class TestSchemaAndOutboxMigrations(unittest.TestCase):
    def test_legacy_sqlite_migrates_new_columns_and_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "legacy.db")
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE users (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    name          TEXT NOT NULL,
                    email         TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_admin      INTEGER NOT NULL DEFAULT 0,
                    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE items (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    type        TEXT NOT NULL,
                    name        TEXT NOT NULL,
                    description TEXT NOT NULL,
                    location    TEXT NOT NULL,
                    contact     TEXT NOT NULL,
                    resolved    INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "INSERT INTO items (type, name, description, location, contact)"
                " VALUES ('lost', 'Old keys', 'Silver', 'Block A', 'x@campus.edu')"
            )
            conn.commit()
            conn.close()

            db_common.init_sqlite_schema(db_path)

            conn = sqlite3.connect(db_path)
            item_cols = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            row = conn.execute("SELECT name, pod_name, pod_state, pod_error, deleted_at FROM items").fetchone()
            conn.close()

            self.assertTrue({"pod_name", "pod_state", "pod_error", "deleted_at"}.issubset(item_cols))
            self.assertTrue({"notification_jobs", "notification_deliveries"}.issubset(tables))
            self.assertEqual(row, ("Old keys", "", "none", "", None))

    def test_enqueue_notification_job_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "outbox.db")
            db_common.init_sqlite_schema(db_path)
            db = db_common.open_connection(db_path=db_path)
            db.execute(
                "INSERT INTO items (type, name, description, location, contact) VALUES ('lost', 'Bag', 'Red', 'Lab', '')"
            )
            item_id = db.execute("SELECT id FROM items").fetchone()["id"]
            first = db_common.enqueue_notification_job(db, item_id, "created", 0, now="2026-12-01 00:00:00")
            second = db_common.enqueue_notification_job(db, item_id, "created", 0, now="2026-12-01 00:00:05")
            db.commit()
            count = db.execute("SELECT COUNT(*) AS c FROM notification_jobs").fetchone()["c"]
            db.close()

            self.assertTrue(first)
            self.assertFalse(second)
            self.assertEqual(count, 1)


class TestDeleteAndResolveRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "routes.db")
        self.patches = [
            patch.object(portal, "USE_PG", False),
            patch.object(portal, "DB_PATH", self.db_path),
            patch.object(portal, "ADMIN_EMAILS", {"admin@campus.edu"}),
        ]
        for p in self.patches:
            p.start()
        portal.init_db()
        portal.app.config["TESTING"] = True
        self.client = portal.app.test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _token(self):
        self.client.get("/")
        with self.client.session_transaction() as sess:
            return sess["csrf_token"]

    def _post(self, path, data=None):
        payload = dict(data or {})
        payload["csrf_token"] = self._token()
        return self.client.post(path, data=payload)

    def _register(self, name="Asha", email="asha@campus.edu", password="password123"):
        return self._post("/register", {"name": name, "email": email, "password": password, "phone": ""})

    def _create_lost(self, name="Umbrella"):
        resp = self._post("/report", {"name": name, "description": "Black", "location": "Library"})
        self.assertEqual(resp.status_code, 302)
        db = portal.connect()
        row = db.execute("SELECT * FROM items ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        return row["id"]

    def test_report_enqueues_created_notification_job_with_utc_timestamp(self):
        self._register()
        item_id = self._create_lost("Watch")
        db = portal.connect()
        job = db.execute("SELECT * FROM notification_jobs WHERE item_id = ?", (item_id,)).fetchone()
        item = db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        db.close()
        self.assertIsNotNone(job)
        self.assertEqual(job["event_type"], "created")
        self.assertEqual(job["reminder_seq"], 0)
        self.assertEqual(job["status"], "pending")
        self.assertIsNotNone(db_common.parse_utc(item["created_at"]))

    def test_delete_requires_login_csrf_and_ownership(self):
        self._register()
        item_id = self._create_lost("Keys")

        # Missing CSRF rejected
        r_no_csrf = self.client.post(f"/items/{item_id}/delete")
        self.assertEqual(r_no_csrf.status_code, 400)

        # Anonymous redirected to login
        self._post("/logout")
        r_anon = self._post(f"/items/{item_id}/delete")
        self.assertEqual(r_anon.status_code, 302)
        self.assertIn("/login", r_anon.headers["Location"])

        # Other user gets 403
        self._register(name="Ben", email="ben@campus.edu")
        r_other = self._post(f"/items/{item_id}/delete")
        self.assertEqual(r_other.status_code, 403)

    def test_owner_delete_soft_deletes_cancels_jobs_and_keeps_pod_state(self):
        self._register()
        item_id = self._create_lost("Bottle")

        # Simulate an active pod attached to this item
        db = portal.connect()
        db.execute("UPDATE items SET pod_name = 'lf-item-1-abc123', pod_state = 'created' WHERE id = ?", (item_id,))
        db.commit()
        db.close()

        r = self._post(f"/items/{item_id}/delete")
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("Bottle", self.client.get("/").get_data(as_text=True))

        db = portal.connect()
        item = db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        job = db.execute("SELECT * FROM notification_jobs WHERE item_id = ?", (item_id,)).fetchone()
        db.close()
        self.assertIsNotNone(item["deleted_at"])
        self.assertEqual(item["pod_name"], "lf-item-1-abc123")
        self.assertEqual(item["pod_state"], "pending_delete")
        self.assertEqual(job["status"], "cancelled")

        # Double delete and resolve on deleted item return 404
        self.assertEqual(self._post(f"/items/{item_id}/delete").status_code, 404)
        self.assertEqual(self._post(f"/items/{item_id}/resolve").status_code, 404)

    def test_admin_can_delete_other_users_item(self):
        self._register()
        item_id = self._create_lost("Notebook")
        self._post("/logout")
        self._register(name="Admin", email="admin@campus.edu")
        self.assertEqual(self._post(f"/items/{item_id}/delete").status_code, 302)
        self.assertNotIn("Notebook", self.client.get("/").get_data(as_text=True))

    def test_resolve_cancels_pending_jobs(self):
        self._register()
        item_id = self._create_lost("ID Card")
        self.assertEqual(self._post(f"/items/{item_id}/resolve").status_code, 302)
        db = portal.connect()
        job = db.execute("SELECT * FROM notification_jobs WHERE item_id = ?", (item_id,)).fetchone()
        db.close()
        self.assertEqual(job["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
