"""運用状況の集計（CLI の status と、後続の System 画面で共用する）。"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from .db import VALUE_COLUMNS, schema_version
from .timeutil import floor_hour, now_jst, to_iso


def db_size_bytes(db_path: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db_path) + suffix)
        if path.exists():
            total += path.stat().st_size
    return total


def collect_status(conn: sqlite3.Connection, db_path: Path, *, window_hours: int = 24) -> dict[str, Any]:
    now = now_jst()
    since = to_iso(floor_hour(now) - timedelta(hours=window_hours - 1))
    row = conn.execute("SELECT COUNT(*), SUM(active) FROM stations").fetchone()
    stations_total, stations_active = row[0], row[1] or 0
    obs_count = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    first_obs, last_obs = conn.execute("SELECT MIN(observed_at), MAX(observed_at) FROM observations").fetchone()
    by_source = dict(conn.execute("SELECT source, COUNT(*) FROM observations GROUP BY source").fetchall())
    last_success = conn.execute(
        "SELECT MAX(finished_at) FROM ingestion_logs WHERE kind = 'map' AND status = 'success'"
    ).fetchone()[0]
    ok_hours = conn.execute(
        "SELECT COUNT(DISTINCT target_time) FROM ingestion_logs"
        " WHERE kind = 'map' AND status = 'success' AND target_time >= ?",
        (since,),
    ).fetchone()[0]
    recent_errors = [
        dict(r)
        for r in conn.execute(
            "SELECT finished_at, kind, target_time, status, http_status, message FROM ingestion_logs"
            " WHERE status != 'success' ORDER BY id DESC LIMIT 10"
        )
    ]

    latest_snapshot: dict[str, Any] = {}
    latest_jma = conn.execute(
        "SELECT MAX(observed_at) FROM observations WHERE source = 'jma_map'"
    ).fetchone()[0]
    if latest_jma:
        latest_snapshot["observed_at"] = latest_jma
        reported = conn.execute(
            "SELECT COUNT(*) FROM observations WHERE observed_at = ? AND source = 'jma_map'", (latest_jma,)
        ).fetchone()[0]
        latest_snapshot["stations_reported"] = reported
        elements = {}
        for col in VALUE_COLUMNS:
            observed, missing = conn.execute(
                f"SELECT SUM({col}_aq IS NOT NULL), SUM({col}_aq IS NOT NULL AND {col} IS NULL)"
                " FROM observations WHERE observed_at = ? AND source = 'jma_map'",
                (latest_jma,),
            ).fetchone()
            observed = observed or 0
            elements[col] = {
                "observing_stations": observed,
                "missing": missing or 0,
                "missing_rate": round((missing or 0) / observed, 4) if observed else None,
            }
        latest_snapshot["elements"] = elements

    notifications = [
        dict(r)
        for r in conn.execute(
            "SELECT g.group_id, g.enabled, g.in_config,"
            " (SELECT MAX(target_time) FROM notification_logs l"
            "   WHERE l.group_id = g.group_id AND l.kind = 'hourly' AND l.status = 'sent') AS last_sent,"
            " (SELECT status FROM notification_logs l WHERE l.group_id = g.group_id ORDER BY id DESC LIMIT 1)"
            "   AS last_status,"
            " (SELECT COUNT(*) FROM notification_logs l WHERE l.group_id = g.group_id AND l.status = 'failed'"
            "   AND l.created_at >= ?) AS failed_in_window"
            " FROM notification_groups g ORDER BY g.group_id",
            (since,),
        )
    ]

    return {
        "now": to_iso(now),
        "notifications": notifications,
        "schema_version": schema_version(conn),
        "db_path": str(db_path),
        "db_size_bytes": db_size_bytes(db_path),
        "stations": {"total": stations_total, "active": stations_active},
        "observations": {"count": obs_count, "first": first_obs, "last": last_obs, "by_source": by_source},
        "last_successful_fetch_at": last_success,
        "success_rate_window": {
            "hours": window_hours,
            "since": since,
            "successful_hours": ok_hours,
            "rate": round(ok_hours / window_hours, 4),
        },
        "latest_snapshot": latest_snapshot,
        "recent_errors": recent_errors,
    }
