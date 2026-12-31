"""Unit/integration tests for Step 5: Ansible notify.yml syntax, rendering, and injection safety."""
import json
import os
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INVENTORY = os.path.join(REPO_ROOT, "ansible", "inventory.ini")
NOTIFY_PLAYBOOK = os.path.join(REPO_ROOT, "ansible", "notify.yml")


class TestAnsibleNotifyPlaybook(unittest.TestCase):
    def test_syntax_check_passes(self):
        proc = subprocess.run(
            ["ansible-playbook", "-i", INVENTORY, NOTIFY_PLAYBOOK, "--syntax-check"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

    def test_log_channel_renders_per_recipient_and_blocks_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload_file = os.path.join(tmp, "payload.json")
            result_file = os.path.join(tmp, "result.json")
            log_file = os.path.join(tmp, "out.jsonl")
            evil_name = "Keys {{ 1 + 1 }} {{ lookup('env', 'SECRET_TEST_MARKER') }}"
            payload = {
                "event_type": "reminder",
                "reminder_seq": 1,
                "subject": "Reminder: Keys\r\nBcc: evil@example.com",
                "portal_name": "Campus Lost & Found",
                "portal_url": "http://localhost:30080",
                "item": {
                    "id": 7,
                    "type": "found",
                    "name": evil_name,
                    "description": "<script>alert(1)</script> brass",
                    "location": "Library",
                    "collect_at": "Security desk",
                    "reporter_name": "Asha",
                },
                "recipients": [
                    {"user_id": 1, "name": "Asha", "email": "asha@campus.edu"},
                    {"user_id": 2, "name": "Ben", "email": "ben@campus.edu"},
                ],
            }
            with open(payload_file, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

            env = dict(os.environ)
            env.update({
                "NOTIFICATION_CHANNEL": "log",
                "NOTIFICATION_LOG_FILE": log_file,
                "SECRET_TEST_MARKER": "LEAKED_SECRET_VALUE",
            })
            extra_vars_file = os.path.join(tmp, "vars.json")
            with open(extra_vars_file, "w", encoding="utf-8") as fh:
                json.dump({"payload_file": payload_file, "result_file": result_file}, fh)

            proc = subprocess.run(
                ["ansible-playbook", "-i", INVENTORY, NOTIFY_PLAYBOOK, "-e", f"@{extra_vars_file}"],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

            with open(result_file, "r", encoding="utf-8") as fh:
                result = json.load(fh)
            self.assertEqual(result["channel"], "log")
            self.assertEqual(len(result["results"]), 2)
            self.assertTrue(all(r["status"] == "sent" for r in result["results"]))

            with open(log_file, "r", encoding="utf-8") as fh:
                entries = [json.loads(line) for line in fh if line.strip()]
            self.assertEqual(len(entries), 2)
            self.assertEqual({e["email"] for e in entries}, {"asha@campus.edu", "ben@campus.edu"})
            for entry in entries:
                self.assertNotIn("\n", entry["subject"])
                self.assertNotIn("\r", entry["subject"])
                self.assertNotIn("LEAKED_SECRET_VALUE", entry["body"])
                self.assertIn("{{ 1 + 1 }}", entry["body"])
                self.assertIn("REMINDER:", entry["body"])
                self.assertIn("Security desk", entry["body"])


if __name__ == "__main__":
    unittest.main()
