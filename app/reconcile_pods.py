"""Reconciles desired per-item Kubernetes pod state in the DB against live cluster pods.

Rules:
- Active unresolved items (resolved = 0, deleted_at IS NULL) must have a running pod.
- Resolved OR deleted items (resolved = 1 or deleted_at IS NOT NULL) must NOT have a pod.
- Truly orphaned managed pods (no matching DB row at all) are deleted.
"""
import json
import os
import sys

from db_common import init_schema, open_connection
from pod_manager import build_pod_manager_from_env, validate_pod_name


def reconcile_once(db, pod_manager):
    stats = {
        "created": 0,
        "deleted_resolved": 0,
        "deleted_orphans": 0,
        "kept_deleted_unresolved": 0,
        "repaired_state": 0,
        "capped": 0,
        "errors": 0,
    }
    if not getattr(pod_manager, "enabled", False):
        stats["skipped"] = True
        return stats

    try:
        raw_pods = pod_manager.list_managed_pods()
    except Exception as exc:
        stats["errors"] += 1
        stats["list_error"] = str(exc)[:250]
        return stats

    live_pods = {
        p["metadata"]["name"]
        for p in raw_pods
        if p.get("metadata", {}).get("name") and not p.get("metadata", {}).get("deletionTimestamp")
    }

    rows = db.execute(
        "SELECT id, type, name, location, resolved, deleted_at, pod_name, pod_state"
        " FROM items WHERE pod_name != ''"
    ).fetchall()
    rows = [dict(r) for r in rows]
    known_pod_names = {r["pod_name"] for r in rows}

    # 1. Delete pods for resolved or deleted items FIRST so capacity is freed for pending creates.
    for row in rows:
        if row["resolved"] or row["deleted_at"] is not None:
            pod_name = row["pod_name"]
            if pod_name in live_pods or row["pod_state"] == "pending_delete":
                result = pod_manager.delete_pod(pod_name)
                db.execute(
                    "UPDATE items SET pod_state = ?, pod_error = ? WHERE id = ?",
                    (result.state, result.error[:250], row["id"]),
                )
                if result.ok:
                    stats["deleted_resolved"] += 1
                    live_pods.discard(pod_name)
                else:
                    stats["errors"] += 1

    # 2. Delete truly orphaned managed pods (pod not present in DB at all).
    for pod_name in sorted(live_pods - known_pod_names):
        try:
            validate_pod_name(pod_name)
        except ValueError:
            continue
        result = pod_manager.delete_pod(pod_name)
        if result.ok:
            stats["deleted_orphans"] += 1
            live_pods.discard(pod_name)
        else:
            stats["errors"] += 1

    # 3. Create missing pods or repair state for active unresolved items.
    max_pods = int(getattr(pod_manager, "max_active_pods", 50))
    for row in rows:
        if row["resolved"] or row["deleted_at"] is not None:
            continue
        pod_name = row["pod_name"]
        if pod_name in live_pods:
            if row["pod_state"] != "created":
                db.execute(
                    "UPDATE items SET pod_state = 'created', pod_error = ''"
                    " WHERE id = ? AND resolved = 0",
                    (row["id"],),
                )
                stats["repaired_state"] += 1
            continue

        if len(live_pods) >= max_pods:
            db.execute(
                "UPDATE items SET pod_state = 'capped', pod_error = ?"
                " WHERE id = ? AND resolved = 0",
                (f"active pod cap ({max_pods}) reached", row["id"]),
            )
            stats["capped"] += 1
            continue

        result = pod_manager.create_pod(row, check_cap=False)
        db.execute(
            "UPDATE items SET pod_state = ?, pod_error = ?"
            " WHERE id = ? AND resolved = 0",
            (result.state, result.error[:250], row["id"]),
        )
        if result.ok:
            stats["created"] += 1
            live_pods.add(pod_name)
        else:
            stats["errors"] += 1

    db.commit()
    return stats


def main():
    database_url = os.environ.get("DATABASE_URL", "")
    db_path = os.environ.get("DB_PATH", "data/lost_found.db")
    init_schema(database_url=database_url, db_path=db_path)
    pod_manager = build_pod_manager_from_env()
    db = open_connection(database_url=database_url, db_path=db_path)
    try:
        stats = reconcile_once(db, pod_manager)
    finally:
        db.close()
    print(json.dumps(stats, sort_keys=True))
    return 1 if stats.get("list_error") else 0


if __name__ == "__main__":
    sys.exit(main())
