"""Unit tests for isolated helpers, security rules, and DB logic in app/app.py.

Run with standard library unittest:
    python -m unittest discover -s tests -p "test_unit.py" -v

Also discovered automatically by pytest:
    python -m pytest -q tests
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("SECRET_KEY", "unit-test-secret-key")
if not os.environ.get("DATABASE_URL"):
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="lf-unit-"), "unit.db")

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import app as portal  # noqa: E402


class TestCleanPhone(unittest.TestCase):
    def test_empty_and_whitespace_allowed(self):
        self.assertEqual(portal.clean_phone(""), ("", None))
        self.assertEqual(portal.clean_phone("   \t  "), ("", None))

    def test_valid_formats_accepted_and_trimmed(self):
        cases = [
            ("  +91 98765 43210  ", "+91 98765 43210"),
            ("(080) 2345-6789", "(080) 2345-6789"),
            ("9876543210", "9876543210"),
            ("+1-555-0199", "+1-555-0199"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                phone, error = portal.clean_phone(raw)
                self.assertEqual(phone, expected)
                self.assertIsNone(error)

    def test_too_few_digits_rejected(self):
        for raw in ("123456", "+91 12", "()--   "):
            with self.subTest(raw=raw):
                _, error = portal.clean_phone(raw)
                self.assertIsNotNone(error)

    def test_invalid_characters_rejected(self):
        for raw in ("abcdefgh", "9876543210 ext 5", "98765#43210", "+91_9876543210"):
            with self.subTest(raw=raw):
                _, error = portal.clean_phone(raw)
                self.assertIsNotNone(error)


class TestSafeNext(unittest.TestCase):
    def test_allows_same_site_relative_paths(self):
        with portal.app.test_request_context("/"):
            for target in ("/", "/report", "/profile", "/?type=lost&q=keys"):
                with self.subTest(target=target):
                    self.assertEqual(portal.safe_next(target), target)

    def test_rejects_external_and_invalid_targets(self):
        with portal.app.test_request_context("/"):
            for target in ("", None, "//evil.example", "https://evil.example", "http://evil.example", "report"):
                with self.subTest(target=target):
                    self.assertEqual(portal.safe_next(target), "/")


class TestCanManage(unittest.TestCase):
    def test_anonymous_cannot_manage(self):
        with portal.app.test_request_context("/"):
            portal.g.user = None
            self.assertFalse(portal.can_manage({"user_id": 1}))
            self.assertFalse(portal.can_manage({"user_id": None}))

    def test_owner_can_manage_only_own_item(self):
        with portal.app.test_request_context("/"):
            portal.g.user = {"id": 42, "is_admin": 0}
            self.assertTrue(portal.can_manage({"user_id": 42}))
            self.assertFalse(portal.can_manage({"user_id": 99}))
            self.assertFalse(portal.can_manage({"user_id": None}))

    def test_admin_can_manage_any_item_including_legacy(self):
        with portal.app.test_request_context("/"):
            portal.g.user = {"id": 7, "is_admin": 1}
            self.assertTrue(portal.can_manage({"user_id": 7}))
            self.assertTrue(portal.can_manage({"user_id": 99}))
            self.assertTrue(portal.can_manage({"user_id": None}))


class TestDatabaseWrapper(unittest.TestCase):
    def test_sqlite_leaves_question_mark_placeholders(self):
        conn = MagicMock()
        db = portal.Database(conn)
        with patch.object(portal, "USE_PG", False):
            db.execute("SELECT * FROM items WHERE id = ? AND type = ?", (1, "lost"))
        conn.execute.assert_called_once_with(
            "SELECT * FROM items WHERE id = ? AND type = ?", (1, "lost")
        )

    def test_postgres_converts_placeholders_to_percent_s(self):
        conn = MagicMock()
        db = portal.Database(conn)
        with patch.object(portal, "USE_PG", True):
            db.execute("SELECT * FROM items WHERE id = ? AND type = ?", (1, "lost"))
        conn.execute.assert_called_once_with(
            "SELECT * FROM items WHERE id = %s AND type = %s", (1, "lost")
        )

    def test_commit_and_close_delegate_to_connection(self):
        conn = MagicMock()
        db = portal.Database(conn)
        db.commit()
        db.close()
        conn.commit.assert_called_once_with()
        conn.close.assert_called_once_with()


class TestLoadSecretKey(unittest.TestCase):
    def test_prefers_secret_key_env_var(self):
        with patch.dict(os.environ, {"SECRET_KEY": "from-env"}, clear=False):
            self.assertEqual(portal.load_secret_key(), "from-env")

    def test_generates_and_reuses_key_file_when_env_unset(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "lost_found.db")
            env = dict(os.environ)
            env.pop("SECRET_KEY", None)
            with patch.dict(os.environ, env, clear=True), patch.object(portal, "DB_PATH", db_path):
                first = portal.load_secret_key()
                second = portal.load_secret_key()
            self.assertEqual(len(first), 64)
            int(first, 16)  # valid hex string
            self.assertEqual(first, second)
            self.assertTrue(os.path.exists(os.path.join(tmp, "secret_key")))


class TestLegacySchemaMigration(unittest.TestCase):
    def test_init_db_adds_missing_columns_and_preserves_existing_rows(self):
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
                " VALUES ('lost', 'ID card', 'Student ID', 'Main Hall', 'desk@campus.edu')"
            )
            conn.commit()
            conn.close()

            with patch.object(portal, "USE_PG", False), patch.object(portal, "DB_PATH", db_path):
                portal.init_db()

            conn = sqlite3.connect(db_path)
            user_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
            item_cols = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
            rows = conn.execute("SELECT name, reporter_name, collect_at, user_id FROM items").fetchall()
            conn.close()

            self.assertIn("phone", user_cols)
            self.assertTrue({"reporter_name", "collect_at", "user_id"}.issubset(item_cols))
            self.assertEqual(rows, [("ID card", "", "", None)])


class TestAppSecurityDefaults(unittest.TestCase):
    def test_session_cookie_flags_are_hardened(self):
        self.assertTrue(portal.app.config["SESSION_COOKIE_HTTPONLY"])
        self.assertEqual(portal.app.config["SESSION_COOKIE_SAMESITE"], "Lax")

    def test_resolve_missing_item_returns_404_when_logged_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "routes.db")
            with patch.object(portal, "USE_PG", False), patch.object(portal, "DB_PATH", db_path):
                portal.init_db()
                db = portal.connect()
                db.execute(
                    "INSERT INTO users (name, email, phone, password_hash, is_admin)"
                    " VALUES (?, ?, ?, ?, ?)",
                    ("Asha", "asha@campus.edu", "", "hashed", 0),
                )
                db.commit()
                uid = db.execute("SELECT id FROM users WHERE email = ?", ("asha@campus.edu",)).fetchone()["id"]
                db.close()

                client = portal.app.test_client()
                with client.session_transaction() as sess:
                    sess["user_id"] = uid
                    sess["csrf_token"] = "tok123"
                resp = client.post("/items/9999/resolve", data={"csrf_token": "tok123"})
                self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
