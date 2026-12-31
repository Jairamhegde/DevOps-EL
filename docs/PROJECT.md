# DevOps-Based Lost & Found Portal: Full Documentation

Students post items they have lost or found, search the board, and contact each other to return them.
The project also shows a complete DevOps flow: Docker, Kubernetes (with autoscaling), Ansible and CI/CD.

## Features

- **Public board:** anyone can browse and search items, and filter by Lost or Found.
- **Accounts:** users register and sign in with their email and a password (at least 8 characters).
- **Posting:** logged-in users post a lost item, or a found item with a pickup spot.
- **Contact details:** shown only to logged-in users. Each post shows the poster's phone number from
  their profile, or their email if they have not added one.
- **Profile:** users can change their name and add an optional phone number.
- **Closing or deleting a post:** only the poster (or an admin) can close or delete it. Found items are marked "resolved" and lost items "received", and both resolving and deleting remove the item's Kubernetes pod and cancel pending reminders.
- **Per-item Kubernetes pods (when running on K8s):** every newly posted item creates a lightweight hardened `busybox:1.36` pod (`lf-item-<id>-<hex>`), reconciled every 2 minutes by a `CronJob` (`k8s/reconciler-cronjob.yaml`).
- **Ansible notifications & 2-day reminders:** a dedicated single-replica worker (`lost-found-notifier`) runs `ansible/notify.yml` to notify every registered user on new posts and send a one-time reminder after 2 days (`REMINDER_DELAY_SECONDS`, default `172800`) if the item is still active.
- **Admins:** can close or delete any post, including old posts that have no owner.

## Pages and routes

| Route | Who can use it | Purpose |
| --- | --- | --- |
| `/` | Everyone | Board with search and filters |
| `/register`, `/login` | Everyone | Create an account, sign in |
| `/logout` | Logged-in users | Sign out |
| `/profile` | Logged-in users | Edit name and phone number |
| `/report`, `/found` | Logged-in users | Post a lost or found item |
| `/items/<id>/resolve` | Owner or admin | Close a post, cancel pending notifications, and delete its item pod |
| `/items/<id>/delete` | Owner or admin | Soft-delete a post from the board, cancel pending notifications, and delete its item pod |
| `/health` | Kubernetes | Readiness and liveness check (also queries the database) |

## Data

The app stores data in **PostgreSQL** when `DATABASE_URL` is set (Kubernetes) and in a SQLite file
(`DB_PATH`, default `data/lost_found.db`) when it is not (local runs and tests). The same SQL runs on both.

- `users`: name, email (unique), phone, password hash, admin flag.
- `items`: type, name, description, location, pickup spot, resolved flag, owner (`user_id`), `pod_name`, `pod_state`, `pod_error`, `deleted_at`.
- `notification_jobs`: DB outbox for `'created'` and `'reminder'` events (unique per `(item_id, event_type, reminder_seq)`).
- `notification_deliveries`: per-recipient delivery log (unique per `(job_id, user_id)`) so retries never double-send.

On SQLite, columns added in later versions are created automatically at start-up. On PostgreSQL the tables are
created at start-up under an advisory lock, so several pods starting together do not clash.

## Security

- Passwords are hashed with Werkzeug, never stored as plain text.
- Every form carries a CSRF token, and session cookies are HttpOnly and SameSite.
- Ownership is checked on the server, so a hidden button is not the only protection.
- The session key and the database password come from Kubernetes Secrets created by Ansible, never from Git.

| Requirement | Solution | Files |
| --- | --- | --- |
| Web application | Python Flask app | `app/app.py`, `app/templates/` |
| Docker | Image that runs the app with gunicorn | `app/Dockerfile` |
| Kubernetes | Deployment (rolling updates), NodePort Service, PostgreSQL | `k8s/deployment.yaml`, `k8s/service.yaml`, `k8s/postgres.yaml` |
| Autoscaling | Horizontal Pod Autoscaler, 2 to 5 pods at 70% CPU | `k8s/hpa.yaml` |
| Ansible | Playbook that builds, configures and deploys the app | `ansible/playbook.yml` |
| CI/CD (Cloud) | Tests, YAML/Ansible checks, Trivy scan, GHCR publish, optional CD | `.github/workflows/ci.yml` |
| CI/CD (Self-hosted) | Jenkins server (`localhost:8081`) + declarative pipeline deploying to K8s | `Jenkinsfile`, `jenkins/` |
| Tests | pytest, run on SQLite and PostgreSQL | `tests/test_app.py` |
| Login and secrets | Accounts in the database, secrets in Kubernetes Secrets | `app/app.py`, `ansible/playbook.yml` |
| Persistent storage | PostgreSQL data on a PersistentVolumeClaim | `k8s/postgres.yaml` |

## How it works

```text
Browser -> Service (port 30080) -> 2 to 5 app pods (Flask + gunicorn) -> postgres Service -> PostgreSQL pod -> Persistent volume
                                          ^
                          HPA adds or removes pods based on CPU (metrics-server)
```

Ansible builds the image (tagged with the Git commit), installs metrics-server if missing, creates the secrets,
sets the portal name in a ConfigMap, deploys PostgreSQL, rolls the app out, and waits for it to be ready.

## Project structure

```text
app/       Flask app and Dockerfile
tests/     pytest tests
k8s/       PostgreSQL, app deployment, service and autoscaler
ansible/   Inventory, playbook and ConfigMap template
jenkins/   Self-hosted Jenkins Docker Compose setup, Dockerfile, plugins and entrypoint
Jenkinsfile Declarative Jenkins CI/CD pipeline
.github/   GitHub Actions CI/CD workflow
```

## Step 1: Run the app and the tests with Python

```bash
pip install -r requirements-dev.txt
```

```bash
python -m unittest discover -s tests -p "test_unit.py" -v
python -m pytest -q tests
```

Enable automatic test hooks on every local `git commit` and `git push` (after cloning):

```bash
git config core.hooksPath .githooks
```

- **Pre-commit** (`.githooks/pre-commit`): runs `tests/test_unit.py` (`unittest`) and blocks commits on failure.
- **Pre-push** (`.githooks/pre-push`): runs the full `pytest` suite (falling back to `unittest` if `pytest` is absent) and blocks pushes on failure.

```bash
python app/app.py
```

Open http://localhost:5000, then press `Ctrl+C` to stop. To run the tests against PostgreSQL, set
`DATABASE_URL=postgresql://user:password@host/dbname` first.

## Step 2: Run the app with Docker

Start Docker Desktop, then build the image:

```bash
docker build -t lost-found:dev app
```

```bash
docker run --rm -p 8080:5000 lost-found:dev
```

Open http://localhost:8080. This container uses SQLite inside the container, so data is lost when it stops.

## Step 3: Enable Kubernetes

1. Open Docker Desktop and go to **Settings > Kubernetes**.
2. Turn on Kubernetes and choose the **kubeadm** cluster type.
3. Click **Apply** and wait until Kubernetes shows as running.

```bash
kubectl --context docker-desktop get nodes
```

## Step 4: Deploy with Ansible

Ansible runs on Linux, so on Windows it runs inside WSL (Ubuntu) with Docker Desktop's WSL integration.

```bash
sudo apt update && sudo apt install -y ansible
```

```bash
cd "/mnt/d/Projects/Devops PBL"
```

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml
```

Useful options:

```bash
# change the name shown on the portal
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml -e "portal_name='CSE Lost & Found'"

# make a registered email an admin
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml -e "admin_emails=security@campus.edu"

# deploy into another namespace (for a test copy)
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml -e namespace=lf-test
```

## Step 5: CI/CD (GitHub Actions + Jenkins)

### 5A. Cloud CI/CD with GitHub Actions

`.github/workflows/ci.yml` runs tests on **every push (all branches)**, **every pull request**, **merge queues (`merge_group`)**, and **PR merges** (via the resulting `push` event on the target branch), plus manual **Run workflow** dispatch. Image publishing and CD run only on `main`:

1. **test:** checks Python syntax, validates Kubernetes/Ansible YAML, runs `ansible-playbook --syntax-check`, runs `tests/test_unit.py` with `unittest`, runs the full `pytest` suite on SQLite and on a `postgres:16-alpine` service, and uploads JUnit XML reports.
2. **image:** on pushes or manual runs on `main`, builds `app/Dockerfile`, scans it with Trivy (`aquasecurity/trivy-action@v0.36.0`, report-only for `HIGH,CRITICAL`), and pushes to `ghcr.io/<owner>/lost-found` with `sha-<commit>` and `latest` tags (`packages: write` is scoped strictly to this job).
3. **deploy-render (optional CD):** enabled only when repo variable `RENDER_DEPLOY_ENABLED=true` and secret `RENDER_DEPLOY_HOOK_URL` are set.
4. **deploy-k8s (optional CD):** enabled only when repo variable `K8S_SELF_HOSTED_ENABLED=true` and a `self-hosted` runner is connected.

> **Tip:** On GitHub, enable a branch protection rule for `main` requiring the `Static checks & tests` status check before merging a PR.

To deploy an image that GitHub Actions has already pushed (make the package public, or add an image pull secret first):

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml \
  -e registry=ghcr.io/<owner> -e build_image=false -e image_tag=sha-<commit>
```

To build locally and push to a registry yourself, set only `-e registry=ghcr.io/<owner>` after `docker login`.

### 5B. Self-hosted CI/CD Server with Jenkins

`jenkins/` runs a real Jenkins LTS controller (`http://127.0.0.1:8081`) pre-installed with Docker CLI, Buildx, `kubectl`, `ansible-core`, `PyYAML`, Python venv tools, and pipeline plugins, alongside an internal `postgres:16-alpine` CI database (`postgres-ci`).

> **Security note:** Mounting `/var/run/docker.sock` gives Jenkins Docker-level privileges on your local machine. Jenkins is bound strictly to `127.0.0.1:8081` for local lab use.

1. Start Docker Desktop with Kubernetes enabled, then start Jenkins:

```bash
docker compose -f jenkins/docker-compose.yml up -d --build
```

2. Retrieve the one-time unlock password:

```bash
docker exec lost-found-jenkins cat /var/jenkins_home/secrets/initialAdminPassword
```

3. Open http://localhost:8081, paste the password, choose **Skip plugin selection** (plugins are already pre-installed) or continue, and create your admin user.
4. Click **New Item** -> enter `lost-found-pipeline` -> select **Pipeline** -> **OK**.
5. Under **Pipeline**, choose **Pipeline script from SCM** -> **Git**:
   - **After pushing to GitHub:** Repository URL `https://github.com/Jairamhegde/DepOps-EL.git`, Branch `*/main`, Script Path `Jenkinsfile`. (Optionally enable **Poll SCM** with `H/5 * * * *` or a GitHub webhook.)
   - **Local demo before pushing:** Repository URL `/repo`, Branch `*/main`, Script Path `Jenkinsfile`. (Only committed changes in Git are built.)
6. Click **Save**, then **Build Now** (after the first run, it shows **Build with Parameters** for `RUN_SECURITY_SCAN`, `PUSH_TO_REGISTRY`, `REGISTRY`, `DEPLOY_TO_K8S`, `PORTAL_NAME`, and `NAMESPACE`).

To optionally push images from Jenkins to GHCR, add a **Username with password** credential with ID `ghcr-credentials` in **Manage Jenkins -> Credentials** (username: GitHub username, password: PAT with `write:packages`).

`Jenkinsfile` runs these stages:

1. **Checkout & Version** — computes `sha-<short-commit>-b<build>` image tag.
2. **Install & Static Checks** — installs `requirements-dev.txt`, checks Python syntax, validates YAML, runs `ansible-playbook --syntax-check`.
3. **Unit Tests**, **Test (SQLite)**, and **Test (PostgreSQL)** — runs `unittest` and `pytest`, archiving JUnit XML reports.
4. **Build Docker Image** — builds `lost-found:<tag>` from `app/`.
5. **Security Scan (Trivy)** — scans the built image with pinned `aquasec/trivy:0.77.0` (report-only).
6. **Push Image to Registry** — optional, only when `PUSH_TO_REGISTRY` and `REGISTRY` are set.
7. **Deploy to Kubernetes (Ansible)** — triggers a rolling update on `docker-desktop` without rebuilding the tested image.
8. **Verify Health** — checks `kubectl rollout status` and `http://host.docker.internal:30080/health`.

Stop Jenkins (keeps job history in the `jenkins_home` volume):

```bash
docker compose -f jenkins/docker-compose.yml down
```

## Step 6: Autoscaling

The Horizontal Pod Autoscaler keeps between 2 and 5 pods and targets 70% of the requested CPU. It needs metrics-server,
which the playbook installs (with `--kubelet-insecure-tls`, which Docker Desktop needs).

```bash
kubectl --context docker-desktop get hpa lost-found
```

```bash
kubectl --context docker-desktop top pods
```

To see it scale, start some load and watch:

```bash
kubectl --context docker-desktop create deployment load-generator --image=busybox:1.36 --replicas=3 -- /bin/sh -c "while true; do wget -q -O- http://lost-found/ >/dev/null; done"
kubectl --context docker-desktop get hpa lost-found --watch
kubectl --context docker-desktop delete deployment load-generator
```

## Step 7: Rolling updates, rollbacks and persistence

Every run of the playbook with a new image tag starts a rolling update: a new pod starts, becomes ready, and only then
is an old pod stopped (`maxUnavailable: 0`), so users see no downtime.

```bash
kubectl --context docker-desktop rollout history deployment/lost-found
```

```bash
kubectl --context docker-desktop rollout undo deployment/lost-found
```

To prove the data is persistent, post an item, delete the database pod, and refresh:

```bash
kubectl --context docker-desktop delete pod -l app=postgres
```

The item is still there because PostgreSQL stores its data on a PersistentVolumeClaim.

## Useful commands

```bash
kubectl --context docker-desktop get pods,pvc,svc,hpa
```

```bash
kubectl --context docker-desktop logs deployment/lost-found
```

Remove the app but keep the database data:

```bash
kubectl --context docker-desktop delete -f k8s/deployment.yaml -f k8s/service.yaml -f k8s/hpa.yaml
```

Remove everything, including all stored items:

```bash
kubectl --context docker-desktop delete -f k8s
```

## Design choices and limits

- **PostgreSQL, not SQLite, on Kubernetes:** SQLite is a single file, so only one pod could use it. With PostgreSQL
  every app pod shares one database, which makes several replicas, rolling updates and autoscaling safe.
- **One database pod:** PostgreSQL itself runs as a single pod on a persistent volume, so the database is briefly unavailable
  if its pod restarts and it is not replicated. A production setup would use a managed database or a replicated operator.
- **Named cluster:** every command uses `--context docker-desktop`, so nothing is deployed to another
  cluster by mistake.
- **Image tags:** images are tagged with the Git commit, so each deployment can be traced and rolled back.
- **Accounts:** anyone can browse, but posting needs an account. Contact details are shown only to
  logged-in users. Only the person who posted an item can close it, enforced on the server. Make someone
  an admin by listing their email in `admin_emails`, then registering with it.
- **Not included:** password reset, email verification, login rate limiting, HTTPS, and a Prometheus/Grafana stack
  (only metrics-server, probes and `kubectl logs` are used for monitoring).
- **Moving from the old SQLite version:** the older deployment kept its data in a SQLite file on the `lost-found-data`
  volume. The PostgreSQL version starts with an empty database; the old volume is left untouched.
