"""Tests for the Lost & Found Portal.

Run with SQLite (default):          pytest
Run against PostgreSQL:             DATABASE_URL=postgresql://user:pass@host/db pytest
"""
import os
import sys
import tempfile

import pytest

os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ["ADMIN_EMAILS"] = "admin@campus.edu"
if not os.environ.get("DATABASE_URL"):
    os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import app as portal  # noqa: E402


@pytest.fixture()
def client():
    db = portal.connect()
    if portal.USE_PG:
        db.execute("TRUNCATE items, users RESTART IDENTITY CASCADE")
    else:
        db.execute("DELETE FROM items")
        db.execute("DELETE FROM users")
    db.commit()
    db.close()
    portal.app.config["TESTING"] = True
    return portal.app.test_client()


def token(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf_token"]


def post(client, path, data=None, **kw):
    return client.post(path, data=dict(data or {}, csrf_token=token(client)), **kw)


def register(client, name="Asha", email="asha@campus.edu", password="password123", phone=""):
    return post(client, "/register", dict(name=name, email=email, password=password, phone=phone))


def logout(client):
    return post(client, "/logout")


def report_lost(client, name="Black umbrella"):
    return post(client, "/report", dict(name=name, description="Has a wooden handle", location="Library"))


def test_health_checks_database(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.get_json() == {"status": "ok"}


def test_board_is_public_but_hides_contact(client):
    register(client, phone="+91 98765 43210")
    report_lost(client)
    logout(client)
    page = client.get("/").get_data(as_text=True)
    assert "Black umbrella" in page
    assert "98765" not in page and "asha@campus.edu" not in page
    assert "to see contact details" in page


def test_contact_visible_to_logged_in_user(client):
    register(client, phone="+91 98765 43210")
    report_lost(client)
    assert "+91 98765 43210" in client.get("/").get_data(as_text=True)


def test_register_validation(client):
    assert register(client, password="short").status_code == 400
    assert register(client, email="not-an-email").status_code == 400
    assert register(client, phone="abc").status_code == 400
    assert register(client).status_code == 302
    logout(client)
    assert register(client).status_code == 400  # duplicate e-mail


def test_login_errors_do_not_reveal_accounts(client):
    register(client)
    logout(client)
    wrong_pw = post(client, "/login", dict(email="asha@campus.edu", password="wrongwrong"))
    unknown = post(client, "/login", dict(email="nobody@campus.edu", password="wrongwrong"))
    assert wrong_pw.status_code == unknown.status_code == 401
    assert "Wrong email or password." in wrong_pw.get_data(as_text=True)
    assert post(client, "/login", dict(email="ASHA@campus.edu", password="password123")).status_code == 302


def test_login_redirect_only_to_same_site(client):
    register(client)
    logout(client)
    r = post(client, "/login", dict(email="asha@campus.edu", password="password123", next="//evil.example"))
    assert r.headers["Location"] == "/"


def test_posting_requires_login(client):
    r = client.get("/report")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_post_without_csrf_token_is_rejected(client):
    register(client)
    r = client.post("/report", data=dict(name="x", description="y", location="z"))
    assert r.status_code == 400


def test_found_item_needs_pickup_spot(client):
    register(client)
    r = post(client, "/found", dict(name="Keys", description="Two keys", location="Canteen"))
    assert r.status_code == 400
    r = post(client, "/found", dict(name="Keys", description="Two keys", location="Canteen", collect_at="Security desk"))
    assert r.status_code == 302
    assert "Security desk" in client.get("/").get_data(as_text=True)


def test_search_is_case_insensitive_and_filters_by_type(client):
    register(client)
    report_lost(client, "Black umbrella")
    post(client, "/found", dict(name="Blue bottle", description="Steel", location="Gym", collect_at="Office"))
    assert "umbrella" in client.get("/?q=UMBRELLA").get_data(as_text=True)
    assert "Blue bottle" not in client.get("/?q=umbrella").get_data(as_text=True)
    lost_only = client.get("/?type=lost").get_data(as_text=True)
    assert "Black umbrella" in lost_only and "Blue bottle" not in lost_only


def item_id(client):
    return portal.connect().execute("SELECT id FROM items ORDER BY id DESC").fetchone()["id"]


def test_owner_can_close_own_post(client):
    register(client)
    report_lost(client)
    assert post(client, "/items/%d/resolve" % item_id(client)).status_code == 302
    assert "Received" in client.get("/").get_data(as_text=True)


def test_other_user_cannot_close_post(client):
    register(client)
    report_lost(client)
    logout(client)
    register(client, name="Ben", email="ben@campus.edu")
    assert post(client, "/items/%d/resolve" % item_id(client)).status_code == 403
    assert "Received" not in client.get("/").get_data(as_text=True)


def test_anonymous_cannot_close_post(client):
    register(client)
    report_lost(client)
    logout(client)
    r = post(client, "/items/%d/resolve" % item_id(client))
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_admin_can_close_any_post(client):
    register(client)
    report_lost(client)
    logout(client)
    register(client, name="Security", email="admin@campus.edu")
    assert post(client, "/items/%d/resolve" % item_id(client)).status_code == 302


def test_profile_update(client):
    register(client)
    assert post(client, "/profile", dict(name="Asha K", phone="123")).status_code == 400
    assert post(client, "/profile", dict(name="Asha K", phone="+91 98765 43210")).status_code == 302
    assert "Asha K" in client.get("/profile").get_data(as_text=True)
