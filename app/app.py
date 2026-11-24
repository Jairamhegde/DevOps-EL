import os
import sqlite3

from flask import Flask, g, redirect, render_template, request, url_for

# Both settings come from the environment, so Docker and Kubernetes can change them.
DB_PATH = os.environ.get("DB_PATH", "data/lost_found.db")
PORTAL_NAME = os.environ.get("PORTAL_NAME", "Campus Lost & Found")

app = Flask(__name__)


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS items (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            type        TEXT NOT NULL,
            name        TEXT NOT NULL,
            description TEXT NOT NULL,
            location    TEXT NOT NULL,
            contact     TEXT NOT NULL,
            resolved    INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.commit()
    db.close()


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.context_processor
def add_portal_name():
    return {"portal_name": PORTAL_NAME}


@app.route("/")
def index():
    item_type = request.args.get("type", "")
    search = request.args.get("q", "").strip()

    query = "SELECT * FROM items WHERE 1 = 1"
    params = []
    if item_type in ("lost", "found"):
        query += " AND type = ?"
        params.append(item_type)
    if search:
        query += " AND (name LIKE ? OR description LIKE ? OR location LIKE ?)"
        params += [f"%{search}%"] * 3
    query += " ORDER BY resolved, id DESC"

    items = get_db().execute(query, params).fetchall()
    return render_template("index.html", items=items, item_type=item_type, search=search)


@app.route("/report", methods=["GET", "POST"])
def report():
    if request.method == "GET":
        return render_template("report.html", form={}, error=None)

    fields = ["type", "name", "description", "location", "contact"]
    form = {field: request.form.get(field, "").strip() for field in fields}

    if form["type"] not in ("lost", "found") or not all(form.values()):
        return render_template("report.html", form=form, error="Please fill in every field."), 400

    db = get_db()
    db.execute(
        "INSERT INTO items (type, name, description, location, contact) VALUES (?, ?, ?, ?, ?)",
        [form[field] for field in fields],
    )
    db.commit()
    return redirect(url_for("index"))


@app.route("/items/<int:item_id>/resolve", methods=["POST"])
def resolve(item_id):
    db = get_db()
    db.execute("UPDATE items SET resolved = 1 WHERE id = ?", (item_id,))
    db.commit()
    return redirect(url_for("index"))


# Kubernetes calls this to check the app and its database are working.
@app.route("/health")
def health():
    get_db().execute("SELECT 1")
    return {"status": "ok"}


init_db()

if __name__ == "__main__":
    app.run(debug=True)
