"""通知設定（notifications.toml）の読み込みとDBへの同期。

設定ファイルが正本。DBの notification_groups / notification_stations は、
実行のたびに設定ファイルの内容へ揃える（Webダッシュボードの System 画面から参照するため）。
Webhook URL は設定ファイルにもDBにも書かず、webhook_env が指す環境変数から読む。
"""

from __future__ import annotations

import re
import sqlite3
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..db import transaction

GROUP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
MENTION_RE = re.compile(r"^<@[!&]?\d{5,25}>$")
STATION_ID_RE = re.compile(r"^\d{5}$")


class NotifyConfigError(ValueError):
    pass


@dataclass(frozen=True)
class StationEntry:
    station_id: str
    display_name: str | None = None


@dataclass(frozen=True)
class GroupConfig:
    group_id: str
    title: str
    webhook_env: str
    stations: tuple[StationEntry, ...]
    enabled: bool = True
    mention: str | None = None
    daily_summary_hour: int | None = None
    daily_graph: bool = False


def parse_config(data: dict) -> list[GroupConfig]:
    raw_groups = data.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        raise NotifyConfigError("[[groups]] が1つもありません")
    groups: list[GroupConfig] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_groups):
        where = f"groups[{index}]"
        if not isinstance(raw, dict):
            raise NotifyConfigError(f"{where} が表ではありません")
        unknown = set(raw) - {
            "id", "title", "webhook_env", "stations", "enabled", "mention", "daily_summary_hour", "daily_graph",
        }
        if unknown:
            raise NotifyConfigError(f"{where}: 未知の項目 {sorted(unknown)}")
        group_id = raw.get("id")
        if not isinstance(group_id, str) or not GROUP_ID_RE.match(group_id):
            raise NotifyConfigError(f"{where}.id は英小文字・数字・_- で指定してください: {group_id!r}")
        if group_id in seen:
            raise NotifyConfigError(f"id が重複しています: {group_id}")
        seen.add(group_id)
        where = f"groups.{group_id}"
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            raise NotifyConfigError(f"{where}.title がありません")
        webhook_env = raw.get("webhook_env")
        if not isinstance(webhook_env, str) or not ENV_NAME_RE.match(webhook_env):
            raise NotifyConfigError(f"{where}.webhook_env は環境変数名（大文字）で指定してください")
        stations = _parse_stations(raw.get("stations"), where)
        mention = raw.get("mention")
        if mention is not None and (not isinstance(mention, str) or not MENTION_RE.match(mention)):
            raise NotifyConfigError(f"{where}.mention は <@ユーザーID> 形式で指定してください")
        hour = raw.get("daily_summary_hour")
        if hour is not None and (isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23):
            raise NotifyConfigError(f"{where}.daily_summary_hour は 0〜23 の整数")
        enabled = raw.get("enabled", True)
        daily_graph = raw.get("daily_graph", False)
        if not isinstance(enabled, bool) or not isinstance(daily_graph, bool):
            raise NotifyConfigError(f"{where}.enabled / daily_graph は true か false")
        if daily_graph and hour is None:
            raise NotifyConfigError(f"{where}.daily_graph には daily_summary_hour の指定が必要です")
        groups.append(
            GroupConfig(
                group_id=group_id,
                title=title.strip(),
                webhook_env=webhook_env,
                stations=stations,
                enabled=enabled,
                mention=mention,
                daily_summary_hour=hour,
                daily_graph=daily_graph,
            )
        )
    return groups


def _parse_stations(raw, where: str) -> tuple[StationEntry, ...]:
    if not isinstance(raw, list) or not raw:
        raise NotifyConfigError(f"{where}.stations が空です")
    entries: list[StationEntry] = []
    for item in raw:
        if isinstance(item, str):
            entry = StationEntry(item)
        elif isinstance(item, dict) and set(item) <= {"id", "name"}:
            name = item.get("name")
            if name is not None and not isinstance(name, str):
                raise NotifyConfigError(f"{where}.stations の name は文字列")
            entry = StationEntry(str(item.get("id", "")), name)
        else:
            raise NotifyConfigError(f"{where}.stations の要素は \"ID\" か {{ id = \"ID\", name = \"表示名\" }}")
        if not STATION_ID_RE.match(entry.station_id):
            raise NotifyConfigError(f"{where}.stations に不正な観測所ID: {entry.station_id!r}")
        if any(e.station_id == entry.station_id for e in entries):
            raise NotifyConfigError(f"{where}.stations に重複: {entry.station_id}")
        entries.append(entry)
    return tuple(entries)


def load_config(path: Path) -> list[GroupConfig]:
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise NotifyConfigError(f"通知設定がありません: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise NotifyConfigError(f"通知設定を読めません: {path}: {exc}") from exc
    return parse_config(data)


def sync_config(conn: sqlite3.Connection, groups: list[GroupConfig], *, now: str) -> None:
    """設定をDBへ反映する。観測所一覧に無い地点があればエラー（設定の誤りを早く知らせる）。"""
    known = {row[0]: row[1] for row in conn.execute("SELECT station_id, active FROM stations")}
    for group in groups:
        missing = [s.station_id for s in group.stations if s.station_id not in known]
        if missing:
            raise NotifyConfigError(f"groups.{group.group_id}: 観測所一覧に無いID {missing}")
    with transaction(conn):
        conn.execute("UPDATE notification_groups SET in_config = 0, enabled = 0, updated_at = ?", (now,))
        for group in groups:
            conn.execute(
                "INSERT INTO notification_groups (group_id, title, webhook_env, mention, enabled, daily_summary_hour,"
                " daily_graph, in_config, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)"
                " ON CONFLICT(group_id) DO UPDATE SET title=excluded.title, webhook_env=excluded.webhook_env,"
                " mention=excluded.mention, enabled=excluded.enabled, daily_summary_hour=excluded.daily_summary_hour,"
                " daily_graph=excluded.daily_graph, in_config=1, updated_at=excluded.updated_at",
                (
                    group.group_id, group.title, group.webhook_env, group.mention, int(group.enabled),
                    group.daily_summary_hour, int(group.daily_graph), now,
                ),
            )
            conn.execute("DELETE FROM notification_stations WHERE group_id = ?", (group.group_id,))
            for order, station in enumerate(group.stations):
                conn.execute(
                    "INSERT INTO notification_stations (group_id, station_id, sort_order, display_name)"
                    " VALUES (?, ?, ?, ?)",
                    (group.group_id, station.station_id, order, station.display_name),
                )
