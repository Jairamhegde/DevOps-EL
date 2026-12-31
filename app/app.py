import functools
import os
import secrets
import sqlite3

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from db_common import (PG_SCHEMA, cancel_pending_jobs, enqueue_notification_job,
                       init_postgres_schema, init_sqlite_schema, utc_now)
from pod_manager import build_pod_manager_from_env, make_pod_name

# All settings come from the environment, so Docker and Kubernetes can change them.
# With DATABASE_URL set (Kubernetes) the app uses PostgreSQL, so many replicas can share one database.
# Without it (local runs, tests) the app falls back to a SQLite file at DB_PATH.
DATABASE_URL = os.environ.get("DATABASE_URL", "")
USE_PG = DATABASE_URL.startswith("postgres")
DB_PATH = os.environ.get("DB_PATH", "data/lost_found.db")
PORTAL_NAME = os.environ.get("PORTAL_NAME", "Campus Lost & Found")
# Accounts with these emails become admins (for example the security desk) when they register.
ADMIN_EMAILS = {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()}

if USE_PG:
    import psycopg
    from psycopg.rows import dict_row

app = Flask(__name__)


class Database:
    """Thin wrapper so the same SQL (written with ? placeholders) runs on SQLite and PostgreSQL."""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=()):
        if USE_PG:
            sql = sql.replace("?", "%s")
        return self.conn.execute(sql, params)

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


def connect():
    if USE_PG:
        return Database(psycopg.connect(DATABASE_URL, row_factory=dict_row))
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return Database(conn)


# SQLite's LIKE ignores case; PostgreSQL needs ILIKE for the same behaviour.
LIKE = "ILIKE" if USE_PG else "LIKE"


def init_db():
    if USE_PG:
        init_postgres_schema(DATABASE_URL)
        return
    init_sqlite_schema(DB_PATH)


def load_secret_key():
    """Use SECRET_KEY if set, otherwise create one next to the database.

    Gunicorn runs several workers, and they must share one key or logins would break.
    """
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    path = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "secret_key")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path) as f:
        return f.read().strip()


init_db()
pod_manager = build_pod_manager_from_env()
app.config.update(
    SECRET_KEY=load_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.before_request
def load_user_and_check_csrf():
    g.user = None
    if "user_id" in session:
        g.user = get_db().execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
        if g.user is None:
            session.clear()

    # Every form carries a token that only this browser session knows.
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, session.get("csrf_token", "")):
            abort(400, "Invalid or missing form token. Go back, reload the page and try again.")


@app.context_processor
def add_template_globals():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return {
        "portal_name": PORTAL_NAME,
        "user": g.get("user"),
        "csrf_token": session["csrf_token"],
        "can_manage": can_manage,
    }


def can_manage(item):
    """Only the person who posted an item (or an admin) may close it."""
    user = g.get("user")
    if user is None:
        return False
    return bool(user["is_admin"]) or (item["user_id"] is not None and item["user_id"] == user["id"])


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in first.")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def clean_phone(raw):
    """Return (phone, error). An empty phone is allowed; it just means no number is shown."""
    phone = raw.strip()
    if not phone:
        return "", None
    if not all(c.isdigit() or c in "+-() " for c in phone) or sum(c.isdigit() for c in phone) < 7:
        return phone, "Please enter a valid phone number, for example +91 98765 43210."
    return phone, None


def safe_next(target):
    # Only allow redirects to paths on this site.
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("index")


@app.route("/")
def index():
    item_type = request.args.get("type", "")
    search = request.args.get("q", "").strip()

    # The contact shown on a post comes from the poster's profile, so it stays up to date.
    query = (
        "SELECT items.*, users.phone AS owner_phone, users.email AS owner_email, users.name AS owner_name"
        " FROM items LEFT JOIN users ON users.id = items.user_id WHERE items.deleted_at IS NULL"
    )
    params = []
    if item_type in ("lost", "found"):
        query += " AND items.type = ?"
        params.append(item_type)
    if search:
        query += f" AND (items.name {LIKE} ? OR items.description {LIKE} ? OR items.location {LIKE} ?)"
        params += [f"%{search}%"] * 3
    query += " ORDER BY items.resolved, items.id DESC"

    items = get_db().execute(query, params).fetchall()
    return render_template("index.html", items=items, item_type=item_type, search=search)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html", form={}, error=None)

    form = {f: request.form.get(f, "").strip() for f in ("name", "email", "phone")}
    password = request.form.get("password", "")
    email = form["email"].lower()

    error = None
    if not form["name"] or not email or not password:
        error = "Please fill in every field."
    elif "@" not in email or "." not in email.split("@")[-1]:
        error = "Please enter a valid email address."
    elif len(password) < 8:
        error = "Password must be at least 8 characters."
    elif get_db().execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        error = "An account with this email already exists."
    else:
        form["phone"], error = clean_phone(form["phone"])
    if error:
        return render_template("register.html", form=form, error=error), 400

    db = get_db()
    new_id = db.execute(
        "INSERT INTO users (name, email, phone, password_hash, is_admin) VALUES (?, ?, ?, ?, ?) RETURNING id",
        (form["name"], email, form["phone"], generate_password_hash(password), int(email in ADMIN_EMAILS)),
    ).fetchone()["id"]
    db.commit()
    session.clear()
    session["user_id"] = new_id
    return redirect(url_for("index"))


@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = request.values.get("next", "")
    if request.method == "GET":
        return render_template("login.html", form={}, error=None, next_url=next_url)

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    row = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        # One message for both cases, so the form does not reveal which emails have accounts.
        return render_template("login.html", form={"email": email}, error="Wrong email or password.",
                               next_url=next_url), 401

    session.clear()
    session["user_id"] = row["id"]
    return redirect(safe_next(next_url))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "GET":
        return render_template("profile.html", form={"name": g.user["name"], "phone": g.user["phone"]}, error=None)

    name = request.form.get("name", "").strip()
    phone, error = clean_phone(request.form.get("phone", ""))
    if not name:
        error = "Please enter your name."
    if error:
        return render_template("profile.html", form={"name": name, "phone": phone}, error=error), 400

    db = get_db()
    db.execute("UPDATE users SET name = ?, phone = ? WHERE id = ?", (name, phone, g.user["id"]))
    db.commit()
    flash("Profile saved.")
    return redirect(url_for("profile"))


def handle_report(item_type):
    template_args = {"item_type": item_type}
    if request.method == "GET":
        return render_template("report.html", form={}, error=None, **template_args)

    fields = ["name", "description", "location"]
    if item_type == "found":
        fields.append("collect_at")
    form = {field: request.form.get(field, "").strip() for field in fields}

    error = None
    if not all(form.values()):
        error = "Please fill in every field."
    if error:
        return render_template("report.html", form=form, error=error, **template_args), 400

    form.setdefault("collect_at", "")
    now = utc_now()
    db = get_db()
    item_id = db.execute(
        "INSERT INTO items (type, name, description, location, contact, reporter_name, collect_at, user_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        [item_type, form["name"], form["description"], form["location"], "",
         g.user["name"], form["collect_at"], g.user["id"], now],
    ).fetchone()["id"]
    pod_name = ""
    if pod_manager.enabled:
        pod_name = make_pod_name(item_id)
        db.execute(
            "UPDATE items SET pod_name = ?, pod_state = 'pending_create' WHERE id = ?",
            (pod_name, item_id),
        )
    enqueue_notification_job(db, item_id, "created", reminder_seq=0, now=now, use_pg=USE_PG)
    db.commit()

    # Call K8s API outside the DB transaction so network latency never holds DB locks.
    if pod_manager.enabled and pod_name:
        result = pod_manager.create_pod({
            "id": item_id,
            "type": item_type,
            "name": form["name"],
            "location": form["location"],
            "resolved": 0,
            "pod_name": pod_name,
        })
        db.execute(
            "UPDATE items SET pod_state = ?, pod_error = ?"
            " WHERE id = ? AND resolved = 0 AND deleted_at IS NULL AND pod_state IN ('pending_create', 'capped')",
            (result.state, result.error[:250], item_id),
        )
        db.commit()
    return redirect(url_for("index"))


@app.route("/report", methods=["GET", "POST"])
@login_required
def report():
    return handle_report("lost")


@app.route("/found", methods=["GET", "POST"])
@login_required
def found():
    return handle_report("found")


@app.route("/items/<int:item_id>/resolve", methods=["POST"])
@login_required
def resolve(item_id):
    db = get_db()
    item = db.execute("SELECT * FROM items WHERE id = ? AND deleted_at IS NULL", (item_id,)).fetchone()
    if item is None:
        abort(404)
    # Checked on the server, so hiding the button is not the only protection.
    if not can_manage(item):
        abort(403)
    pod_name = item["pod_name"] or ""
    should_delete_pod = bool(pod_name) and item["pod_state"] != "deleted"
    if should_delete_pod:
        db.execute(
            "UPDATE items SET resolved = 1, pod_state = 'pending_delete'"
            " WHERE id = ? AND deleted_at IS NULL",
            (item_id,),
        )
    else:
        db.execute("UPDATE items SET resolved = 1 WHERE id = ? AND deleted_at IS NULL", (item_id,))
    cancel_pending_jobs(db, item_id, event_types=("created", "reminder"), reason="item resolved")
    db.commit()

    # Pods are deleted on resolve and on delete, outside the DB transaction.
    if should_delete_pod and pod_manager.enabled:
        result = pod_manager.delete_pod(pod_name)
        db.execute(
            "UPDATE items SET pod_state = ?, pod_error = ? WHERE id = ?",
            (result.state, result.error[:250], item_id),
        )
        db.commit()
    return redirect(url_for("index"))


@app.route("/items/<int:item_id>/delete", methods=["POST"])
@login_required
def delete_item(item_id):
    db = get_db()
    item = db.execute("SELECT * FROM items WHERE id = ? AND deleted_at IS NULL", (item_id,)).fetchone()
    if item is None:
        abort(404)
    if not can_manage(item):
        abort(403)
    now = utc_now()
    pod_name = item["pod_name"] or ""
    should_delete_pod = bool(pod_name) and item["pod_state"] != "deleted"
    # Soft-delete keeps the row until the reconciler confirms the pod is gone.
    if should_delete_pod:
        cur = db.execute(
            "UPDATE items SET deleted_at = ?, pod_state = 'pending_delete'"
            " WHERE id = ? AND deleted_at IS NULL",
            (now, item_id),
        )
    else:
        cur = db.execute(
            "UPDATE items SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
            (now, item_id),
        )
    if cur.rowcount == 0:
        db.commit()
        abort(404)
    cancel_pending_jobs(db, item_id, event_types=("created", "reminder"), reason="item deleted")
    db.commit()

    if should_delete_pod and pod_manager.enabled:
        result = pod_manager.delete_pod(pod_name)
        db.execute(
            "UPDATE items SET pod_state = ?, pod_error = ? WHERE id = ?",
            (result.state, result.error[:250], item_id),
        )
        db.commit()
    return redirect(url_for("index"))


@app.errorhandler(403)
def forbidden(error):
    return render_template("message.html", title="Not allowed",
                           message="Only the person who posted this item can close it."), 403


@app.errorhandler(400)
def bad_request(error):
    return render_template("message.html", title="Request failed", message=error.description), 400


# Kubernetes calls this to check the app and its database are working.
@app.route("/health")
def health():
    get_db().execute("SELECT 1")
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(debug=True)
