"""旧Discord通知スクリプトのSQLiteを observations に取り込む。

旧DBは気温・積雪深だけを持ち、品質フラグは保存していない。取り込み時の扱い:

- 正時（MM=00, SS=00）の行だけを取り込む。
- 品質フラグ列は NULL（不明）。source 列で旧Bot由来であることを区別する。
- 同じ地点・時刻の行が既にあれば取り込まない（気象庁から取得した値を優先）。
- 後から気象庁のデータを取得した場合は、気象庁の値で置き換え、旧行は訂正履歴に残る。
- 観測所一覧に無い地点は取り込まない（先に観測所一覧を取得しておくこと）。
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

from .db import transaction
from .store import record_ingestion
from .timeutil import from_jma_stamp, now_jst, to_iso

HOURLY_STAMP = re.compile(r"^\d{10}0000$")
UWANO_STATION_ID = "63071"  # 兎和野高原


@dataclass
class LegacyImportStats:
    source: str
    read: int = 0
    inserted: int = 0
    existing: int = 0
    non_hourly: int = 0
    unknown_station: int = 0
    invalid: int = 0


def _rows(path: Path, kind: str):
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if kind == "hokkaido":
            yield from src.execute("SELECT station_id, timestamp, temp, snow FROM observations ORDER BY timestamp")
        elif kind == "uwano":
            yield from src.execute(
                "SELECT ?, timestamp, temp, snow FROM observations ORDER BY timestamp", (UWANO_STATION_ID,)
            )
        else:
            raise ValueError(f"未知の種類: {kind}")
    finally:
        src.close()


def _number(value):
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    raise ValueError(f"数値ではありません: {value!r}")


def import_legacy_db(conn: sqlite3.Connection, path: Path, kind: str) -> LegacyImportStats:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    source = f"legacy_{kind}_bot"
    stats = LegacyImportStats(source=source)
    run_id = uuid.uuid4().hex[:12]
    started = to_iso(now_jst())
    known = {row[0] for row in conn.execute("SELECT station_id FROM stations")}
    if not known:
        raise RuntimeError("観測所一覧が空です。先に `kazami refresh-stations` を実行してください")
    imported_at = to_iso(now_jst())
    with transaction(conn):
        for station_id, stamp, temp, snow in _rows(path, kind):
            stats.read += 1
            station_id = str(station_id)
            stamp = str(stamp)
            if not HOURLY_STAMP.match(stamp):
                stats.non_hourly += 1
                continue
            if station_id not in known:
                stats.unknown_station += 1
                continue
            try:
                observed_at = to_iso(from_jma_stamp(stamp))
                temp_value, snow_value = _number(temp), _number(snow)
            except ValueError:
                stats.invalid += 1
                continue
            cursor = conn.execute(
                "INSERT OR IGNORE INTO observations (station_id, observed_at, temp, snow_depth, source, fetched_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (station_id, observed_at, temp_value, snow_value, source, imported_at, imported_at),
            )
            if cursor.rowcount:
                stats.inserted += 1
            else:
                stats.existing += 1
    record_ingestion(
        conn, run_id=run_id, kind="legacy", status="success", started_at=started, finished_at=to_iso(now_jst()),
        message=(
            f"{path.name}: read={stats.read} inserted={stats.inserted} existing={stats.existing}"
            f" non_hourly={stats.non_hourly} unknown_station={stats.unknown_station} invalid={stats.invalid}"
        ),
    )
    return stats
