#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KUBE_CONTEXT="${KUBE_CONTEXT:-minikube}"
NAMESPACE="${NAMESPACE:-default}"

BUILD=false
DEMO=false
UPDATE_SMTP_SECRET=false

for arg in "$@"; do
  case "$arg" in
    --build)
      BUILD=true
      ;;
    --demo)
      DEMO=true
      ;;
    --smtp-secret)
      UPDATE_SMTP_SECRET=true
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./deploy.sh [options]

Applies ansible/playbook.yml to Minikube using your configured Gmail SMTP settings
while preserving existing database, session, and lost-found-smtp secrets.

Options:
  --build         Rebuild lost-found & lost-found-notifier images and load into Minikube
  --demo          Override reminder_delay_seconds to 60 (1-minute demo reminders)
  --smtp-secret   Prompt to create or update the lost-found-smtp Secret (hidden input)
  -h, --help      Show this help message
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg (use --help for usage)" >&2
      exit 1
      ;;
  esac
done

if ! kubectl --context "$KUBE_CONTEXT" cluster-info >/dev/null 2>&1; then
  echo "Kubernetes context '$KUBE_CONTEXT' is not reachable. Start it first (e.g. 'minikube start')." >&2
  exit 1
fi

# Determine image tag.
if [ "$BUILD" = true ]; then
  GIT_SHA="$(git -C "$PROJECT_DIR" rev-parse --short=7 HEAD 2>/dev/null || echo local)"
  IMAGE_TAG="local-${GIT_SHA}-$(date +%Y%m%d%H%M%S)"
  echo "Building images with tag: $IMAGE_TAG"
  docker build -t "lost-found:${IMAGE_TAG}" "$PROJECT_DIR/app"
  docker build -t "lost-found-notifier:${IMAGE_TAG}" -f "$PROJECT_DIR/Dockerfile.notifier" "$PROJECT_DIR"
  minikube image load "lost-found:${IMAGE_TAG}"
  minikube image load "lost-found-notifier:${IMAGE_TAG}"
else
  CURRENT_IMG="$(kubectl --context "$KUBE_CONTEXT" --namespace "$NAMESPACE" \
    get deployment/lost-found-notifier -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
  if [ -z "$CURRENT_IMG" ]; then
    echo "No existing deployment found. Re-run with './deploy.sh --build' to build and load images." >&2
    exit 1
  fi
  IMAGE_TAG="${CURRENT_IMG##*:}"
  echo "Reusing image tag: $IMAGE_TAG"
fi

# Warn (without reading values) if lost-found-smtp is missing when not updating it.
if [ "$UPDATE_SMTP_SECRET" = false ]; then
  if ! kubectl --context "$KUBE_CONTEXT" --namespace "$NAMESPACE" get secret lost-found-smtp >/dev/null 2>&1; then
    echo "WARNING: Secret 'lost-found-smtp' does not exist in namespace '$NAMESPACE'." >&2
    echo "         Run './deploy.sh --smtp-secret' to create it with your Gmail App Password." >&2
  fi
fi

# Build extra-vars JSON in a private temp file (never leaks secrets in ps or shell history).
TMP_VARS="$(mktemp)"
chmod 600 "$TMP_VARS"
trap 'rm -f "$TMP_VARS"' EXIT

SMTP_EMAIL=""
SMTP_PW=""
if [ "$UPDATE_SMTP_SECRET" = true ]; then
  read -r -p "Gmail address (SMTP_USER): " SMTP_EMAIL
  read -r -s -p "16-char Gmail App Password (SMTP_PASSWORD): " SMTP_PW && echo
  SMTP_PW="${SMTP_PW// /}"
fi

KUBE_CONTEXT="$KUBE_CONTEXT" \
NAMESPACE="$NAMESPACE" \
IMAGE_TAG="$IMAGE_TAG" \
DEMO="$DEMO" \
SMTP_EMAIL="$SMTP_EMAIL" \
SMTP_PW="$SMTP_PW" \
python3 - <<'EOF' > "$TMP_VARS"
import json, os

data = {
    "kube_context": os.environ["KUBE_CONTEXT"],
    "namespace": os.environ["NAMESPACE"],
    "build_image": False,
    "image_tag": os.environ["IMAGE_TAG"],
    "install_metrics_server": False,
}
if os.environ["DEMO"] == "true":
    data["reminder_delay_seconds"] = 60
if os.environ["SMTP_EMAIL"] or os.environ["SMTP_PW"]:
    data["smtp_user"] = os.environ["SMTP_EMAIL"]
    data["smtp_password"] = os.environ["SMTP_PW"]
print(json.dumps(data))
EOF
unset SMTP_EMAIL SMTP_PW

ansible-playbook -i "$PROJECT_DIR/ansible/inventory.ini" "$PROJECT_DIR/ansible/playbook.yml" -e "@$TMP_VARS"

if [ "$UPDATE_SMTP_SECRET" = true ]; then
  kubectl --context "$KUBE_CONTEXT" --namespace "$NAMESPACE" rollout restart deployment/lost-found-notifier
  kubectl --context "$KUBE_CONTEXT" --namespace "$NAMESPACE" rollout status deployment/lost-found-notifier --timeout=120s
fi

echo "--- Active notification config ---"
kubectl --context "$KUBE_CONTEXT" --namespace "$NAMESPACE" get configmap lost-found-config \
  -o go-template='{{range $k, $v := .data}}{{if or (eq $k "NOTIFICATION_CHANNEL") (eq $k "SMTP_HOST") (eq $k "SMTP_PORT") (eq $k "SMTP_FROM") (eq $k "SMTP_SECURE") (eq $k "REMINDER_DELAY_SECONDS") (eq $k "NOTIFY_EXCLUDE_POSTER")}}{{$k}}={{$v}}{{"\n"}}{{end}}{{end}}'
echo "SMTP secret keys: $(kubectl --context "$KUBE_CONTEXT" --namespace "$NAMESPACE" get secret lost-found-smtp -o go-template='{{range $k, $v := .data}}{{$k}} {{end}}' 2>/dev/null || echo 'MISSING')"
