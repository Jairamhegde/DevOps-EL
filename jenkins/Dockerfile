FROM jenkins/jenkins:lts

USER root

# Core utilities, privilege drop (gosu), and Python for pytest & Ansible.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gnupg \
    gosu \
    python3 \
    python3-pip \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

# Install Docker CLI (client only — connects to the host engine via docker.sock).
RUN install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && . /etc/os-release \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" \
       > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends docker-ce-cli docker-buildx-plugin \
    && rm -rf /var/lib/apt/lists/*

# Install kubectl (latest stable release) with SHA-256 checksum verification.
RUN ARCH="$(dpkg --print-architecture)" \
    && KUBECTL_VERSION="$(curl -fsSL https://dl.k8s.io/release/stable.txt)" \
    && curl -fsSLo /tmp/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${ARCH}/kubectl" \
    && curl -fsSLo /tmp/kubectl.sha256 "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${ARCH}/kubectl.sha256" \
    && echo "$(cat /tmp/kubectl.sha256)  /tmp/kubectl" | sha256sum -c - \
    && install -m 0755 /tmp/kubectl /usr/local/bin/kubectl \
    && rm -f /tmp/kubectl /tmp/kubectl.sha256

# Install Ansible and PyYAML inside a dedicated venv to avoid Debian PEP 668 conflicts.
RUN python3 -m venv /opt/ci-tools \
    && /opt/ci-tools/bin/pip install --no-cache-dir ansible-core PyYAML \
    && ln -s /opt/ci-tools/bin/ansible /usr/local/bin/ansible \
    && ln -s /opt/ci-tools/bin/ansible-playbook /usr/local/bin/ansible-playbook

# Install Jenkins plugins as the jenkins user for clean ownership.
COPY plugins.txt /usr/share/jenkins/ref/plugins.txt
RUN chown jenkins:jenkins /usr/share/jenkins/ref/plugins.txt \
    && gosu jenkins jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/plugins.txt

# Auto-create admin user and lost-found-pipeline job on first boot (no manual wizard).
COPY init.groovy.d/ /usr/share/jenkins/ref/init.groovy.d/
RUN chown -R jenkins:jenkins /usr/share/jenkins/ref/init.groovy.d/

COPY entrypoint.sh /usr/local/bin/jenkins-entrypoint.sh
RUN chmod 0755 /usr/local/bin/jenkins-entrypoint.sh

EXPOSE 8080 50000

# Entrypoint configures docker.sock group and kubeconfig copy, then drops to user 'jenkins'.
ENTRYPOINT ["/usr/local/bin/jenkins-entrypoint.sh"]
