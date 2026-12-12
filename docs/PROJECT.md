# DevOps-Based Lost & Found Portal: Full Documentation

Students post items they have lost or found, search the board, and contact each other to return them.
The project also shows a complete DevOps flow: Docker, Kubernetes, Ansible and persistent storage.

## Features

- **Public board:** anyone can browse and search items, and filter by Lost or Found.
- **Accounts:** users register and sign in with their email and a password (at least 8 characters).
- **Posting:** logged-in users post a lost item, or a found item with a pickup spot.
- **Contact details:** shown only to logged-in users. Each post shows the poster's phone number from
  their profile, or their email if they have not added one.
- **Profile:** users can change their name and add an optional phone number.
- **Closing a post:** only the poster (or an admin) can close it. Found items are marked "resolved" and
  lost items "received".
- **Admins:** can close any post, including old posts that have no owner.

## Pages and routes

| Route | Who can use it | Purpose |
| --- | --- | --- |
| `/` | Everyone | Board with search and filters |
| `/register`, `/login` | Everyone | Create an account, sign in |
| `/logout` | Logged-in users | Sign out |
| `/profile` | Logged-in users | Edit name and phone number |
| `/report`, `/found` | Logged-in users | Post a lost or found item |
| `/items/<id>/resolve` | Owner or admin | Close a post |
| `/health` | Kubernetes | Readiness and liveness check |

## Data

SQLite database stored at `/data/lost_found.db` on the persistent volume.

- `users`: name, email (unique), phone, password hash, admin flag.
- `items`: type, name, description, location, pickup spot, resolved flag, owner (`user_id`).

Columns added in later versions are created automatically at start-up, so existing data is kept.

## Security

- Passwords are hashed with Werkzeug, never stored as plain text.
- Every form carries a CSRF token, and session cookies are HttpOnly and SameSite.
- Ownership is checked on the server, so a hidden button is not the only protection.
- The session key comes from a Kubernetes Secret created by Ansible, never from Git.

| Requirement | Solution | Files |
| --- | --- | --- |
| Web application | Python Flask app | `app/app.py`, `app/templates/` |
| Docker | Image that runs the app with gunicorn | `app/Dockerfile` |
| Kubernetes | Deployment and NodePort Service | `k8s/deployment.yaml`, `k8s/service.yaml` |
| Ansible | Playbook that configures and deploys the app | `ansible/playbook.yml` |
| Login and secrets | Accounts in SQLite, session key in a Kubernetes Secret | `app/app.py`, `ansible/playbook.yml` |
| Persistent storage | SQLite database on a PersistentVolumeClaim | `k8s/pvc.yaml` |

## How it works

```text
Browser -> Service (port 30080) -> Pod running Flask -> /data/lost_found.db -> Persistent volume
```

Ansible builds the image, sets the portal name in a ConfigMap, applies the Kubernetes files,
and waits for the app to be ready.

## Project structure

```text
app/       Flask app and Dockerfile
k8s/       Kubernetes storage, deployment and service
ansible/   Inventory, playbook and ConfigMap template
```

## Step 1: Run the app with Python

Run from the project folder in PowerShell:

```bash
pip install -r app/requirements.txt
```

```bash
python app/app.py
```

Open http://localhost:5000, then press `Ctrl+C` to stop.

## Step 2: Run the app with Docker

Start Docker Desktop, then build the image:

```bash
docker build -t lost-found:1.0 app
```

```bash
docker run --rm -p 8080:5000 -v lost-found-data:/data lost-found:1.0
```

Open http://localhost:8080. Items stay in the `lost-found-data` volume after the container stops.

## Step 3: Enable Kubernetes

1. Open Docker Desktop and go to **Settings > Kubernetes**.
2. Turn on Kubernetes and choose the **kubeadm** cluster type.
3. Click **Apply** and wait until Kubernetes shows as running.

Check the node is ready:

```bash
kubectl --context docker-desktop get nodes
```

## Step 4: Deploy with kubectl

This shows what Ansible automates in Step 5. The app reads its login key from a Secret, so create
it first:

```bash
kubectl --context docker-desktop create secret generic lost-found-secret --from-literal=SECRET_KEY=$(openssl rand -hex 24)
```

```bash
kubectl --context docker-desktop apply -f k8s
```

```bash
kubectl --context docker-desktop rollout status deployment/lost-found
```

Open http://localhost:30080.

## Step 5: Deploy with Ansible

Ansible runs on Linux, so on Windows it runs inside WSL.

1. Install Ubuntu from PowerShell, then restart if asked:

   ```bash
   wsl --install -d Ubuntu
   ```

2. In Docker Desktop, go to **Settings > Resources > WSL Integration** and turn on **Ubuntu**.

3. Open Ubuntu and install Ansible:

   ```bash
   sudo apt update && sudo apt install -y ansible
   ```

4. Check Ubuntu can see the cluster:

   ```bash
   kubectl config get-contexts
   ```

   If `docker-desktop` is not listed, link your Windows config. Replace `<windows-user>` with your
   Windows user name:

   ```bash
   mkdir -p ~/.kube && ln -s /mnt/c/Users/<windows-user>/.kube/config ~/.kube/config
   ```

5. Run the playbook:

   ```bash
   cd "/mnt/d/Projects/Devops PBL"
   ```

   ```bash
   ansible-playbook -i ansible/inventory.ini ansible/playbook.yml
   ```

To change the name shown on the portal:

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml -e "portal_name='CSE Lost & Found'"
```

## Step 6: Prove the data is persistent

1. Open http://localhost:30080 and report an item.
2. Delete the pod:

   ```bash
   kubectl --context docker-desktop delete pod -l app=lost-found
   ```

3. Wait for the new pod:

   ```bash
   kubectl --context docker-desktop rollout status deployment/lost-found
   ```

4. Refresh the page. The item is still there, because the data is stored on the volume.

## Useful commands

```bash
kubectl --context docker-desktop get pods,pvc,svc
```

```bash
kubectl --context docker-desktop logs deployment/lost-found
```

Remove the app but keep the data:

```bash
kubectl --context docker-desktop delete -f k8s/deployment.yaml -f k8s/service.yaml
```

Remove everything, including all stored items:

```bash
kubectl --context docker-desktop delete -f k8s
```

## Design choices and limits

- **One replica:** SQLite is a single file, so only one pod runs at a time. The app is briefly
  unavailable during a restart. Running more replicas would need a database server such as PostgreSQL.
- **Named cluster:** every command uses `--context docker-desktop`, so nothing is deployed to another
  cluster by mistake.
- **Accounts:** anyone can browse, but posting needs an account. Contact details are shown only to
  logged-in users. Only the person who posted an item can mark it as resolved (found items) or
  received (lost items), and this is enforced on the server. Admins can close any item. Make someone
  an admin by listing their email in `admin_emails`, then registering with it:
  `-e "admin_emails=security@campus.edu"`. Items posted before accounts existed have no owner, so
  only admins can close them.
- **Contact details:** users sign in with their email. A phone number is optional and is added on the
  Profile page. Posts show the poster's current phone number, or their email if they have none, and
  only to logged-in users.
- **Not included:** password reset, email verification and login rate limiting.
- **No HTTPS:** the app runs over plain HTTP.
