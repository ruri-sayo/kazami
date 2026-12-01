"""通知文面の生成（DBを読むだけ。送信はしない）。

表示の原則:
- 観測時刻を必ず書く。今回の正時の値が無い地点は「未取得」と書き、古い値を今の値として出さない。
- 差分は「その時刻より前で、正常な値がある最も新しい時刻」と比べ、比較した時刻を必ず書く
  （通常は1時間前。欠測があれば2時間前などになり、それが文面に出る）。24時間より前とは比べない。
- 比較の基準にするのは品質フラグ0の値（旧スクリプト由来の値はフラグが無いので含める）。
- 日報の最高・最低・平均は毎正時の値から算出したもので、気象庁の公式の日最高・最低とは区別して書く。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ..store import SOURCE_JMA_MAP
from ..timeutil import JST, from_iso, to_iso
from .config import GroupConfig

BASELINE_LOOKBACK = timedelta(hours=24)


@dataclass(frozen=True)
class Element:
    column: str
    label: str
    unit: str
    decimals: int


TEMP = Element("temp", "気温", "℃", 1)
SNOW = Element("snow_depth", "積雪", "cm", 0)


def _fmt_number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def _fmt_diff(diff: float, decimals: int) -> str:
    rounded = round(diff, decimals)
    if rounded == 0:
        return "±" + _fmt_number(0, decimals)
    return f"{rounded:+.{decimals}f}"


def fmt_time(dt: datetime, reference: datetime) -> str:
    """基準時刻と同じ日なら HH:MM、違う日なら MM/DD HH:MM。"""
    dt = dt.astimezone(JST)
    if dt.date() == reference.astimezone(JST).date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m/%d %H:%M")


def _is_reliable(value, aq, source) -> bool:
    if value is None:
        return False
    if aq == 0:
        return True
    return aq is None and source != SOURCE_JMA_MAP  # 旧スクリプト由来（フラグ未記録）


def station_names(conn: sqlite3.Connection, group: GroupConfig) -> list[tuple[str, str]]:
    names = {row[0]: row[1] for row in conn.execute("SELECT station_id, name_ja FROM stations")}
    return [(s.station_id, s.display_name or names.get(s.station_id, s.station_id)) for s in group.stations]


def _baseline(conn: sqlite3.Connection, station_id: str, element: Element, target: datetime):
    col = element.column
    row = conn.execute(
        f"SELECT observed_at, {col} FROM observations WHERE station_id = ? AND observed_at < ? AND observed_at >= ?"
        f" AND {col} IS NOT NULL AND ({col}_aq = 0 OR ({col}_aq IS NULL AND source != ?))"
        " ORDER BY observed_at DESC LIMIT 1",
        (station_id, to_iso(target), to_iso(target - BASELINE_LOOKBACK), SOURCE_JMA_MAP),
    ).fetchone()
    return (from_iso(row[0]), row[1]) if row else None


def _element_text(conn, station_id: str, row: sqlite3.Row, element: Element, target: datetime) -> str:
    value, aq, source = row[element.column], row[f"{element.column}_aq"], row["source"]
    if value is None:
        if aq is None and source == SOURCE_JMA_MAP:
            return f"{element.label} 観測なし"
        return f"{element.label} 欠測"
    text = f"{element.label} {_fmt_number(value, element.decimals)}{element.unit}"
    if not _is_reliable(value, aq, source):
        return text + "（参考値）"
    base = _baseline(conn, station_id, element, target)
    if base:
        base_time, base_value = base
        diff = _fmt_diff(value - base_value, element.decimals)
        text += f"（{fmt_time(base_time, target)}比 {diff}{element.unit}）"
    return text


def compose_hourly(conn: sqlite3.Connection, group: GroupConfig, target: datetime) -> str:
    target_iso = to_iso(target)
    lines = []
    header = f"【{group.title}】{target:%m/%d %H:%M} の気温・積雪深"
    lines.append(f"{group.mention} {header}" if group.mention else header)
    for station_id, name in station_names(conn, group):
        row = conn.execute(
            "SELECT * FROM observations WHERE station_id = ? AND observed_at = ?", (station_id, target_iso)
        ).fetchone()
        if row is None:
            lines.append(f"{name}：{target:%H:%M} のデータ未取得")
            continue
        parts = [_element_text(conn, station_id, row, e, target) for e in (TEMP, SNOW)]
        lines.append(f"{name}：{'／'.join(parts)}")
    return "\n".join(lines)


@dataclass
class DailyPoint:
    observed_at: datetime
    temp: float | None
    snow: float | None


def day_window(day: date) -> tuple[datetime, datetime]:
    """気象庁の日界（1時〜24時）に合わせた範囲。両端を含む (day 01:00, day+1 00:00)。"""
    start = datetime.combine(day, time(1, 0), tzinfo=JST)
    return start, start + timedelta(hours=23)


def daily_points(conn: sqlite3.Connection, station_id: str, day: date) -> list[DailyPoint]:
    start, end = day_window(day)
    rows = conn.execute(
        "SELECT observed_at, temp, temp_aq, snow_depth, snow_depth_aq, source FROM observations"
        " WHERE station_id = ? AND observed_at BETWEEN ? AND ? ORDER BY observed_at",
        (station_id, to_iso(start), to_iso(end)),
    ).fetchall()
    points = []
    for r in rows:
        temp = r["temp"] if _is_reliable(r["temp"], r["temp_aq"], r["source"]) else None
        snow = r["snow_depth"] if _is_reliable(r["snow_depth"], r["snow_depth_aq"], r["source"]) else None
        points.append(DailyPoint(from_iso(r["observed_at"]), temp, snow))
    return points


def _snow_at(conn: sqlite3.Connection, station_id: str, at: datetime) -> float | None:
    row = conn.execute(
        "SELECT snow_depth, snow_depth_aq, source FROM observations WHERE station_id = ? AND observed_at = ?",
        (station_id, to_iso(at)),
    ).fetchone()
    if row and _is_reliable(row[0], row[1], row[2]):
        return row[0]
    return None


def compose_daily(conn: sqlite3.Connection, group: GroupConfig, day: date) -> str:
    start, end = day_window(day)
    lines = [f"【{group.title}】{day:%m/%d} の観測まとめ"]
    for station_id, name in station_names(conn, group):
        points = daily_points(conn, station_id, day)
        temps = [p.temp for p in points if p.temp is not None]
        snows = [p.snow for p in points if p.snow is not None]
        if not temps and not snows:
            lines.append(f"{name}：データなし")
            continue
        parts = []
        if temps:
            mean = sum(temps) / len(temps)
            parts.append(f"最高 {max(temps):.1f}℃／最低 {min(temps):.1f}℃／平均 {mean:.1f}℃（{len(temps)}/24）")
        else:
            parts.append("気温 データなし")
        if snows:
            text = f"積雪 最大 {max(snows):.0f}cm"
            before, after = _snow_at(conn, station_id, start - timedelta(hours=1)), _snow_at(conn, station_id, end)
            if before is not None and after is not None:
                text += f"・増減 {_fmt_diff(after - before, 0)}cm"
            parts.append(text)
        lines.append(f"{name}：{'、'.join(parts)}")
    lines.append(
        "※1時〜24時の毎正時の観測値から算出（括弧内は有効な時刻数）。"
        "気象庁の公式の日最高・最低気温とは異なります。積雪の増減は前日24時と当日24時の積雪深の差で、降雪量ではありません。"
    )
    return "\n".join(lines)
