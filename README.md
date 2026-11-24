# DevOps-Based Lost & Found Portal

Students report lost or found items, search the list, and mark items as returned.

| Requirement | Solution | Files |
| --- | --- | --- |
| Web application | Python Flask app | `app/app.py`, `app/templates/` |
| Docker | Image that runs the app with gunicorn | `app/Dockerfile` |
| Kubernetes | Deployment and NodePort Service | `k8s/deployment.yaml`, `k8s/service.yaml` |
| Ansible | Playbook that configures and deploys the app | `ansible/playbook.yml` |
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

This shows what Ansible automates in Step 5.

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
- **No login:** anyone who can open the portal can add items or mark them as returned, and contact
  details are visible to all. This is fine for a local demo, but a real deployment needs login.
- **No HTTPS:** the app runs over plain HTTP.
