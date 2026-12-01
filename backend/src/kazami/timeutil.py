"""時刻の扱い。保存・表示ともJST（UTC+9、夏時間なし）に統一する。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9), "JST")


def now_jst() -> datetime:
    return datetime.now(JST)


def floor_hour(dt: datetime) -> datetime:
    return dt.astimezone(JST).replace(minute=0, second=0, microsecond=0)


def to_iso(dt: datetime) -> str:
    """DB保存用の表記。例: 2026-12-01T15:00:00+09:00（固定オフセットなので文字列順＝時刻順）。"""
    return dt.astimezone(JST).isoformat(timespec="seconds")


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(JST)


def to_jma_stamp(dt: datetime) -> str:
    """気象庁のファイル名・キーで使う表記。例: 20261201150000。"""
    return dt.astimezone(JST).strftime("%Y%m%d%H%M%S")


def from_jma_stamp(text: str) -> datetime:
    return datetime.strptime(text, "%Y%m%d%H%M%S").replace(tzinfo=JST)


def parse_latest_time(text: str) -> datetime:
    """latest_time.txt（例: 2026-12-01T19:10:00+09:00）を読む。"""
    dt = datetime.fromisoformat(text.strip())
    if dt.tzinfo is None:
        raise ValueError(f"latest_time にタイムゾーンがありません: {text!r}")
    return dt.astimezone(JST)


def hourly_range(start: datetime, end: datetime) -> Iterator[datetime]:
    """start から end まで（両端含む）の正時を古い順に返す。"""
    current = floor_hour(start)
    if current < start:
        current += timedelta(hours=1)
    while current <= end:
        yield current
        current += timedelta(hours=1)
