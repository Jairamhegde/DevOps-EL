#!/usr/bin/env bash
set -euo pipefail

# Grant the jenkins user access to the mounted host Docker socket (when present).
if [ -S /var/run/docker.sock ]; then
  DOCKER_GID="$(stat -c '%g' /var/run/docker.sock)"
  DOCKER_GROUP="$(getent group "${DOCKER_GID}" | cut -d: -f1 || true)"
  if [ -z "${DOCKER_GROUP}" ]; then
    groupadd -g "${DOCKER_GID}" dockersock
    DOCKER_GROUP="dockersock"
  fi
  if ! id -nG jenkins | tr ' ' '\n' | grep -qx "${DOCKER_GROUP}"; then
    usermod -aG "${DOCKER_GROUP}" jenkins
  fi
fi

# Copy the read-only host kubeconfig into Jenkins' home without mutating the host file.
# Inside Docker Desktop containers, 127.0.0.1:6443 points at this container, so rewrite it
# to kubernetes.docker.internal:6443 (which is in Docker Desktop's API server TLS cert SANs).
if [ -r /host-kube/config ]; then
  mkdir -p /var/jenkins_home/.kube
  sed -E 's#https://(127\.0\.0\.1|localhost):6443#https://kubernetes.docker.internal:6443#g' \
    /host-kube/config > /var/jenkins_home/.kube/config
  chown -R jenkins:jenkins /var/jenkins_home/.kube
  chmod 700 /var/jenkins_home/.kube
  chmod 600 /var/jenkins_home/.kube/config
fi

# Allow Jenkins to clone or inspect the locally mounted repository if used for offline lab demos.
if [ -d /repo ]; then
  gosu jenkins git config --global --add safe.directory /repo || true
fi

# Drop root privileges and hand PID 1 over to tini -> Jenkins.
exec gosu jenkins /usr/bin/tini -- /usr/local/bin/jenkins.sh "$@"
