"""Unit tests for Step 7: Kubernetes manifest invariants and Ansible playbook syntax."""
import glob
import os
import subprocess
import unittest

try:
    import yaml
except ImportError:  # pragma: no cover - optional in app-only venvs
    yaml = None

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def load_docs(rel_path):
    with open(os.path.join(REPO_ROOT, rel_path), "r", encoding="utf-8") as fh:
        return [d for d in yaml.safe_load_all(fh) if d is not None]


class TestManifestsAndAnsibleSyntax(unittest.TestCase):
    @unittest.skipIf(yaml is None, "PyYAML is not installed in this environment")
    def test_all_k8s_and_ansible_yaml_parse_cleanly(self):
        files = sorted(
            glob.glob(os.path.join(REPO_ROOT, "k8s", "*.yaml"))
            + [
                os.path.join(REPO_ROOT, "ansible", "playbook.yml"),
                os.path.join(REPO_ROOT, "ansible", "notify.yml"),
                os.path.join(REPO_ROOT, "ansible", "requirements.yml"),
            ]
        )
        self.assertGreaterEqual(len(files), 10)
        for path in files:
            with self.subTest(path=os.path.basename(path)):
                with open(path, "r", encoding="utf-8") as fh:
                    docs = list(yaml.safe_load_all(fh))
                self.assertTrue(len(docs) >= 1)

    @unittest.skipIf(yaml is None, "PyYAML is not installed in this environment")
    def test_rbac_is_namespaced_least_privilege_pods_only(self):
        docs = load_docs("k8s/rbac.yaml")
        kinds = [d["kind"] for d in docs]
        self.assertEqual(kinds, ["ServiceAccount", "Role", "RoleBinding"])
        role = docs[1]
        self.assertEqual(len(role["rules"]), 1)
        rule = role["rules"][0]
        self.assertEqual(rule["apiGroups"], [""])
        self.assertEqual(rule["resources"], ["pods"])
        self.assertNotIn("*", rule["verbs"])
        self.assertNotIn("namespace", docs[2]["metadata"])

    @unittest.skipIf(yaml is None, "PyYAML is not installed in this environment")
    def test_deployment_and_reconciler_use_pod_manager_sa(self):
        dep = load_docs("k8s/deployment.yaml")[0]
        pod_spec = dep["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["serviceAccountName"], "lost-found-app")
        self.assertTrue(pod_spec["automountServiceAccountToken"])
        env_map = {e["name"]: e for e in pod_spec["containers"][0]["env"]}
        self.assertEqual(env_map["K8S_POD_MANAGER_ENABLED"]["value"], "true")
        self.assertEqual(env_map["K8S_NAMESPACE"]["valueFrom"]["fieldRef"]["fieldPath"], "metadata.namespace")

        cron = load_docs("k8s/reconciler-cronjob.yaml")[0]
        self.assertEqual(cron["kind"], "CronJob")
        self.assertEqual(cron["spec"]["concurrencyPolicy"], "Forbid")
        c_spec = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        self.assertEqual(c_spec["serviceAccountName"], "lost-found-app")
        self.assertEqual(c_spec["containers"][0]["command"], ["python", "reconcile_pods.py"])

    @unittest.skipIf(yaml is None, "PyYAML is not installed in this environment")
    def test_notifier_has_no_k8s_token_and_recreate_strategy(self):
        dep = load_docs("k8s/notifier.yaml")[0]
        self.assertEqual(dep["spec"]["replicas"], 1)
        self.assertEqual(dep["spec"]["strategy"]["type"], "Recreate")
        self.assertFalse(dep["spec"]["template"]["spec"]["automountServiceAccountToken"])

    @unittest.skipIf(yaml is None, "PyYAML is not installed in this environment")
    def test_mailpit_ports_and_no_token(self):
        docs = load_docs("k8s/mailpit.yaml")
        dep = docs[0]
        self.assertFalse(dep["spec"]["template"]["spec"]["automountServiceAccountToken"])
        ui_svc = docs[2]
        self.assertEqual(ui_svc["spec"]["type"], "NodePort")
        self.assertEqual(ui_svc["spec"]["ports"][0]["nodePort"], 30025)

    def test_ansible_playbooks_pass_syntax_check(self):
        inventory = os.path.join(REPO_ROOT, "ansible", "inventory.ini")
        for pb in ("playbook.yml", "notify.yml"):
            with self.subTest(playbook=pb):
                proc = subprocess.run(
                    ["ansible-playbook", "-i", inventory, os.path.join(REPO_ROOT, "ansible", pb), "--syntax-check"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
