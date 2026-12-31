# Campus Lost & Found Portal

A web portal where students post lost or found items and contact each other to return them.
Only the person who posted an item (or an admin) can mark it as resolved, and contact details are visible only to logged-in users.

**Live Demo:** https://devops-el.onrender.com/ *(free tier may take ~30–50s to wake up after inactivity)*

**Built with:** Python (Flask, Gunicorn), SQLite / PostgreSQL, Docker, Kubernetes (with HPA), Ansible, GitHub Actions, Jenkins, Trivy.

## Quick start (Ubuntu, no Docker needed)

```bash
# 1. Install Python tools (if not already installed)
sudo apt update && sudo apt install -y python3 python3-venv python3-pip git

# 2. Clone and enter the project
git clone <your-repo-url>
cd "Devops PBL"

# 3. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 4. Install dependencies and run the app
pip install -r requirements-dev.txt
python app/app.py
```

Open http://localhost:5000, register an account, and post an item. Without `DATABASE_URL`, the app uses a local SQLite database (`data/lost_found.db`). To use PostgreSQL instead, export `DATABASE_URL="postgresql://user:password@host/dbname"` before running.

## Tests & Git hooks

```bash
python -m unittest discover -s tests -p "test_unit.py" -v
python -m pytest -q tests
```

Enable local Git hooks so tests run automatically on commit and push:

```bash
git config core.hooksPath .githooks
```

## Deploy to Kubernetes with Ansible

Requires Docker Desktop (or Minikube — override with `-e kube_context=minikube`), Ansible (`community.general`), and `kubectl`:

```bash
ansible-galaxy collection install -r ansible/requirements.yml
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml
```

Open http://localhost:30080 (and Mailpit notification inbox at http://localhost:30025). The playbook builds both the web app and Ansible notifier images (tagged with the Git commit), installs `metrics-server`, creates secrets once, applies least-privilege RBAC, deploys PostgreSQL, Mailpit, the app (2–5 pods with HPA), the per-item pod reconciler `CronJob`, and the single-replica Ansible notifier `Deployment`.

- **Per-item pods:** Every newly posted lost/found item creates a lightweight hardened `busybox:1.36` pod (`lf-item-<id>-<hex>`). Marking the item **resolved/received** or **deleting** it deletes its pod and cancels pending notifications.
- **Ansible notifications & 2-day reminders:** Every newly registered post queues an Ansible notification to all registered users. Active items still unresolved after 2 days (`REMINDER_DELAY_SECONDS`, default `172800`) receive a one-time reminder. For a quick demo, override `-e reminder_delay_seconds=60`.

## Run CI/CD locally with Jenkins

Start the self-hosted Jenkins controller and PostgreSQL test database (requires Docker):

```bash
docker compose -f jenkins/docker-compose.yml up -d --build
```

Open http://localhost:8081, unlock Jenkins with:

```bash
docker exec lost-found-jenkins cat /var/jenkins_home/secrets/initialAdminPassword
```

Then create a Pipeline job pointing to `Jenkinsfile`.

## Documentation

Full details (features, architecture, Docker, Kubernetes, Ansible, GitHub Actions & Jenkins CI/CD, security, limits): [docs/PROJECT.md](docs/PROJECT.md)
