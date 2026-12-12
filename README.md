# Lost & Found Portal

A web portal where students post items they have lost or found and contact each other to return them.
Only the person who posted an item can mark it as resolved. Contact details are visible to logged-in users.

**Built with:** Python (Flask, SQLite, Gunicorn), Docker, Kubernetes, Ansible.

## Quick start

```bash
pip install -r app/requirements.txt
python app/app.py
```

Open http://localhost:5000, register an account and post an item.

To run on Kubernetes with Ansible:

```bash
ansible-playbook -i ansible/inventory.ini ansible/playbook.yml
```

Then open http://localhost:30080.

## Documentation

Full details (features, architecture, Docker, Kubernetes, Ansible, security, limits): [docs/PROJECT.md](docs/PROJECT.md)
