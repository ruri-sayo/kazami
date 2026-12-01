"""DBへの書き込み（観測所・観測値・取得履歴）。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields

from .db import DATA_COLUMNS, transaction
from .jma.parse import ObservationRecord, StationRecord

SOURCE_JMA_MAP = "jma_map"
LEGACY_SOURCES = ("legacy_hokkaido_bot", "legacy_uwano_bot")

_STATION_FIELDS = [f.name for f in fields(StationRecord)]


@dataclass
class UpsertStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0


def upsert_stations(
    conn: sqlite3.Connection, stations: Iterable[StationRecord], *, seen_at: str
) -> tuple[UpsertStats, int]:
    """観測所一覧を反映する。一覧から消えた地点は削除せず active=0 にする。

    戻り値: (統計, 非アクティブ化した地点数)
    """
    stats = UpsertStats()
    stations = list(stations)
    seen_ids = {s.station_id for s in stations}
    with transaction(conn):
        existing = {
            row["station_id"]: row
            for row in conn.execute(f"SELECT station_id, active, {', '.join(_STATION_FIELDS[1:])} FROM stations")
        }
        for station in stations:
            data = asdict(station)
            row = existing.get(station.station_id)
            if row is None:
                cols = _STATION_FIELDS + ["active", "first_seen_at", "last_seen_at", "updated_at"]
                conn.execute(
                    f"INSERT INTO stations ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    [data[c] for c in _STATION_FIELDS] + [1, seen_at, seen_at, seen_at],
                )
                stats.inserted += 1
                continue
            changed = row["active"] != 1 or any(row[c] != data[c] for c in _STATION_FIELDS[1:])
            if changed:
                assignments = ", ".join(f"{c} = ?" for c in _STATION_FIELDS[1:])
                conn.execute(
                    f"UPDATE stations SET {assignments}, active = 1, last_seen_at = ?, updated_at = ? WHERE station_id = ?",
                    [data[c] for c in _STATION_FIELDS[1:]] + [seen_at, seen_at, station.station_id],
                )
                stats.updated += 1
            else:
                conn.execute("UPDATE stations SET last_seen_at = ? WHERE station_id = ?", (seen_at, station.station_id))
                stats.unchanged += 1
        gone = [sid for sid, row in existing.items() if sid not in seen_ids and row["active"] == 1]
        for sid in gone:
            conn.execute("UPDATE stations SET active = 0, updated_at = ? WHERE station_id = ?", (seen_at, sid))
    return stats, len(gone)


def known_station_ids(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT station_id FROM stations")}


def upsert_observations(
    conn: sqlite3.Connection,
    observed_at: str,
    records: Iterable[ObservationRecord],
    *,
    source: str,
    fetched_at: str,
) -> UpsertStats:
    """同一時刻の全国データを反映する。

    - 新規は挿入。
    - 既存と値・品質フラグが同じなら何もしない（取得時刻も変えない）。
    - 異なれば旧行を observation_revisions に退避してから更新する（訂正値・旧Bot由来の置き換え）。
    - stations に無い観測所は保存せず skipped に数える。
    """
    stats = UpsertStats()
    known = known_station_ids(conn)
    with transaction(conn):
        existing = {
            row["station_id"]: row
            for row in conn.execute("SELECT * FROM observations WHERE observed_at = ?", (observed_at,))
        }
        insert_cols = ["station_id", "observed_at", *DATA_COLUMNS, "source", "fetched_at", "updated_at"]
        insert_sql = (
            f"INSERT INTO observations ({', '.join(insert_cols)}) VALUES ({', '.join('?' * len(insert_cols))})"
        )
        update_sql = (
            f"UPDATE observations SET {', '.join(f'{c} = ?' for c in DATA_COLUMNS)}, "
            "source = ?, fetched_at = ?, updated_at = ? WHERE station_id = ? AND observed_at = ?"
        )
        for record in records:
            if record.station_id not in known:
                stats.skipped += 1
                continue
            cols = record.as_columns()
            new_values = [cols[c] for c in DATA_COLUMNS]
            row = existing.get(record.station_id)
            if row is None:
                conn.execute(insert_sql, [record.station_id, observed_at, *new_values, source, fetched_at, fetched_at])
                stats.inserted += 1
                continue
            old_values = [row[c] for c in DATA_COLUMNS]
            if old_values == new_values and row["source"] == source:
                stats.unchanged += 1
                continue
            conn.execute(
                "INSERT INTO observation_revisions (station_id, observed_at, previous_json, previous_source,"
                " previous_fetched_at, replaced_by_source, replaced_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.station_id,
                    observed_at,
                    json.dumps(dict(zip(DATA_COLUMNS, old_values)), ensure_ascii=False),
                    row["source"],
                    row["fetched_at"],
                    source,
                    fetched_at,
                ),
            )
            conn.execute(update_sql, [*new_values, source, fetched_at, fetched_at, record.station_id, observed_at])
            stats.updated += 1
    return stats


def record_ingestion(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    kind: str,
    status: str,
    started_at: str,
    finished_at: str,
    target_time: str | None = None,
    http_status: int | None = None,
    attempts: int = 0,
    latest_time: str | None = None,
    station_count: int | None = None,
    stats: UpsertStats | None = None,
    message: str | None = None,
) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO ingestion_logs (run_id, kind, target_time, status, started_at, finished_at, http_status,"
            " attempts, latest_time, station_count, inserted, updated, unchanged, skipped, message)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                kind,
                target_time,
                status,
                started_at,
                finished_at,
                http_status,
                attempts,
                latest_time,
                station_count,
                stats.inserted if stats else None,
                stats.updated if stats else None,
                stats.unchanged if stats else None,
                stats.skipped if stats else None,
                message[:2000] if message else None,
            ),
        )


def successful_map_hours(conn: sqlite3.Connection, since: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT target_time FROM ingestion_logs WHERE kind = 'map' AND status = 'success' AND target_time >= ?",
        (since,),
    )
    return {row[0] for row in rows}


def not_available_counts(conn: sqlite3.Connection, since: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT target_time, COUNT(*) FROM ingestion_logs"
        " WHERE kind = 'map' AND status = 'not_available' AND target_time >= ? GROUP BY target_time",
        (since,),
    )
    return {row[0]: row[1] for row in rows}


def last_station_refresh(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT MAX(finished_at) FROM ingestion_logs WHERE kind = 'stations' AND status = 'success'"
    ).fetchone()
    return row[0]
