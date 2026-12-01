"""日別値（日最大瞬間風速・日最高/最低気温）の取得。1日1回、前日分を取る。

全国の map には最大瞬間風速が無いため、地点別 point ファイルを使う。
point ファイルの「翌日0時（=当日24時）」のレコードには、その日の確定した
日最大瞬間風速・日最高/最低気温（いずれも10分間隔の観測から気象庁が求めた値）が入っている。
時刻は UTC で届くので JST に直して保存する。

気温・風を観測する約920地点に1日1回ずつアクセスする（間隔 KAZAMI_REQUEST_INTERVAL 秒）。
"""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import Settings
from .db import transaction
from .jma.client import JmaClient, JmaFetchError
from .jma.parse import DailyExtremes, JmaFormatError, parse_point_daily
from .store import record_ingestion
from .timeutil import JST, now_jst, to_iso

log = logging.getLogger(__name__)

SOURCE_JMA_POINT = "jma_point"
# 前日分の 0時レコードが公開されるのを待つ（0:00 のデータは 0:10 過ぎに出る）
EARLIEST_AFTER_MIDNIGHT = timedelta(minutes=20)


@dataclass
class DailyResult:
    obs_date: str
    status: str
    stations: int = 0
    saved: int = 0
    not_found: int = 0
    failed: int = 0


def target_stations(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT station_id FROM stations WHERE active = 1 AND (has_temp = 1 OR has_wind = 1) ORDER BY station_id"
    )
    return [r[0] for r in rows]


def done_dates(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT DISTINCT target_time FROM ingestion_logs WHERE kind = 'daily' AND status = 'success'")
    return {r[0] for r in rows}


def save_daily(conn: sqlite3.Connection, items: list[DailyExtremes], fetched_at: str) -> int:
    with transaction(conn):
        for d in items:
            conn.execute(
                "INSERT INTO daily_extremes (station_id, obs_date, max_temp, max_temp_aq, max_temp_time, min_temp,"
                " min_temp_aq, min_temp_time, gust, gust_aq, gust_dir, gust_time, source, fetched_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(station_id, obs_date) DO UPDATE SET max_temp=excluded.max_temp,"
                " max_temp_aq=excluded.max_temp_aq, max_temp_time=excluded.max_temp_time, min_temp=excluded.min_temp,"
                " min_temp_aq=excluded.min_temp_aq, min_temp_time=excluded.min_temp_time, gust=excluded.gust,"
                " gust_aq=excluded.gust_aq, gust_dir=excluded.gust_dir, gust_time=excluded.gust_time,"
                " source=excluded.source, fetched_at=excluded.fetched_at, updated_at=excluded.updated_at"
                " WHERE (max_temp, max_temp_aq, min_temp, min_temp_aq, gust, gust_aq, gust_dir)"
                " IS NOT (excluded.max_temp, excluded.max_temp_aq, excluded.min_temp, excluded.min_temp_aq,"
                " excluded.gust, excluded.gust_aq, excluded.gust_dir)",
                (
                    d.station_id, d.obs_date, d.max_temp[0], d.max_temp[1], d.max_temp_time, d.min_temp[0],
                    d.min_temp[1], d.min_temp_time, d.gust[0], d.gust[1], d.gust_dir, d.gust_time,
                    SOURCE_JMA_POINT, fetched_at, fetched_at,
                ),
            )
    return len(items)


def collect_day(
    conn: sqlite3.Connection,
    client: JmaClient,
    settings: Settings,
    obs_date: date,
    *,
    run_id: str,
    now: Callable[[], datetime],
    sleep: Callable[[float], None],
    stations: list[str] | None = None,
) -> DailyResult:
    started = to_iso(now())
    next_midnight = datetime.combine(obs_date + timedelta(days=1), datetime.min.time(), tzinfo=JST)
    key = next_midnight.strftime("%Y%m%d%H%M%S")
    stations = target_stations(conn) if stations is None else stations
    result = DailyResult(obs_date.isoformat(), "success", stations=len(stations))
    items: list[DailyExtremes] = []
    errors: list[str] = []
    for index, station_id in enumerate(stations):
        if index:
            sleep(settings.request_interval)
        try:
            fetched = client.point_block(station_id, next_midnight)
            if not fetched.found:
                result.not_found += 1
                continue
            parsed = parse_point_daily(fetched.json(), station_id, obs_date.isoformat(), key)
        except (JmaFetchError, JmaFormatError) as exc:
            result.failed += 1
            if len(errors) < 5:
                errors.append(f"{station_id}: {exc}")
            continue
        if parsed is None:
            result.not_found += 1
            continue
        items.append(parsed)
    result.saved = save_daily(conn, items, to_iso(now()))
    reachable = result.stations - result.not_found
    if result.saved == 0 and result.not_found == result.stations:
        result.status = "not_available"
    elif reachable and result.failed / max(1, reachable) > 0.05:
        result.status = "failed"  # 通信エラーが多い日は次回やり直す（保存済み分は上書きされるだけ）
    record_ingestion(
        conn, run_id=run_id, kind="daily", status=result.status, target_time=obs_date.isoformat(),
        started_at=started, finished_at=to_iso(now()), station_count=result.stations, attempts=result.stations,
        message=f"saved={result.saved} not_found={result.not_found} failed={result.failed}"
        + (" / " + "; ".join(errors) if errors else ""),
    )
    log.info("日別値 %s: 保存 %d / 対象 %d（404 %d・失敗 %d）", obs_date, result.saved, result.stations,
             result.not_found, result.failed)
    return result


def collect_daily(
    conn: sqlite3.Connection,
    client: JmaClient,
    settings: Settings,
    *,
    days_back: int | None = None,
    dates: list[date] | None = None,
    now: Callable[[], datetime] = now_jst,
    sleep: Callable[[float], None] = time.sleep,
) -> list[DailyResult]:
    """未取得の日（既定: 前日から settings.daily_backfill_days 日前まで）を古い順に取る。"""
    run_id = uuid.uuid4().hex[:12]
    current = now()
    latest_complete = (current - EARLIEST_AFTER_MIDNIGHT).date() - timedelta(days=1)
    if dates is None:
        span = settings.daily_backfill_days if days_back is None else days_back
        done = done_dates(conn)
        dates = [
            latest_complete - timedelta(days=k)
            for k in range(span - 1, -1, -1)
            if (latest_complete - timedelta(days=k)).isoformat() not in done
        ]
    stations = target_stations(conn)
    if not stations:
        raise RuntimeError("観測所一覧が空です。先に `kazami refresh-stations` を実行してください")
    return [
        collect_day(conn, client, settings, d, run_id=run_id, now=now, sleep=sleep, stations=stations) for d in dates
    ]
