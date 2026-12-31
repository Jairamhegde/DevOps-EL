"""Unit tests for Step 3: pod_manager manifest hardening, K8s REST client, and app wiring."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

os.environ.setdefault("SECRET_KEY", "unit-test-secret-key")
os.environ["ADMIN_EMAILS"] = "admin@campus.edu"
if not os.environ.get("DATABASE_URL"):
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="lf-step3-"), "step3.db")

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import app as portal  # noqa: E402
import pod_manager  # noqa: E402


class FakeResponse:
    def __init__(self, payload=None, status=200):
        self._body = json.dumps(payload or {}).encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestPodManifestAndValidation(unittest.TestCase):
    def test_make_and_validate_pod_name(self):
        name = pod_manager.make_pod_name(42)
        self.assertRegex(name, r"^lf-item-42-[0-9a-f]{6}$")
        self.assertEqual(pod_manager.validate_pod_name(name), name)
        for bad in ("", "lf-item-42", "lf-item-42-UPPER1", "../secrets", "lf-item-1-abc123;rm"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    pod_manager.validate_pod_name(bad)

    def test_manifest_is_hardened_and_contains_no_pii_or_shell_interpolation(self):
        evil_name = "Keys $(rm -rf /); {{ secret }}"
        item = {
            "id": 7,
            "type": "found",
            "name": evil_name + "\n\x00extra",
            "location": "Library\r\nFloor 2",
            "resolved": 0,
            "pod_name": "lf-item-7-deadbe",
            "email": "private@campus.edu",
            "phone": "+91 98765 43210",
        }
        manifest = pod_manager.build_item_pod_manifest(item, image="busybox:1.36")
        raw = json.dumps(manifest)

        # No PII leaked into the pod spec.
        self.assertNotIn("private@campus.edu", raw)
        self.assertNotIn("98765", raw)

        # Labels contain only safe non-user values.
        labels = manifest["metadata"]["labels"]
        self.assertEqual(labels[pod_manager.MANAGED_LABEL_KEY], pod_manager.MANAGED_LABEL_VALUE)
        self.assertEqual(labels[pod_manager.ITEM_ID_LABEL_KEY], "7")
        self.assertEqual(labels[pod_manager.ITEM_TYPE_LABEL_KEY], "found")
        self.assertEqual(labels[pod_manager.RESOLVED_LABEL_KEY], "0")

        # Hardened pod & container security context.
        spec = manifest["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(spec["terminationGracePeriodSeconds"], 5)
        self.assertTrue(spec["securityContext"]["runAsNonRoot"])
        container = spec["containers"][0]
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
        # User text lives only in env (never interpolated into command).
        self.assertNotIn("rm -rf", " ".join(container["command"]))
        env_map = {e["name"]: e["value"] for e in container["env"]}
        self.assertNotIn("\n", env_map["ITEM_NAME"])
        self.assertNotIn("\x00", env_map["ITEM_NAME"])
        self.assertIn("Keys $(rm -rf /); {{ secret }}", env_map["ITEM_NAME"])


class TestK8sPodManager(unittest.TestCase):
    def _sample_item(self, item_id=10, pod_name="lf-item-10-a1b2c3"):
        return {
            "id": item_id,
            "type": "lost",
            "name": "Blue bag",
            "location": "Canteen",
            "resolved": 0,
            "pod_name": pod_name,
        }

    def test_create_pod_succeeds_and_handles_409_idempotently(self):
        calls = []

        def opener(req, timeout, context):
            calls.append((req.get_method(), req.full_url, timeout))
            if req.get_method() == "GET":
                return FakeResponse({"items": []})
            return FakeResponse({"metadata": {"name": "lf-item-10-a1b2c3"}}, status=201)

        mgr = pod_manager.K8sPodManager(api_url="https://k8s.local", namespace="demo", token="tok", opener=opener)
        res = mgr.create_pod(self._sample_item())
        self.assertEqual(res, pod_manager.PodResult(True, "created", ""))
        self.assertEqual(calls[0][0], "GET")
        self.assertEqual(calls[1][0], "POST")
        self.assertIn("/namespaces/demo/pods", calls[1][1])

        def opener_409(req, timeout, context):
            if req.get_method() == "GET":
                return FakeResponse({"items": []})
            raise urllib.error.HTTPError(req.full_url, 409, "Conflict", {}, io.BytesIO(b""))

        mgr409 = pod_manager.K8sPodManager(api_url="https://k8s.local", namespace="demo", token="tok", opener=opener_409)
        self.assertEqual(mgr409.create_pod(self._sample_item()), pod_manager.PodResult(True, "created", ""))

    def test_create_pod_respects_cap_and_handles_existing_pod(self):
        live_pods = [{"metadata": {"name": f"lf-item-{i}-00000a"}} for i in range(2)]

        def opener(req, timeout, context):
            return FakeResponse({"items": live_pods})

        mgr = pod_manager.K8sPodManager(
            api_url="https://k8s.local", namespace="demo", token="tok", max_active_pods=2, opener=opener
        )
        capped = mgr.create_pod(self._sample_item(99, "lf-item-99-abcdef"))
        self.assertFalse(capped.ok)
        self.assertEqual(capped.state, "capped")

        # Existing pod with same name still returns created (idempotent).
        same = mgr.create_pod(self._sample_item(0, "lf-item-0-00000a"))
        self.assertEqual(same, pod_manager.PodResult(True, "created", ""))

    def test_create_pod_timeout_returns_pending_create(self):
        def opener(req, timeout, context):
            raise TimeoutError("timed out")

        mgr = pod_manager.K8sPodManager(api_url="https://k8s.local", namespace="demo", token="tok", opener=opener)
        res = mgr.create_pod(self._sample_item())
        self.assertFalse(res.ok)
        self.assertEqual(res.state, "pending_create")
        self.assertIn("timed out", res.error)

    def test_delete_pod_succeeds_and_handles_404_and_invalid_name(self):
        calls = []

        def opener(req, timeout, context):
            calls.append((req.get_method(), req.full_url))
            return FakeResponse({}, status=200)

        mgr = pod_manager.K8sPodManager(api_url="https://k8s.local", namespace="demo", token="tok", opener=opener)
        self.assertEqual(mgr.delete_pod("lf-item-10-a1b2c3"), pod_manager.PodResult(True, "deleted", ""))
        self.assertEqual(calls[0][0], "DELETE")
        self.assertIn("gracePeriodSeconds=5", calls[0][1])

        def opener_404(req, timeout, context):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))

        mgr404 = pod_manager.K8sPodManager(api_url="https://k8s.local", namespace="demo", token="tok", opener=opener_404)
        self.assertEqual(mgr404.delete_pod("lf-item-10-a1b2c3"), pod_manager.PodResult(True, "deleted", ""))

        bad = mgr.delete_pod("../other-pod")
        self.assertFalse(bad.ok)
        self.assertEqual(bad.state, "pending_delete")


class FakePodManager:
    enabled = True

    def __init__(self):
        self.created = []
        self.deleted = []
        self.next_create = pod_manager.PodResult(True, "created", "")
        self.next_delete = pod_manager.PodResult(True, "deleted", "")

    def create_pod(self, item):
        self.created.append(item)
        return self.next_create

    def delete_pod(self, pod_name):
        self.deleted.append(pod_name)
        return self.next_delete


class TestAppPodLifecycleWiring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "wired.db")
        self.fake_mgr = FakePodManager()
        self.patches = [
            patch.object(portal, "USE_PG", False),
            patch.object(portal, "DB_PATH", self.db_path),
            patch.object(portal, "pod_manager", self.fake_mgr),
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

    def _post(self, path, data=None):
        self.client.get("/")
        with self.client.session_transaction() as sess:
            tok = sess["csrf_token"]
        payload = dict(data or {}, csrf_token=tok)
        return self.client.post(path, data=payload)

    def _register_and_report(self, name="Calculator"):
        self._post("/register", {"name": "Asha", "email": "asha@campus.edu", "password": "password123", "phone": ""})
        r = self._post("/report", {"name": name, "description": "Casio", "location": "Room 201"})
        self.assertEqual(r.status_code, 302)
        db = portal.connect()
        item = db.execute("SELECT * FROM items ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        return item

    def test_report_creates_pod_and_shows_status_only_when_logged_in(self):
        item = self._register_and_report()
        self.assertEqual(len(self.fake_mgr.created), 1)
        self.assertRegex(item["pod_name"], rf"^lf-item-{item['id']}-[0-9a-f]{{6}}$")
        self.assertEqual(item["pod_state"], "created")
        self.assertIn(item["pod_name"], self.client.get("/").get_data(as_text=True))

        self._post("/logout")
        self.assertNotIn(item["pod_name"], self.client.get("/").get_data(as_text=True))

    def test_delete_also_deletes_pod(self):
        item = self._register_and_report()
        r = self._post(f"/items/{item['id']}/delete")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.fake_mgr.deleted, [item["pod_name"]])
        db = portal.connect()
        row = db.execute("SELECT pod_name, pod_state, deleted_at FROM items WHERE id = ?", (item["id"],)).fetchone()
        db.close()
        self.assertEqual(row["pod_name"], item["pod_name"])
        self.assertEqual(row["pod_state"], "deleted")
        self.assertIsNotNone(row["deleted_at"])

    def test_resolve_deletes_pod_and_keeps_pending_delete_on_error(self):
        item = self._register_and_report()
        r = self._post(f"/items/{item['id']}/resolve")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.fake_mgr.deleted, [item["pod_name"]])
        db = portal.connect()
        row = db.execute("SELECT resolved, pod_state FROM items WHERE id = ?", (item["id"],)).fetchone()
        db.close()
        self.assertEqual(row["resolved"], 1)
        self.assertEqual(row["pod_state"], "deleted")

        # Simulate transient K8s failure on a second item.
        self.fake_mgr.next_delete = pod_manager.PodResult(False, "pending_delete", "timeout")
        r2 = self._post("/found", {"name": "Keys", "description": "Two", "location": "Gate", "collect_at": "Desk"})
        self.assertEqual(r2.status_code, 302)
        db = portal.connect()
        item2 = db.execute("SELECT * FROM items ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self._post(f"/items/{item2['id']}/resolve")
        db = portal.connect()
        row2 = db.execute("SELECT resolved, pod_state, pod_error FROM items WHERE id = ?", (item2["id"],)).fetchone()
        db.close()
        self.assertEqual(row2["resolved"], 1)
        self.assertEqual(row2["pod_state"], "pending_delete")
        self.assertEqual(row2["pod_error"], "timeout")

    def test_failed_create_stores_pending_create_without_failing_request(self):
        self.fake_mgr.next_create = pod_manager.PodResult(False, "pending_create", "API down")
        item = self._register_and_report("Charger")
        self.assertEqual(item["pod_state"], "pending_create")
        self.assertEqual(item["pod_error"], "API down")


if __name__ == "__main__":
    unittest.main()
