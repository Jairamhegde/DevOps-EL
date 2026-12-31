"""Lightweight, stdlib-only Kubernetes Pod lifecycle manager for Lost & Found items.

Uses the Kubernetes REST API directly via the in-cluster ServiceAccount token and CA
bundle so app/requirements.txt stays minimal with zero extra HTTP client CVEs.
"""
from dataclasses import dataclass
import json
import os
import re
import secrets
import ssl
import urllib.error
import urllib.parse
import urllib.request

MANAGED_LABEL_KEY = "lost-found.campus/managed-by"
MANAGED_LABEL_VALUE = "lost-found-portal"
ITEM_ID_LABEL_KEY = "lost-found.campus/item-id"
ITEM_TYPE_LABEL_KEY = "lost-found.campus/type"
RESOLVED_LABEL_KEY = "lost-found.campus/resolved"
LABEL_SELECTOR = f"{MANAGED_LABEL_KEY}={MANAGED_LABEL_VALUE}"

POD_NAME_RE = re.compile(r"^lf-item-\d+-[0-9a-f]{6}$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")

DEFAULT_ITEM_POD_IMAGE = "busybox:1.36"
DEFAULT_MAX_ACTIVE_ITEM_PODS = 50
DEFAULT_TIMEOUT_SECONDS = 5.0
SA_TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
SA_CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
SA_NAMESPACE_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"

FIXED_ITEM_POD_SCRIPT = (
    'trap "exit 0" TERM INT; '
    'printf "item_id=%s\\ntype=%s\\nname=%s\\nlocation=%s\\n" '
    '"$ITEM_ID" "$ITEM_TYPE" "$ITEM_NAME" "$ITEM_LOCATION"; '
    'while true; do sleep 3600 & wait $!; done'
)


@dataclass(frozen=True)
class PodResult:
    ok: bool
    state: str
    error: str = ""


def is_truthy(raw):
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def make_pod_name(item_id):
    """Build a DNS-1123 compliant, collision-resistant pod name from item ID."""
    return f"lf-item-{int(item_id)}-{secrets.token_hex(3)}"


def validate_pod_name(pod_name):
    if not pod_name or not POD_NAME_RE.match(pod_name):
        raise ValueError(f"Invalid managed pod name: {pod_name!r}")
    return pod_name


def sanitize_env_value(value, max_len=160):
    """Remove control chars and truncate untrusted text before putting it in pod env."""
    cleaned = CONTROL_CHARS_RE.sub(" ", str(value or "")).strip()
    return cleaned[:max_len]


def _truncate_error(err, max_len=250):
    return CONTROL_CHARS_RE.sub(" ", str(err or "")).strip()[:max_len]


def build_item_pod_manifest(item, image=DEFAULT_ITEM_POD_IMAGE):
    """Build a hardened, non-PII Kubernetes Pod manifest for a single lost/found item."""
    item_id = int(item["id"])
    item_type = item["type"]
    if item_type not in ("lost", "found"):
        raise ValueError(f"Unsupported item type: {item_type!r}")
    pod_name = validate_pod_name(item["pod_name"])
    resolved_flag = "1" if item.get("resolved") else "0"

    manifest = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": pod_name,
            "labels": {
                "app": "lost-found-item",
                MANAGED_LABEL_KEY: MANAGED_LABEL_VALUE,
                ITEM_ID_LABEL_KEY: str(item_id),
                ITEM_TYPE_LABEL_KEY: item_type,
                RESOLVED_LABEL_KEY: resolved_flag,
            },
        },
        "spec": {
            "automountServiceAccountToken": False,
            "restartPolicy": "Always",
            "terminationGracePeriodSeconds": 5,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 65534,
                "runAsGroup": 65534,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "item-marker",
                    "image": image,
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["sh", "-c", FIXED_ITEM_POD_SCRIPT],
                    # Only non-PII fields are placed inside the pod spec.
                    "env": [
                        {"name": "ITEM_ID", "value": str(item_id)},
                        {"name": "ITEM_TYPE", "value": item_type},
                        {"name": "ITEM_NAME", "value": sanitize_env_value(item.get("name", ""))},
                        {"name": "ITEM_LOCATION", "value": sanitize_env_value(item.get("location", ""))},
                    ],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "5m", "memory": "8Mi"},
                        "limits": {"cpu": "20m", "memory": "32Mi"},
                    },
                }
            ],
        },
    }
    return manifest


class NoopPodManager:
    """Used when running outside Kubernetes (local SQLite, CI tests, Render)."""

    enabled = False

    def create_pod(self, item):
        return PodResult(True, "none", "")

    def delete_pod(self, pod_name):
        return PodResult(True, "none", "")

    def list_managed_pods(self):
        return []


def _read_text_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read().strip()


class K8sPodManager:
    """Manages per-item pods against the Kubernetes API using stdlib HTTPS."""

    enabled = True

    def __init__(
        self,
        api_url=None,
        namespace=None,
        token=None,
        ca_cert=None,
        image=DEFAULT_ITEM_POD_IMAGE,
        max_active_pods=DEFAULT_MAX_ACTIVE_ITEM_PODS,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        opener=None,
    ):
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        self.api_url = (api_url or (f"https://{host}:{port}" if host else "")).rstrip("/")
        if namespace:
            self.namespace = namespace
        elif os.environ.get("K8S_NAMESPACE"):
            self.namespace = os.environ["K8S_NAMESPACE"]
        elif os.path.exists(SA_NAMESPACE_PATH):
            self.namespace = _read_text_file(SA_NAMESPACE_PATH)
        else:
            self.namespace = "default"
        self.token = token if token is not None else (_read_text_file(SA_TOKEN_PATH) if os.path.exists(SA_TOKEN_PATH) else "")
        self.ca_cert = ca_cert if ca_cert is not None else (SA_CA_PATH if os.path.exists(SA_CA_PATH) else None)
        self.image = image
        self.max_active_pods = max(1, int(max_active_pods))
        self.timeout = float(timeout)
        self._ssl_ctx = None
        if self.ca_cert and self.api_url.startswith("https://"):
            self._ssl_ctx = ssl.create_default_context(cafile=self.ca_cert)
        self._opener = opener

    def _request(self, method, path, body=None, content_type="application/json"):
        url = f"{self.api_url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if data is not None:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        if self._opener is not None:
            return self._opener(req, timeout=self.timeout, context=self._ssl_ctx)
        return urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx)

    def list_managed_pods(self):
        query = urllib.parse.urlencode({"labelSelector": LABEL_SELECTOR})
        path = f"/api/v1/namespaces/{urllib.parse.quote(self.namespace, safe='')}/pods?{query}"
        with self._request("GET", path) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return payload.get("items", [])

    def create_pod(self, item, check_cap=True):
        try:
            manifest = build_item_pod_manifest(item, image=self.image)
            pod_name = manifest["metadata"]["name"]
        except ValueError as exc:
            return PodResult(False, "pending_create", _truncate_error(exc))

        if not self.api_url:
            return PodResult(False, "pending_create", "K8s API URL is not configured")

        if check_cap:
            try:
                existing = self.list_managed_pods()
                live = [p for p in existing if not p.get("metadata", {}).get("deletionTimestamp")]
                if any(p.get("metadata", {}).get("name") == pod_name for p in live):
                    return PodResult(True, "created", "")
                if len(live) >= self.max_active_pods:
                    return PodResult(False, "capped", f"active pod cap ({self.max_active_pods}) reached")
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                return PodResult(False, "pending_create", _truncate_error(exc))

        ns = urllib.parse.quote(self.namespace, safe="")
        try:
            with self._request("POST", f"/api/v1/namespaces/{ns}/pods", body=manifest):
                return PodResult(True, "created", "")
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                # AlreadyExists -> idempotent success across replicas/retries.
                return PodResult(True, "created", "")
            detail = _truncate_error(f"HTTP {exc.code}: {exc.reason}")
            return PodResult(False, "pending_create", detail)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return PodResult(False, "pending_create", _truncate_error(exc))

    def delete_pod(self, pod_name):
        try:
            validate_pod_name(pod_name)
        except ValueError as exc:
            return PodResult(False, "pending_delete", _truncate_error(exc))

        if not self.api_url:
            return PodResult(False, "pending_delete", "K8s API URL is not configured")

        ns = urllib.parse.quote(self.namespace, safe="")
        name = urllib.parse.quote(pod_name, safe="")
        path = f"/api/v1/namespaces/{ns}/pods/{name}?gracePeriodSeconds=5"
        try:
            with self._request("DELETE", path):
                return PodResult(True, "deleted", "")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                # Already deleted -> idempotent success.
                return PodResult(True, "deleted", "")
            detail = _truncate_error(f"HTTP {exc.code}: {exc.reason}")
            return PodResult(False, "pending_delete", detail)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return PodResult(False, "pending_delete", _truncate_error(exc))


def build_pod_manager_from_env():
    if not is_truthy(os.environ.get("K8S_POD_MANAGER_ENABLED", "false")):
        return NoopPodManager()
    return K8sPodManager(
        image=os.environ.get("ITEM_POD_IMAGE", DEFAULT_ITEM_POD_IMAGE),
        max_active_pods=int(os.environ.get("MAX_ACTIVE_ITEM_PODS", DEFAULT_MAX_ACTIVE_ITEM_PODS)),
        timeout=float(os.environ.get("K8S_API_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)),
    )
