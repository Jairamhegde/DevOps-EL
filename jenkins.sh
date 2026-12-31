#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$PROJECT_DIR/jenkins/docker-compose.yml"
ACTION="${1:-start}"
EXTRA_FLAG="${2:-}"

case "$ACTION" in
  start)
    echo "Starting Jenkins (auto-configured, no setup wizard)..."
    if [ "$EXTRA_FLAG" = "--build" ]; then
      docker compose -f "$COMPOSE_FILE" up -d --build
    else
      docker compose -f "$COMPOSE_FILE" up -d
    fi
    echo "Waiting for Jenkins to be ready on http://127.0.0.1:8081 ..."
    for _ in $(seq 1 60); do
      CODE="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8081/login || true)"
      if [ "$CODE" = "200" ]; then
        break
      fi
      sleep 2
    done
    echo ""
    echo "Jenkins URL  : http://127.0.0.1:8081"
    echo "Pipeline job : lost-found-pipeline (already created)"
    echo "Username     : ${JENKINS_ADMIN_USER:-admin}"
    if [ -n "${JENKINS_ADMIN_PASSWORD:-}" ]; then
      echo "Password     : (using your JENKINS_ADMIN_PASSWORD env var)"
    else
      PW="$(docker exec lost-found-jenkins cat /var/jenkins_home/.admin_password 2>/dev/null || true)"
      if [ -n "$PW" ]; then
        echo "Password     : $PW"
      else
        echo "Password     : (already set previously)"
      fi
    fi
    echo "Stop anytime : ./jenkins.sh stop"
    ;;
  stop)
    docker compose -f "$COMPOSE_FILE" down
    echo "Jenkins stopped (setup and job history are preserved in jenkins_home volume)."
    ;;
  status)
    docker compose -f "$COMPOSE_FILE" ps
    ;;
  creds)
    echo "Username: ${JENKINS_ADMIN_USER:-admin}"
    docker exec lost-found-jenkins cat /var/jenkins_home/.admin_password 2>/dev/null \
      || echo "No generated password file found (a custom password may have been set)."
    ;;
  -h|--help)
    cat <<'EOF'
Usage: ./jenkins.sh [start|stop|status|creds]

  start   Start Jenkins with admin user and lost-found-pipeline pre-created (default)
  stop    Stop Jenkins while keeping setup and job history
  status  Show Jenkins & postgres-ci container status
  creds   Show the auto-generated admin password (if used)
EOF
    ;;
  *)
    echo "Unknown command: $ACTION (use: start | stop | status | creds)" >&2
    exit 1
    ;;
esac
