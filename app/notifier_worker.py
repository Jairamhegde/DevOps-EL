"""Background worker that schedules 2-day reminders and dispatches notifications via Ansible.

Runs as a dedicated single-replica Deployment with no Kubernetes ServiceAccount token.
"""
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

from db_common import init_schema, is_postgres_url, open_connection, parse_utc, utc_after, utc_now

CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_INVENTORY = os.path.join(REPO_ROOT, "ansible", "inventory.ini")
DEFAULT_PLAYBOOK = os.path.join(REPO_ROOT, "ansible", "notify.yml")


def is_truthy(raw):
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def sanitize_subject(raw, max_len=150):
    return CONTROL_CHARS_RE.sub(" ", str(raw or "")).strip()[:max_len]


def backoff_seconds(attempts):
    return min(1800, 30 * (4 ** max(0, int(attempts) - 1)))


def _build_subject(event_type, item):
    prefix = "Reminder (2 days active)" if event_type == "reminder" else "New"
    return sanitize_subject(f"[{prefix}] {item['type'].upper()}: {item['name']}")


def recover_stale_locks(db, now=None, stale_seconds=300):
    stamp = now or utc_now()
    cutoff = utc_after(-int(stale_seconds), base=stamp)
    cur = db.execute(
        "UPDATE notification_jobs SET status = 'pending', locked_at = NULL,"
        " last_error = 'recovered stale lock'"
        " WHERE status = 'processing' AND locked_at IS NOT NULL AND locked_at <= ?",
        (cutoff,),
    )
    if cur.rowcount:
        db.commit()
    return cur.rowcount


def enqueue_due_reminders(
    db,
    now=None,
    delay_seconds=172800,
    max_reminders=1,
    max_per_tick=5,
    use_pg=False,
):
    """Find active unresolved items past their reminder threshold and enqueue at most 1 reminder each."""
    if max_reminders <= 0 or max_per_tick <= 0:
        return 0
    stamp = now or utc_now()
    now_dt = parse_utc(stamp)
    cutoff = utc_after(-int(delay_seconds), base=stamp)

    candidates = db.execute(
        "SELECT id, created_at FROM items"
        " WHERE resolved = 0 AND deleted_at IS NULL AND created_at <= ?"
        " ORDER BY id ASC",
        (cutoff,),
    ).fetchall()

    enqueued = 0
    for row in candidates:
        if enqueued >= max_per_tick:
            break
        existing = db.execute(
            "SELECT COUNT(*) AS cnt, MAX(reminder_seq) AS max_seq"
            " FROM notification_jobs WHERE item_id = ? AND event_type = 'reminder'",
            (row["id"],),
        ).fetchone()
        cnt = int(existing["cnt"] or 0)
        max_seq = int(existing["max_seq"] or 0)
        if cnt >= max_reminders:
            continue
        next_seq = max_seq + 1
        created_dt = parse_utc(row["created_at"])
        if created_dt is None:
            continue
        due_seconds = next_seq * int(delay_seconds)
        if (now_dt - created_dt).total_seconds() < due_seconds:
            continue

        if use_pg:
            sql = (
                "INSERT INTO notification_jobs"
                " (item_id, event_type, reminder_seq, status, next_attempt_at, created_at)"
                " VALUES (?, 'reminder', ?, 'pending', ?, ?)"
                " ON CONFLICT (item_id, event_type, reminder_seq) DO NOTHING"
            )
        else:
            sql = (
                "INSERT OR IGNORE INTO notification_jobs"
                " (item_id, event_type, reminder_seq, status, next_attempt_at, created_at)"
                " VALUES (?, 'reminder', ?, 'pending', ?, ?)"
            )
        cur = db.execute(sql, (row["id"], next_seq, stamp, stamp))
        if cur.rowcount > 0:
            enqueued += 1

    if enqueued:
        db.commit()
    return enqueued


def claim_next_job(db, now=None):
    stamp = now or utc_now()
    row = db.execute(
        "SELECT * FROM notification_jobs"
        " WHERE status IN ('pending', 'partial') AND next_attempt_at <= ?"
        " ORDER BY next_attempt_at ASC, id ASC LIMIT 1",
        (stamp,),
    ).fetchone()
    if row is None:
        return None
    cur = db.execute(
        "UPDATE notification_jobs"
        " SET status = 'processing', locked_at = ?, attempts = attempts + 1"
        " WHERE id = ? AND status IN ('pending', 'partial')",
        (stamp, row["id"]),
    )
    db.commit()
    if cur.rowcount == 0:
        return None
    claimed = db.execute("SELECT * FROM notification_jobs WHERE id = ?", (row["id"],)).fetchone()
    return dict(claimed)


def materialize_recipients(db, job_id, item, exclude_poster=False, use_pg=False):
    """Snapshot registered users into notification_deliveries and return only unsent rows."""
    if exclude_poster and item.get("user_id") is not None:
        users = db.execute("SELECT id, name, email FROM users WHERE id != ? ORDER BY id ASC", (item["user_id"],)).fetchall()
    else:
        users = db.execute("SELECT id, name, email FROM users ORDER BY id ASC").fetchall()

    for u in users:
        if use_pg:
            sql = (
                "INSERT INTO notification_deliveries (job_id, user_id, email, status)"
                " VALUES (?, ?, ?, 'pending')"
                " ON CONFLICT (job_id, user_id) DO NOTHING"
            )
        else:
            sql = (
                "INSERT OR IGNORE INTO notification_deliveries (job_id, user_id, email, status)"
                " VALUES (?, ?, ?, 'pending')"
            )
        db.execute(sql, (job_id, u["id"], u["email"]))
    db.commit()

    rows = db.execute(
        "SELECT d.user_id, d.email, COALESCE(u.name, 'Campus user') AS name"
        " FROM notification_deliveries d LEFT JOIN users u ON u.id = d.user_id"
        " WHERE d.job_id = ? AND d.status != 'sent'"
        " ORDER BY d.user_id ASC",
        (job_id,),
    ).fetchall()
    return [{"user_id": r["user_id"], "name": r["name"], "email": r["email"]} for r in rows]


def _write_private_json(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def run_ansible_notifier(
    payload,
    inventory=DEFAULT_INVENTORY,
    playbook=DEFAULT_PLAYBOOK,
    timeout=120,
    extra_env=None,
):
    """Execute ansible/notify.yml with private temp JSON files and return parsed delivery results."""
    with tempfile.TemporaryDirectory(prefix="lf-notify-") as tmp:
        payload_file = os.path.join(tmp, "payload.json")
        result_file = os.path.join(tmp, "result.json")
        vars_file = os.path.join(tmp, "vars.json")
        _write_private_json(payload_file, payload)
        _write_private_json(vars_file, {"payload_file": payload_file, "result_file": result_file})

        env = dict(os.environ)
        if extra_env:
            env.update(extra_env)

        proc = subprocess.run(
            ["ansible-playbook", "-i", inventory, playbook, "-e", f"@{vars_file}"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            raw_out = (proc.stdout or "").strip()
            raw_err = (proc.stderr or "").strip()
            err = (raw_out[-250:] if raw_out else raw_err[-250:]) or f"ansible exit {proc.returncode}"
            raise RuntimeError(CONTROL_CHARS_RE.sub(" ", err)[:250])
        if not os.path.exists(result_file):
            raise RuntimeError("ansible notify playbook did not write result_file")
        with open(result_file, "r", encoding="utf-8") as fh:
            return json.load(fh)


def _cancel_job(db, job_id, reason):
    db.execute(
        "UPDATE notification_jobs SET status = 'cancelled', locked_at = NULL, last_error = ? WHERE id = ?",
        (reason[:250], job_id),
    )
    db.commit()


def process_next_job(
    db,
    now=None,
    portal_name="Campus Lost & Found",
    portal_url="http://localhost:30080",
    exclude_poster=False,
    use_pg=False,
    runner=run_ansible_notifier,
):
    stamp = now or utc_now()
    job = claim_next_job(db, now=stamp)
    if job is None:
        return None

    job_id = job["id"]
    item = db.execute("SELECT * FROM items WHERE id = ?", (job["item_id"],)).fetchone()
    if item is None or item["deleted_at"] is not None:
        _cancel_job(db, job_id, "item deleted before dispatch")
        return {"job_id": job_id, "status": "cancelled"}
    if item["resolved"]:
        _cancel_job(db, job_id, "item resolved before dispatch")
        return {"job_id": job_id, "status": "cancelled"}

    item_dict = dict(item)
    pending_recipients = materialize_recipients(
        db, job_id, item_dict, exclude_poster=exclude_poster, use_pg=use_pg
    )
    if not pending_recipients:
        db.execute(
            "UPDATE notification_jobs SET status = 'sent', locked_at = NULL, sent_at = ?, last_error = ''"
            " WHERE id = ?",
            (stamp, job_id),
        )
        db.commit()
        return {"job_id": job_id, "status": "sent", "recipients": 0}

    payload = {
        "event_type": job["event_type"],
        "reminder_seq": job["reminder_seq"],
        "subject": _build_subject(job["event_type"], item_dict),
        "portal_name": portal_name,
        "portal_url": portal_url,
        "item": {
            "id": item_dict["id"],
            "type": item_dict["type"],
            "name": item_dict["name"],
            "description": item_dict["description"],
            "location": item_dict["location"],
            "collect_at": item_dict.get("collect_at", ""),
            "reporter_name": item_dict.get("reporter_name", ""),
        },
        "recipients": pending_recipients,
    }

    runner_error = ""
    results_by_user = {}
    try:
        output = runner(payload)
        for entry in output.get("results", []):
            results_by_user[int(entry["user_id"])] = entry
    except Exception as exc:
        runner_error = CONTROL_CHARS_RE.sub(" ", str(exc))[:250]

    for rec in pending_recipients:
        uid = int(rec["user_id"])
        entry = results_by_user.get(uid)
        if entry and entry.get("status") == "sent":
            db.execute(
                "UPDATE notification_deliveries SET status = 'sent', sent_at = ?, error = ''"
                " WHERE job_id = ? AND user_id = ?",
                (stamp, job_id, uid),
            )
        else:
            err = (entry.get("error") if entry else runner_error) or "delivery failed"
            db.execute(
                "UPDATE notification_deliveries SET status = 'failed', error = ?"
                " WHERE job_id = ? AND user_id = ?",
                (str(err)[:200], job_id, uid),
            )

    counts = db.execute(
        "SELECT"
        " SUM(CASE WHEN status = 'sent' THEN 1 ELSE 0 END) AS sent_cnt,"
        " SUM(CASE WHEN status != 'sent' THEN 1 ELSE 0 END) AS unsent_cnt"
        " FROM notification_deliveries WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    sent_cnt = int(counts["sent_cnt"] or 0)
    unsent_cnt = int(counts["unsent_cnt"] or 0)

    if unsent_cnt == 0:
        final_status = "sent"
        db.execute(
            "UPDATE notification_jobs SET status = 'sent', locked_at = NULL, sent_at = ?, last_error = ''"
            " WHERE id = ?",
            (stamp, job_id),
        )
    elif int(job["attempts"]) >= int(job["max_attempts"]):
        final_status = "partial" if sent_cnt > 0 else "failed"
        db.execute(
            "UPDATE notification_jobs SET status = ?, locked_at = NULL, last_error = ? WHERE id = ?",
            (final_status, runner_error or f"{unsent_cnt} recipient(s) failed", job_id),
        )
    else:
        final_status = "partial" if sent_cnt > 0 else "pending"
        next_at = utc_after(backoff_seconds(job["attempts"]), base=stamp)
        db.execute(
            "UPDATE notification_jobs SET status = ?, locked_at = NULL, next_attempt_at = ?, last_error = ?"
            " WHERE id = ?",
            (final_status, next_at, runner_error or f"{unsent_cnt} recipient(s) pending retry", job_id),
        )
    db.commit()
    return {"job_id": job_id, "status": final_status, "sent": sent_cnt, "unsent": unsent_cnt}


def main():
    database_url = os.environ.get("DATABASE_URL", "")
    db_path = os.environ.get("DB_PATH", "data/lost_found.db")
    use_pg = is_postgres_url(database_url)
    portal_name = os.environ.get("PORTAL_NAME", "Campus Lost & Found")
    portal_url = os.environ.get("PORTAL_URL", "http://localhost:30080")
    delay_seconds = int(os.environ.get("REMINDER_DELAY_SECONDS", "172800"))
    max_reminders = int(os.environ.get("MAX_REMINDERS_PER_ITEM", "1"))
    max_per_tick = int(os.environ.get("MAX_REMINDERS_PER_TICK", "5"))
    exclude_poster = is_truthy(os.environ.get("NOTIFY_EXCLUDE_POSTER", "false"))
    poll_interval = max(1, int(os.environ.get("POLL_INTERVAL_SECONDS", "10")))
    reminder_interval = max(1, int(os.environ.get("REMINDER_CHECK_INTERVAL_SECONDS", "60")))
    stale_lock_seconds = max(30, int(os.environ.get("STALE_LOCK_SECONDS", "300")))
    ansible_timeout = max(10, int(os.environ.get("ANSIBLE_TIMEOUT_SECONDS", "120")))
    inventory = os.environ.get("ANSIBLE_INVENTORY", DEFAULT_INVENTORY)
    playbook = os.environ.get("ANSIBLE_PLAYBOOK", DEFAULT_PLAYBOOK)

    init_schema(database_url=database_url, db_path=db_path)

    stop = {"flag": False}

    def _handle_stop(signum, frame):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    def _runner(payload):
        return run_ansible_notifier(
            payload, inventory=inventory, playbook=playbook, timeout=ansible_timeout
        )

    print(
        json.dumps({
            "event": "notifier_started",
            "channel": os.environ.get("NOTIFICATION_CHANNEL", "smtp"),
            "reminder_delay_seconds": delay_seconds,
            "max_reminders_per_item": max_reminders,
        }),
        flush=True,
    )

    last_reminder_check = 0.0
    while not stop["flag"]:
        try:
            db = open_connection(database_url=database_url, db_path=db_path)
            try:
                recovered = recover_stale_locks(db, stale_seconds=stale_lock_seconds)
                if recovered:
                    print(json.dumps({"event": "recovered_stale_locks", "count": recovered}), flush=True)

                now_mono = time.monotonic()
                if now_mono - last_reminder_check >= reminder_interval:
                    enqueued = enqueue_due_reminders(
                        db,
                        delay_seconds=delay_seconds,
                        max_reminders=max_reminders,
                        max_per_tick=max_per_tick,
                        use_pg=use_pg,
                    )
                    last_reminder_check = now_mono
                    if enqueued:
                        print(json.dumps({"event": "reminders_enqueued", "count": enqueued}), flush=True)

                while not stop["flag"]:
                    result = process_next_job(
                        db,
                        portal_name=portal_name,
                        portal_url=portal_url,
                        exclude_poster=exclude_poster,
                        use_pg=use_pg,
                        runner=_runner,
                    )
                    if result is None:
                        break
                    print(json.dumps({"event": "job_processed", **result}), flush=True)
            finally:
                db.close()
        except Exception as exc:
            print(json.dumps({"event": "worker_error", "error": str(exc)[:250]}), flush=True)

        slept = 0.0
        while not stop["flag"] and slept < poll_interval:
            step = min(1.0, poll_interval - slept)
            time.sleep(step)
            slept += step

    print(json.dumps({"event": "notifier_stopped"}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
