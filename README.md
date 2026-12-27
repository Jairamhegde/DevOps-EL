# Lost & Found Portal

A web portal where students post items they have lost or found and contact each other to return them.
Only the person who posted an item can mark it as resolved. Contact details are visible to logged-in users.

**Built with:** Python (Flask, Gunicorn), PostgreSQL, Docker, Kubernetes (with autoscaling), Ansible, GitHub Actions, Jenkins, Trivy.

> Check it live here [lost-found](https://devops-el.onrender.com/)

## Quick start (no Docker needed)

```bash
pip install -r requirements-dev.txt
python app/app.py
```

Open http://localhost:5000, register an account and post an item. Without `DATABASE_URL` the app uses a local SQLite file.

Run the unit tests and full test suite:

```bash
python -m unittest discover -s tests -p "test_unit.py" -v
python -m pytest -q tests
```

Enable the local Git hooks (already enabled on this machine) so tests run automatically on every commit and push:

```bash
git config core.hooksPath .githooks
```

## Deploy to Kubernetes with Ansible

Needs Docker Desktop with Kubernetes enabled, plus Ansible and kubectl. Then run:

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml
```

Open http://localhost:30080. The playbook builds the image (tagged with the Git commit), installs metrics-server,
creates the secrets, deploys PostgreSQL and two app pods with a rolling update, and adds a Horizontal Pod Autoscaler (2 to 5 pods).

## Run CI/CD locally with Jenkins

Start the self-hosted Jenkins controller and PostgreSQL test database (requires Docker Desktop running):

```bash
docker compose -f jenkins/docker-compose.yml up -d --build
```

Open http://localhost:8081, unlock Jenkins with `docker exec lost-found-jenkins cat /var/jenkins_home/secrets/initialAdminPassword`,
and create a Pipeline job pointing to `Jenkinsfile`.

## Documentation

Full details (features, architecture, Docker, Kubernetes, Ansible, GitHub Actions & Jenkins CI/CD, security, limits): [docs/PROJECT.md](docs/PROJECT.md)
