"""Unit tests for Step 4: pod reconciler rules (create, resolve-delete, keep deleted-unresolved, orphans)."""
import os
import sys
import tempfile
import unittest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import db_common  # noqa: E402
import pod_manager  # noqa: E402
import reconcile_pods  # noqa: E402


class FakeClusterPodManager:
    enabled = True

    def __init__(self, initial_pods=(), max_active_pods=50):
        self.live = set(initial_pods)
        self.max_active_pods = max_active_pods
        self.created = []
        self.deleted = []

    def list_managed_pods(self):
        return [{"metadata": {"name": name}} for name in sorted(self.live)]

    def create_pod(self, item, check_cap=True):
        name = item["pod_name"]
        if check_cap and len(self.live) >= self.max_active_pods:
            return pod_manager.PodResult(False, "capped", "cap")
        self.live.add(name)
        self.created.append(name)
        return pod_manager.PodResult(True, "created", "")

    def delete_pod(self, pod_name):
        self.live.discard(pod_name)
        self.deleted.append(pod_name)
        return pod_manager.PodResult(True, "deleted", "")


class TestReconcilePods(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "reconcile.db")
        db_common.init_sqlite_schema(self.db_path)
        self.db = db_common.open_connection(db_path=self.db_path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _insert_item(self, name, pod_name, pod_state, resolved=0, deleted_at=None):
        cur = self.db.execute(
            "INSERT INTO items (type, name, description, location, contact, resolved, deleted_at, pod_name, pod_state)"
            " VALUES ('lost', ?, 'desc', 'loc', '', ?, ?, ?, ?)",
            (name, resolved, deleted_at, pod_name, pod_state),
        )
        self.db.commit()
        return cur.lastrowid

    def test_reconciles_all_states_and_keeps_deleted_unresolved_pod(self):
        id_missing = self._insert_item("Vanished", "lf-item-1-aaaaaa", "created")
        id_pending = self._insert_item("Pending", "lf-item-2-bbbbbb", "pending_create")
        id_drift = self._insert_item("Drift", "lf-item-3-cccccc", "pending_create")
        id_resolved = self._insert_item("Resolved", "lf-item-4-dddddd", "pending_delete", resolved=1)
        id_del_unres = self._insert_item(
            "DeletedUnres", "lf-item-5-eeeeee", "created", resolved=0, deleted_at="2026-12-01 00:00:00"
        )
        self._insert_item("Legacy", "", "none")

        cluster = FakeClusterPodManager(
            initial_pods={
                "lf-item-3-cccccc",  # active item, DB drifted
                "lf-item-4-dddddd",  # resolved item, pod still alive -> MUST delete
                "lf-item-5-eeeeee",  # deleted item, pod still alive -> MUST delete
                "lf-item-99-ffffff",  # unknown orphan -> MUST delete
            }
        )

        stats = reconcile_pods.reconcile_once(self.db, cluster)
        self.assertEqual(stats["created"], 2)
        self.assertEqual(stats["deleted_resolved"], 2)
        self.assertEqual(stats["deleted_orphans"], 1)
        self.assertEqual(stats["kept_deleted_unresolved"], 0)
        self.assertEqual(stats["repaired_state"], 1)
        self.assertEqual(stats["errors"], 0)

        self.assertEqual(
            cluster.live,
            {"lf-item-1-aaaaaa", "lf-item-2-bbbbbb", "lf-item-3-cccccc"},
        )
        states = {
            r["id"]: r["pod_state"]
            for r in self.db.execute("SELECT id, pod_state FROM items").fetchall()
        }
        self.assertEqual(states[id_missing], "created")
        self.assertEqual(states[id_pending], "created")
        self.assertEqual(states[id_drift], "created")
        self.assertEqual(states[id_resolved], "deleted")
        self.assertEqual(states[id_del_unres], "deleted")

    def test_deletes_run_before_creates_so_capped_items_recover(self):
        id_resolved = self._insert_item("Old", "lf-item-1-aaaaaa", "pending_delete", resolved=1)
        id_capped = self._insert_item("New", "lf-item-2-bbbbbb", "capped", resolved=0)
        cluster = FakeClusterPodManager(initial_pods={"lf-item-1-aaaaaa"}, max_active_pods=1)

        stats = reconcile_pods.reconcile_once(self.db, cluster)
        self.assertEqual(stats["deleted_resolved"], 1)
        self.assertEqual(stats["created"], 1)
        self.assertEqual(stats["capped"], 0)
        self.assertEqual(cluster.live, {"lf-item-2-bbbbbb"})
        states = {
            r["id"]: r["pod_state"]
            for r in self.db.execute("SELECT id, pod_state FROM items").fetchall()
        }
        self.assertEqual(states[id_resolved], "deleted")
        self.assertEqual(states[id_capped], "created")

    def test_noop_manager_skips_cleanly(self):
        stats = reconcile_pods.reconcile_once(self.db, pod_manager.NoopPodManager())
        self.assertTrue(stats["skipped"])

    def test_list_failure_returns_error_without_crashing(self):
        class BrokenCluster(FakeClusterPodManager):
            def list_managed_pods(self):
                raise RuntimeError("apiserver down")

        stats = reconcile_pods.reconcile_once(self.db, BrokenCluster())
        self.assertEqual(stats["errors"], 1)
        self.assertIn("apiserver down", stats["list_error"])


if __name__ == "__main__":
    unittest.main()
