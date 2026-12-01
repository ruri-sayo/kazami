"""毎時の全国データ収集。

1回の実行で行うこと:
1. latest_time.txt を見て、今回の正時（対象時刻）のデータが公開されるまで待つ
   （KAZAMI_WAIT_UNTIL_MINUTE 分まで。公開済みの最新正時を上限とする）。
2. 観測所一覧が古ければ（既定24時間）更新する。
3. 補完期間（既定168時間）のうち未取得の正時と、直近 recheck_hours 時間を取得する。
   直近の再取得は、気象庁による値の訂正を拾うため。
4. 取得結果は時刻ごとに ingestion_logs に残す。

戻り値の target_ok が False（対象時刻を取れなかった）のとき、CLIは終了コード1を返す。
"""

from __future__ import annotations

import fcntl
import gzip
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .config import Settings
from .jma.client import JmaClient, JmaFetchError
from .jma.parse import JmaFormatError, parse_map, parse_station_table
from .store import (
    SOURCE_JMA_MAP,
    last_station_refresh,
    not_available_counts,
    record_ingestion,
    successful_map_hours,
    upsert_observations,
    upsert_stations,
)
from .timeutil import floor_hour, from_iso, hourly_range, now_jst, to_iso, to_jma_stamp

log = logging.getLogger(__name__)


@dataclass
class HourResult:
    observed_at: str
    status: str
    message: str = ""


@dataclass
class CollectResult:
    run_id: str
    target_hour: str
    latest_time: str | None
    hours: list[HourResult] = field(default_factory=list)
    stations_refreshed: bool = False

    @property
    def target_ok(self) -> bool:
        return any(h.observed_at == self.target_hour and h.status == "success" for h in self.hours)


class CollectorBusy(RuntimeError):
    pass


@contextmanager
def collector_lock(db_path: Path):
    """同じDBへの収集を同時に1つに制限する（手動実行とタイマーの重複対策）。"""
    lock_path = db_path.with_name(db_path.name + ".collect.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CollectorBusy(f"別の収集処理が実行中です: {lock_path}") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def save_raw(raw_dir: Path | None, relative: str, content: bytes) -> None:
    """取得した原データを gzip で保存する（再処理用）。失敗しても収集は止めない。"""
    if raw_dir is None:
        return
    try:
        path = raw_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with gzip.open(tmp, "wb", compresslevel=6) as fh:
            fh.write(content)
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("原データを保存できませんでした %s: %s", relative, exc)


def refresh_stations(
    conn: sqlite3.Connection, client: JmaClient, settings: Settings, run_id: str, now: Callable[[], datetime]
) -> bool:
    started = to_iso(now())
    try:
        result = client.station_table()
        if not result.found:
            raise JmaFetchError("amedastable.json が見つかりません", status=404, attempts=result.attempts)
        stations = parse_station_table(result.json())
    except (JmaFetchError, JmaFormatError) as exc:
        status = getattr(exc, "status", None)
        record_ingestion(
            conn, run_id=run_id, kind="stations", status="failed", started_at=started,
            finished_at=to_iso(now()), http_status=status, attempts=getattr(exc, "attempts", 0), message=str(exc),
        )
        log.error("観測所一覧の更新に失敗: %s", exc)
        return False
    seen_at = to_iso(now())
    save_raw(settings.raw_dir, f"stations/amedastable_{to_jma_stamp(now())[:8]}.json.gz", result.content)
    stats, deactivated = upsert_stations(conn, stations, seen_at=seen_at)
    record_ingestion(
        conn, run_id=run_id, kind="stations", status="success", started_at=started, finished_at=to_iso(now()),
        http_status=result.status, attempts=result.attempts, station_count=len(stations), stats=stats,
        message=f"deactivated={deactivated}" if deactivated else None,
    )
    log.info("観測所一覧を更新: %d地点（新規%d・変更%d・廃止%d）", len(stations), stats.inserted, stats.updated, deactivated)
    return True


def collect_hour(
    conn: sqlite3.Connection,
    client: JmaClient,
    settings: Settings,
    observed: datetime,
    run_id: str,
    latest_iso: str | None,
    now: Callable[[], datetime],
) -> HourResult:
    observed_at = to_iso(observed)
    started = to_iso(now())

    def done(status: str, *, http_status=None, attempts=0, station_count=None, stats=None, message=None) -> HourResult:
        record_ingestion(
            conn, run_id=run_id, kind="map", status=status, target_time=observed_at, started_at=started,
            finished_at=to_iso(now()), http_status=http_status, attempts=attempts, latest_time=latest_iso,
            station_count=station_count, stats=stats, message=message,
        )
        return HourResult(observed_at, status, message or "")

    try:
        result = client.map_at(observed)
    except JmaFetchError as exc:
        log.error("%s の取得に失敗: %s", observed_at, exc)
        return done("failed", http_status=exc.status, attempts=exc.attempts, message=str(exc))
    if not result.found:
        log.warning("%s のデータは公開されていません（404）", observed_at)
        return done("not_available", http_status=404, attempts=result.attempts, message="404 Not Found")
    try:
        parsed = parse_map(result.json())
    except JmaFormatError as exc:
        log.error("%s のデータ形式が不正: %s", observed_at, exc)
        return done("failed", http_status=result.status, attempts=result.attempts, message=f"形式エラー: {exc}")

    fetched_at = to_iso(now())
    save_raw(settings.raw_dir, f"map/{observed:%Y/%m/%d}/{to_jma_stamp(observed)}.json.gz", result.content)
    stats = upsert_observations(conn, observed_at, parsed.records, source=SOURCE_JMA_MAP, fetched_at=fetched_at)
    message_parts = []
    if stats.skipped:
        message_parts.append(f"観測所一覧に無い地点 {stats.skipped} 件を保存せず")
    if parsed.warnings:
        message_parts.append(f"不正値 {len(parsed.warnings)} 件: " + "; ".join(parsed.warnings[:5]))
    log.info(
        "%s: %d地点（新規%d・更新%d・変化なし%d・除外%d）",
        observed_at, len(parsed.records), stats.inserted, stats.updated, stats.unchanged, stats.skipped,
    )
    return done(
        "success", http_status=result.status, attempts=result.attempts, station_count=len(parsed.records),
        stats=stats, message=" / ".join(message_parts) or None,
    )


def plan_hours(
    conn: sqlite3.Connection, settings: Settings, available_until: datetime, backfill_hours: int
) -> list[datetime]:
    """取得すべき正時を新しい順に返す。"""
    start = available_until - timedelta(hours=backfill_hours)
    since = to_iso(start)
    done = successful_map_hours(conn, since)
    misses = not_available_counts(conn, since)
    recheck = {available_until - timedelta(hours=k) for k in range(max(0, settings.recheck_hours))}
    plan = []
    for hour in hourly_range(start, available_until):
        key = to_iso(hour)
        if hour in recheck:
            plan.append(hour)
        elif key in done:
            continue
        elif misses.get(key, 0) >= settings.max_not_available:
            continue  # 何度も404なら公開範囲外とみなして諦める
        else:
            plan.append(hour)
    return sorted(plan, reverse=True)


def collect(
    conn: sqlite3.Connection,
    client: JmaClient,
    settings: Settings,
    *,
    wait: bool = True,
    backfill_hours: int | None = None,
    max_hours: int | None = None,
    now: Callable[[], datetime] = now_jst,
    sleep: Callable[[float], None] = time.sleep,
) -> CollectResult:
    run_id = uuid.uuid4().hex[:12]
    started = now()
    target = floor_hour(started)
    result = CollectResult(run_id=run_id, target_hour=to_iso(target), latest_time=None)

    try:
        latest = client.latest_time()
        while wait and latest < target:
            current = now()
            if floor_hour(current) != target or current.minute >= settings.wait_until_minute:
                break
            log.info("最新観測時刻 %s。%s の公開を待機中", to_iso(latest), to_iso(target))
            sleep(max(1.0, settings.poll_interval))
            latest = client.latest_time()
    except (JmaFetchError, JmaFormatError) as exc:
        log.error("latest_time.txt を取得できません: %s", exc)
        record_ingestion(
            conn, run_id=run_id, kind="map", status="failed", target_time=to_iso(target),
            started_at=to_iso(started), finished_at=to_iso(now()), http_status=getattr(exc, "status", None),
            attempts=getattr(exc, "attempts", 0), message=f"latest_time.txt: {exc}",
        )
        result.hours.append(HourResult(to_iso(target), "failed", str(exc)))
        return result

    result.latest_time = to_iso(latest)
    available_until = min(floor_hour(latest), target)

    refreshed_at = last_station_refresh(conn)
    if refreshed_at is None or now() - from_iso(refreshed_at) >= timedelta(hours=settings.station_refresh_hours):
        result.stations_refreshed = refresh_stations(conn, client, settings, run_id, now)

    hours = plan_hours(conn, settings, available_until, settings.backfill_hours if backfill_hours is None else backfill_hours)
    if max_hours is not None:
        hours = hours[:max_hours]
    log.info("取得対象 %d 時刻（最新 %s）", len(hours), to_iso(available_until))
    for index, hour in enumerate(hours):
        if index:
            sleep(settings.request_interval)
        result.hours.append(collect_hour(conn, client, settings, hour, run_id, result.latest_time, now))

    if latest < target:
        message = f"公開待ちを打ち切り（最新観測時刻 {to_iso(latest)}）"
        log.error("%s のデータが公開されませんでした: %s", to_iso(target), message)
        # not_available（404）とは区別して failed で記録する。404の回数で諦める判定に混ぜないため。
        record_ingestion(
            conn, run_id=run_id, kind="map", status="failed", target_time=to_iso(target),
            started_at=to_iso(started), finished_at=to_iso(now()), latest_time=result.latest_time, message=message,
        )
        result.hours.append(HourResult(to_iso(target), "failed", message))
    return result
