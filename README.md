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

Requires Docker Desktop (or a local cluster) with Kubernetes enabled, Ansible, and `kubectl`:

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml
```

Open http://localhost:30080. The playbook builds the image (tagged with the Git commit), installs `metrics-server`, creates secrets once, deploys PostgreSQL and two app pods with a rolling update, and configures a Horizontal Pod Autoscaler (2 to 5 pods).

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
