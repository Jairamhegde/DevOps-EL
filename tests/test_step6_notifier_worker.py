"""Unit & Ansible-integrated tests for Step 6: notifier_worker scheduling, retries, and cancellation."""
import json
import os
import sys
import tempfile
import unittest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import db_common  # noqa: E402
import notifier_worker  # noqa: E402


class TestNotifierWorker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "notifier.db")
        db_common.init_sqlite_schema(self.db_path)
        self.db = db_common.open_connection(db_path=self.db_path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _add_user(self, name, email):
        cur = self.db.execute(
            "INSERT INTO users (name, email, phone, password_hash, is_admin) VALUES (?, ?, '', 'pw', 0)",
            (name, email),
        )
        self.db.commit()
        return cur.lastrowid

    def _add_item(self, name, created_at, user_id, resolved=0, deleted_at=None, item_type="lost"):
        cur = self.db.execute(
            "INSERT INTO items (type, name, description, location, contact, reporter_name, user_id, resolved, deleted_at, created_at)"
            " VALUES (?, ?, 'Details', 'Library', '', 'Asha', ?, ?, ?, ?)",
            (item_type, name, user_id, resolved, deleted_at, created_at),
        )
        self.db.commit()
        return cur.lastrowid

    def test_reminder_enqueues_only_active_items_after_2_days_and_caps_batch(self):
        uid = self._add_user("Asha", "asha@campus.edu")
        self._add_item("TooRecent", "2026-12-02 12:00:00", uid)  # 1 day old -> skip
        id_due_1 = self._add_item("OldActive1", "2026-12-01 00:00:00", uid)  # > 2 days -> enqueue
        id_due_2 = self._add_item("OldActive2", "2026-12-01 01:00:00", uid)  # > 2 days -> enqueue
        self._add_item("OldResolved", "2026-11-28 00:00:00", uid, resolved=1)  # resolved -> skip
        self._add_item("OldDeleted", "2026-11-28 00:00:00", uid, deleted_at="2026-11-29 00:00:00")  # deleted -> skip

        now = "2026-12-03 12:00:00"
        count = notifier_worker.enqueue_due_reminders(
            self.db, now=now, delay_seconds=172800, max_reminders=1, max_per_tick=1
        )
        self.assertEqual(count, 1)

        # Next tick enqueues the second due item (never duplicates first).
        count2 = notifier_worker.enqueue_due_reminders(
            self.db, now=now, delay_seconds=172800, max_reminders=1, max_per_tick=5
        )
        self.assertEqual(count2, 1)

        # Third tick enqueues nothing because max_reminders=1.
        count3 = notifier_worker.enqueue_due_reminders(
            self.db, now=now, delay_seconds=172800, max_reminders=1, max_per_tick=5
        )
        self.assertEqual(count3, 0)

        rows = self.db.execute("SELECT item_id, reminder_seq FROM notification_jobs ORDER BY item_id").fetchall()
        self.assertEqual([(r["item_id"], r["reminder_seq"]) for r in rows], [(id_due_1, 1), (id_due_2, 1)])

    def test_partial_retry_sends_only_to_unsent_recipients_and_new_user_gets_reminder(self):
        u1 = self._add_user("Asha", "asha@campus.edu")
        u2 = self._add_user("Ben", "ben@campus.edu")
        item_id = self._add_item("Laptop", "2026-12-01 00:00:00", u1)
        db_common.enqueue_notification_job(self.db, item_id, "created", 0, now="2026-12-01 00:00:00")
        self.db.commit()

        seen_batches = []

        def flaky_runner(payload):
            seen_batches.append([r["email"] for r in payload["recipients"]])
            if len(seen_batches) == 1:
                return {
                    "results": [
                        {"user_id": u1, "email": "asha@campus.edu", "status": "sent", "error": ""},
                        {"user_id": u2, "email": "ben@campus.edu", "status": "failed", "error": "temp smtp error"},
                    ]
                }
            return {
                "results": [
                    {"user_id": r["user_id"], "email": r["email"], "status": "sent", "error": ""}
                    for r in payload["recipients"]
                ]
            }

        res1 = notifier_worker.process_next_job(self.db, now="2026-12-01 00:00:05", runner=flaky_runner)
        self.assertEqual(res1["status"], "partial")
        self.assertEqual(seen_batches[0], ["asha@campus.edu", "ben@campus.edu"])

        # Advance time past 30s backoff -> retry sends ONLY to Ben!
        res2 = notifier_worker.process_next_job(self.db, now="2026-12-01 00:01:00", runner=flaky_runner)
        self.assertEqual(res2["status"], "sent")
        self.assertEqual(seen_batches[1], ["ben@campus.edu"])

        # A third user registers on Day 1 -> MUST receive the Day 2 reminder!
        self._add_user("Cara", "cara@campus.edu")
        enq = notifier_worker.enqueue_due_reminders(
            self.db, now="2026-12-03 01:00:00", delay_seconds=172800, max_reminders=1
        )
        self.assertEqual(enq, 1)
        res3 = notifier_worker.process_next_job(self.db, now="2026-12-03 01:00:05", runner=flaky_runner)
        self.assertEqual(res3["status"], "sent")
        self.assertEqual(seen_batches[2], ["asha@campus.edu", "ben@campus.edu", "cara@campus.edu"])

    def test_cancels_job_if_item_resolved_or_deleted_before_dispatch(self):
        uid = self._add_user("Asha", "asha@campus.edu")
        item_res = self._add_item("Watch", "2026-12-01 00:00:00", uid, resolved=1)
        item_del = self._add_item("Bag", "2026-12-01 00:00:00", uid, deleted_at="2026-12-01 00:01:00")
        db_common.enqueue_notification_job(self.db, item_res, "created", 0, now="2026-12-01 00:00:00")
        db_common.enqueue_notification_job(self.db, item_del, "reminder", 1, now="2026-12-01 00:00:00")
        self.db.commit()

        called = []

        def spy_runner(payload):
            called.append(payload)
            return {"results": []}

        r1 = notifier_worker.process_next_job(self.db, now="2026-12-01 00:05:00", runner=spy_runner)
        r2 = notifier_worker.process_next_job(self.db, now="2026-12-01 00:05:00", runner=spy_runner)
        self.assertEqual(r1["status"], "cancelled")
        self.assertEqual(r2["status"], "cancelled")
        self.assertEqual(called, [])

    def test_stale_lock_recovery_and_max_attempts(self):
        uid = self._add_user("Asha", "asha@campus.edu")
        item_id = self._add_item("Pen", "2026-12-01 00:00:00", uid)
        self.db.execute(
            "INSERT INTO notification_jobs"
            " (item_id, event_type, reminder_seq, status, attempts, max_attempts, next_attempt_at, locked_at, created_at)"
            " VALUES (?, 'created', 0, 'processing', 4, 5, '2026-12-01 00:00:00', '2026-12-01 00:00:00', '2026-12-01 00:00:00')",
            (item_id,),
        )
        self.db.commit()

        recovered = notifier_worker.recover_stale_locks(self.db, now="2026-12-01 00:10:00", stale_seconds=300)
        self.assertEqual(recovered, 1)

        def failing_runner(payload):
            raise RuntimeError("smtp down")

        res = notifier_worker.process_next_job(self.db, now="2026-12-01 00:10:00", runner=failing_runner)
        self.assertEqual(res["status"], "failed")

    def test_end_to_end_worker_with_real_ansible_log_channel(self):
        uid1 = self._add_user("Asha", "asha@campus.edu")
        self._add_user("Ben", "ben@campus.edu")
        item_id = self._add_item("Earphones\r\nInject", "2026-12-01 00:00:00", uid1)
        db_common.enqueue_notification_job(self.db, item_id, "created", 0, now="2026-12-01 00:00:00")
        self.db.commit()

        log_file = os.path.join(self.tmp.name, "notify.jsonl")

        def real_runner(payload):
            return notifier_worker.run_ansible_notifier(
                payload,
                extra_env={"NOTIFICATION_CHANNEL": "log", "NOTIFICATION_LOG_FILE": log_file},
            )

        res = notifier_worker.process_next_job(self.db, now="2026-12-01 00:00:05", runner=real_runner)
        self.assertEqual(res["status"], "sent")
        self.assertEqual(res["sent"], 2)
        with open(log_file, "r", encoding="utf-8") as fh:
            lines = [json.loads(line) for line in fh if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertNotIn("\r", lines[0]["subject"])
        self.assertNotIn("\n", lines[0]["subject"])

    def test_exclude_poster_flag(self):
        u1 = self._add_user("Asha", "asha@campus.edu")
        self._add_user("Ben", "ben@campus.edu")
        item_id = self._add_item("Scarf", "2026-12-01 00:00:00", u1)
        db_common.enqueue_notification_job(self.db, item_id, "created", 0, now="2026-12-01 00:00:00")
        self.db.commit()

        seen = []

        def spy(payload):
            seen.extend(r["email"] for r in payload["recipients"])
            return {
                "results": [
                    {"user_id": r["user_id"], "email": r["email"], "status": "sent", "error": ""}
                    for r in payload["recipients"]
                ]
            }

        res = notifier_worker.process_next_job(
            self.db, now="2026-12-01 00:00:05", exclude_poster=True, runner=spy
        )
        self.assertEqual(res["status"], "sent")
        self.assertEqual(seen, ["ben@campus.edu"])

    def test_run_ansible_notifier_prefers_stdout_tail_over_stderr_warning(self):
        import subprocess
        from unittest.mock import patch

        fake = subprocess.CompletedProcess(
            args=["ansible-playbook"],
            returncode=4,
            stdout="TASK [Send email]\nfatal: [localhost]: UNREACHABLE! root cause here",
            stderr="CryptographyDeprecationWarning: DSA is deprecated " * 10,
        )
        with patch.object(notifier_worker.subprocess, "run", return_value=fake):
            with self.assertRaises(RuntimeError) as ctx:
                notifier_worker.run_ansible_notifier({"event_type": "created"})
        self.assertIn("root cause here", str(ctx.exception))
        self.assertNotIn("CryptographyDeprecationWarning", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
