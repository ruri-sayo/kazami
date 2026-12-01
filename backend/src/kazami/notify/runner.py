"""通知の実行制御: 設定の同期、送るべき通知の判定、送信（または試行）、履歴の記録。

- 毎時通知: 今回の正時（floor(now)）について、グループごとに1回だけ送る。
- 日報: daily_summary_hour の回に、前日分を1回だけ送る。
- 送信済みの判定は notification_logs の status='sent'。失敗や試行（dry_run）は再実行で送り直せる。
- 過去の時刻を後から送ることはしない（遅れた通知で古い値を今の値と誤解させないため）。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..db import transaction
from ..timeutil import floor_hour, now_jst, to_iso
from .compose import compose_daily, compose_hourly, daily_points
from .config import GroupConfig, sync_config
from .discord import Attachment, DiscordError, DiscordWebhook, is_valid_webhook_url

log = logging.getLogger(__name__)


@dataclass
class Outcome:
    group_id: str
    kind: str
    target_time: str
    status: str  # sent / failed / dry_run / skipped
    content: str = ""
    error: str = ""


def already_sent(conn: sqlite3.Connection, group_id: str, kind: str, target_time: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM notification_logs WHERE group_id = ? AND kind = ? AND target_time = ? AND status = 'sent'",
        (group_id, kind, target_time),
    ).fetchone()
    return row is not None


def _record(conn, outcome: Outcome, *, attempts: int, http_status: int | None, now: str) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO notification_logs (group_id, kind, target_time, status, attempts, http_status, created_at,"
            " content, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                outcome.group_id, outcome.kind, outcome.target_time, outcome.status, attempts, http_status, now,
                outcome.content, outcome.error[:2000] if outcome.error else None,
            ),
        )


def run_notifications(
    conn: sqlite3.Connection,
    groups: list[GroupConfig],
    *,
    send: bool,
    webhook: DiscordWebhook | None = None,
    env: Mapping[str, str] | None = None,
    now: Callable[[], datetime] = now_jst,
    at: datetime | None = None,
    only_group: str | None = None,
    force: bool = False,
    render_graph: Callable[..., bytes] | None = None,
) -> list[Outcome]:
    env = os.environ if env is None else env
    sync_config(conn, groups, now=to_iso(now()))
    target = floor_hour(at or now())
    outcomes: list[Outcome] = []

    for group in groups:
        if only_group and group.group_id != only_group:
            continue
        if not group.enabled:
            continue
        url = env.get(group.webhook_env)
        jobs: list[tuple[str, str, Callable[[], tuple[str, Attachment | None]]]] = []
        jobs.append(("hourly", to_iso(target), lambda g=group: (compose_hourly(conn, g, target), None)))
        if group.daily_summary_hour is not None and target.hour == group.daily_summary_hour:
            day = (target - timedelta(days=1)).date()
            jobs.append(("daily", day.isoformat(), lambda g=group, d=day: _daily_job(conn, g, d, render_graph)))

        for kind, target_time, build in jobs:
            if not force and already_sent(conn, group.group_id, kind, target_time):
                outcomes.append(Outcome(group.group_id, kind, target_time, "skipped"))
                continue
            content, attachment = build()
            outcome = Outcome(group.group_id, kind, target_time, "dry_run", content)
            attempts, http_status = 0, None
            if send:
                if webhook is None:
                    raise ValueError("send=True には webhook が必要です")
                if not is_valid_webhook_url(url):
                    outcome.status = "failed"
                    outcome.error = f"環境変数 {group.webhook_env} に Discord の Webhook URL が設定されていません"
                else:
                    try:
                        result = webhook.post(url, content, attachment)
                        outcome.status = "sent"
                        attempts, http_status = result.attempts, result.status
                    except DiscordError as exc:
                        outcome.status = "failed"
                        outcome.error = str(exc)
                        attempts, http_status = exc.attempts, exc.status
            if outcome.status == "failed":
                log.error("%s/%s %s の通知に失敗: %s", group.group_id, kind, target_time, outcome.error)
            else:
                log.info("%s/%s %s: %s", group.group_id, kind, target_time, outcome.status)
            _record(conn, outcome, attempts=attempts, http_status=http_status, now=to_iso(now()))
            outcomes.append(outcome)
    return outcomes


def _daily_job(conn, group: GroupConfig, day, render_graph) -> tuple[str, Attachment | None]:
    content = compose_daily(conn, group, day)
    if not group.daily_graph:
        return content, None
    station_id = group.stations[0].station_id
    points = daily_points(conn, station_id, day)
    if not points:
        return content, None
    label_row = conn.execute("SELECT name_en FROM stations WHERE station_id = ?", (station_id,)).fetchone()
    label = (label_row[0] if label_row and label_row[0] else station_id)
    if render_graph is None:
        from .graph import render_daily_graph as render_graph
    try:
        png = render_graph(points, station_label=label, day=day)
    except Exception as exc:  # グラフが作れなくても文面は送る
        log.error("グラフを作成できませんでした: %s", exc)
        return content + "\n（グラフを作成できませんでした）", None
    return content, Attachment(f"kazami_{station_id}_{day:%Y%m%d}.png", png)
