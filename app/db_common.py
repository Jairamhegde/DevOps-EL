"""Shared database schema, migrations, UTC timestamp helpers, and outbox SQL.

Kept free of Flask/Werkzeug dependencies so the web app, pod reconciler CronJob,
and Ansible notifier worker can all share the exact same schema and helpers.
"""
from datetime import datetime, timedelta, timezone
import os
import sqlite3
import time

UTC_FMT = "%Y-%m-%d %H:%M:%S"
ADVISORY_LOCK_ID = 7311


def utc_now():
    """Return the current UTC timestamp formatted consistently for SQLite & PostgreSQL."""
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def utc_after(seconds, base=None):
    """Return a UTC timestamp string offset by `seconds` from `base` (or now)."""
    dt = parse_utc(base) if isinstance(base, str) else (base or datetime.now(timezone.utc))
    return (dt + timedelta(seconds=seconds)).strftime(UTC_FMT)


def parse_utc(value):
    """Parse a stored UTC timestamp string into a timezone-aware datetime."""
    if not value:
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1]
    raw = raw.replace("T", " ")[:19]
    return datetime.strptime(raw, UTC_FMT).replace(tzinfo=timezone.utc)


def is_postgres_url(database_url):
    return bool(database_url) and database_url.startswith("postgres")


class DBConnection:
    """Thin DB wrapper allowing SQL written with `?` placeholders on SQLite & PostgreSQL."""

    def __init__(self, conn, use_pg=False):
        self.conn = conn
        self.use_pg = use_pg

    def execute(self, sql, params=()):
        if self.use_pg:
            sql = sql.replace("?", "%s")
        return self.conn.execute(sql, params)

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


def open_connection(database_url="", db_path="data/lost_found.db"):
    """Open a DBConnection using PostgreSQL when `database_url` is set, else SQLite."""
    use_pg = is_postgres_url(database_url)
    if use_pg:
        import psycopg
        from psycopg.rows import dict_row

        return DBConnection(psycopg.connect(database_url, row_factory=dict_row), use_pg=True)
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return DBConnection(conn, use_pg=False)


PG_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id            SERIAL PRIMARY KEY,
        name          TEXT NOT NULL,
        email         TEXT NOT NULL UNIQUE,
        phone         TEXT NOT NULL DEFAULT '',
        password_hash TEXT NOT NULL,
        is_admin      INTEGER NOT NULL DEFAULT 0,
        created_at    TEXT NOT NULL DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS items (
        id            SERIAL PRIMARY KEY,
        type          TEXT NOT NULL,
        name          TEXT NOT NULL,
        description   TEXT NOT NULL,
        location      TEXT NOT NULL,
        contact       TEXT NOT NULL,
        reporter_name TEXT NOT NULL DEFAULT '',
        collect_at    TEXT NOT NULL DEFAULT '',
        resolved      INTEGER NOT NULL DEFAULT 0,
        user_id       INTEGER REFERENCES users(id),
        pod_name      TEXT NOT NULL DEFAULT '',
        pod_state     TEXT NOT NULL DEFAULT 'none',
        pod_error     TEXT NOT NULL DEFAULT '',
        deleted_at    TEXT,
        created_at    TEXT NOT NULL DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_jobs (
        id              SERIAL PRIMARY KEY,
        item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
        event_type      TEXT NOT NULL,
        reminder_seq    INTEGER NOT NULL DEFAULT 0,
        status          TEXT NOT NULL DEFAULT 'pending',
        attempts        INTEGER NOT NULL DEFAULT 0,
        max_attempts    INTEGER NOT NULL DEFAULT 5,
        next_attempt_at TEXT NOT NULL,
        locked_at       TEXT,
        last_error      TEXT NOT NULL DEFAULT '',
        created_at      TEXT NOT NULL,
        sent_at         TEXT,
        UNIQUE (item_id, event_type, reminder_seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_deliveries (
        id         SERIAL PRIMARY KEY,
        job_id     INTEGER NOT NULL REFERENCES notification_jobs(id) ON DELETE CASCADE,
        user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        email      TEXT NOT NULL,
        status     TEXT NOT NULL DEFAULT 'pending',
        sent_at    TEXT,
        error      TEXT NOT NULL DEFAULT '',
        UNIQUE (job_id, user_id)
    )
    """,
)

PG_ALTER_MIGRATIONS = (
    "ALTER TABLE items ADD COLUMN IF NOT EXISTS pod_name TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE items ADD COLUMN IF NOT EXISTS pod_state TEXT NOT NULL DEFAULT 'none'",
    "ALTER TABLE items ADD COLUMN IF NOT EXISTS pod_error TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE items ADD COLUMN IF NOT EXISTS deleted_at TEXT",
    "CREATE INDEX IF NOT EXISTS idx_notification_jobs_due ON notification_jobs (status, next_attempt_at)",
    "CREATE INDEX IF NOT EXISTS idx_items_active_reminders ON items (resolved, deleted_at, created_at)",
)

SQLITE_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        name          TEXT NOT NULL,
        email         TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        is_admin      INTEGER NOT NULL DEFAULT 0,
        created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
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
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_jobs (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
        event_type      TEXT NOT NULL,
        reminder_seq    INTEGER NOT NULL DEFAULT 0,
        status          TEXT NOT NULL DEFAULT 'pending',
        attempts        INTEGER NOT NULL DEFAULT 0,
        max_attempts    INTEGER NOT NULL DEFAULT 5,
        next_attempt_at TEXT NOT NULL,
        locked_at       TEXT,
        last_error      TEXT NOT NULL DEFAULT '',
        created_at      TEXT NOT NULL,
        sent_at         TEXT,
        UNIQUE (item_id, event_type, reminder_seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_deliveries (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id     INTEGER NOT NULL REFERENCES notification_jobs(id) ON DELETE CASCADE,
        user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        email      TEXT NOT NULL,
        status     TEXT NOT NULL DEFAULT 'pending',
        sent_at    TEXT,
        error      TEXT NOT NULL DEFAULT '',
        UNIQUE (job_id, user_id)
    )
    """,
)

SQLITE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_notification_jobs_due ON notification_jobs (status, next_attempt_at)",
    "CREATE INDEX IF NOT EXISTS idx_items_active_reminders ON items (resolved, deleted_at, created_at)",
)

SQLITE_USER_COLUMNS = (
    ("phone", "TEXT NOT NULL DEFAULT ''"),
)

SQLITE_ITEM_COLUMNS = (
    ("reporter_name", "TEXT NOT NULL DEFAULT ''"),
    ("collect_at", "TEXT NOT NULL DEFAULT ''"),
    ("user_id", "INTEGER REFERENCES users(id)"),
    ("pod_name", "TEXT NOT NULL DEFAULT ''"),
    ("pod_state", "TEXT NOT NULL DEFAULT 'none'"),
    ("pod_error", "TEXT NOT NULL DEFAULT ''"),
    ("deleted_at", "TEXT"),
)


def init_postgres_schema(database_url, retries=30, retry_delay=2.0):
    import psycopg

    db = None
    for attempt in range(retries):
        try:
            db = open_connection(database_url=database_url)
            break
        except psycopg.OperationalError:
            if attempt == retries - 1:
                raise
            time.sleep(retry_delay)
    # Several replicas start at once; advisory lock ensures only one migrates at a time.
    db.execute(f"SELECT pg_advisory_xact_lock({ADVISORY_LOCK_ID})")
    for ddl in PG_SCHEMA:
        db.execute(ddl)
    for ddl in PG_ALTER_MIGRATIONS:
        db.execute(ddl)
    db.commit()
    db.close()


def init_sqlite_schema(db_path):
    db = open_connection(database_url="", db_path=db_path)
    for ddl in SQLITE_SCHEMA:
        db.execute(ddl)
    existing_user_cols = {row[1] for row in db.execute("PRAGMA table_info(users)")}
    for column, ddl in SQLITE_USER_COLUMNS:
        if column not in existing_user_cols:
            db.execute(f"ALTER TABLE users ADD COLUMN {column} {ddl}")
    existing_item_cols = {row[1] for row in db.execute("PRAGMA table_info(items)")}
    for column, ddl in SQLITE_ITEM_COLUMNS:
        if column not in existing_item_cols:
            db.execute(f"ALTER TABLE items ADD COLUMN {column} {ddl}")
    for ddl in SQLITE_INDEXES:
        db.execute(ddl)
    db.commit()
    db.close()


def init_schema(database_url="", db_path="data/lost_found.db", retries=30, retry_delay=2.0):
    if is_postgres_url(database_url):
        init_postgres_schema(database_url, retries=retries, retry_delay=retry_delay)
    else:
        init_sqlite_schema(db_path)


def enqueue_notification_job(db, item_id, event_type, reminder_seq=0, now=None, use_pg=False):
    """Idempotently enqueue a notification job for an item."""
    stamp = now or utc_now()
    if use_pg:
        sql = (
            "INSERT INTO notification_jobs"
            " (item_id, event_type, reminder_seq, status, next_attempt_at, created_at)"
            " VALUES (?, ?, ?, 'pending', ?, ?)"
            " ON CONFLICT (item_id, event_type, reminder_seq) DO NOTHING"
        )
    else:
        sql = (
            "INSERT OR IGNORE INTO notification_jobs"
            " (item_id, event_type, reminder_seq, status, next_attempt_at, created_at)"
            " VALUES (?, ?, ?, 'pending', ?, ?)"
        )
    cur = db.execute(sql, (item_id, event_type, reminder_seq, stamp, stamp))
    return cur.rowcount > 0


def cancel_pending_jobs(db, item_id, event_types=("created", "reminder"), reason="item closed"):
    """Cancel any unsent notification jobs for an item."""
    placeholders = ", ".join("?" for _ in event_types)
    params = [reason[:200], item_id, *event_types]
    cur = db.execute(
        f"UPDATE notification_jobs SET status = 'cancelled', locked_at = NULL, last_error = ?"
        f" WHERE item_id = ? AND event_type IN ({placeholders}) AND status IN ('pending', 'partial')",
        params,
    )
    return cur.rowcount
