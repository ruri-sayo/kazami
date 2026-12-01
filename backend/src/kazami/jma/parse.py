"""気象庁アメダスJSONの解釈と正規化。

値は [観測値, 品質フラグ] の2要素配列で届く。保存時は次の3状態を区別する。

- 項目そのものが無い、または品質フラグが null → 値 NULL・フラグ NULL（未観測・対象外）
  例: 積雪深を観測しない地点の降雪量は [0, null] で届くが、0cm ではなく未観測として扱う。
- 品質フラグがあり値が null → 値 NULL・フラグそのまま（欠測など。2026-12時点で 5, 6 を確認）
- 値とフラグがある → そのまま保存（0 は正常な 0）

品質フラグの意味は気象庁から公式に文書化されていないため、数値をそのまま保持する。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .regions import region_for


class JmaFormatError(ValueError):
    """気象庁データの形式が想定と異なる。"""


# 気象庁JSONのキー → observations の列名
MAP_FIELDS: dict[str, str] = {
    "temp": "temp",
    "humidity": "humidity",
    "precipitation1h": "precip_1h",
    "precipitation3h": "precip_3h",
    "precipitation24h": "precip_24h",
    "wind": "wind_speed",
    "windDirection": "wind_dir",
    "sun1h": "sun_1h",
    "snow": "snow_depth",
    "snow1h": "snowfall_1h",
    "snow6h": "snowfall_6h",
    "snow12h": "snowfall_12h",
    "snow24h": "snowfall_24h",
    "pressure": "pressure",
    "normalPressure": "sea_level_pressure",
}

STATION_ID_RE = re.compile(r"^\d{5}$")

# amedastable.json の elems（8桁）の各桁が表す観測項目。
# 2026-12-01 の正時データと全地点で照合し、各桁と項目の有無が一致することを確認した。
ELEM_INDEX = {
    "temp": 0,
    "precip": 1,
    "wind_dir": 2,
    "wind_speed": 3,
    "sun": 4,  # 2 は推計日照（気象衛星）と考えられる
    "snow": 5,
    "humidity": 6,
    "pressure": 7,
}


@dataclass(frozen=True)
class ObservationRecord:
    station_id: str
    values: dict[str, tuple[float | int | None, int | None]] = field(default_factory=dict)

    def as_columns(self) -> dict[str, Any]:
        cols: dict[str, Any] = {}
        for column in MAP_FIELDS.values():
            value, aq = self.values.get(column, (None, None))
            cols[column] = value
            cols[f"{column}_aq"] = aq
        return cols


@dataclass(frozen=True)
class StationRecord:
    station_id: str
    name_ja: str
    name_kana: str | None
    name_en: str | None
    station_type: str | None
    pref_number: str
    pref_name: str | None
    area_name: str | None
    region_name: str | None
    lat: float
    lon: float
    alt_m: float | None
    elems: str
    has_temp: int
    has_precip: int
    has_wind: int
    has_sun: int
    has_snow: int
    has_humidity: int
    has_pressure: int


def parse_pair(raw: Any, *, integer: bool = False) -> tuple[float | int | None, int | None]:
    if not isinstance(raw, list) or len(raw) < 2:
        return (None, None)
    value, aq = raw[0], raw[1]
    if aq is None or isinstance(aq, bool) or not isinstance(aq, int):
        return (None, None)
    if value is None:
        return (None, aq)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise JmaFormatError(f"数値でない観測値: {raw!r}")
    if integer:
        if float(value) != int(value):
            raise JmaFormatError(f"整数でない値: {raw!r}")
        return (int(value), aq)
    return (float(value), aq)


@dataclass(frozen=True)
class MapParseResult:
    records: list[ObservationRecord]
    warnings: list[str]


def parse_map(payload: Any) -> MapParseResult:
    """map/YYYYMMDDHHMMSS.json（全国の同時刻データ）を正規化する。

    全体の構造が想定と違えば JmaFormatError。個々の値だけが不正な場合は、
    その値を未観測扱い（NULL/NULL）にして warnings に記録し、他の値は保存する。
    """
    if not isinstance(payload, dict) or not payload:
        raise JmaFormatError("map データが空、またはオブジェクトではありません")
    records: list[ObservationRecord] = []
    warnings: list[str] = []
    for station_id, raw in payload.items():
        if not isinstance(station_id, str) or not STATION_ID_RE.match(station_id):
            raise JmaFormatError(f"想定外の観測所ID: {station_id!r}")
        if not isinstance(raw, dict):
            raise JmaFormatError(f"観測所 {station_id} のデータがオブジェクトではありません")
        values = {}
        for key, column in MAP_FIELDS.items():
            if key not in raw:
                continue
            try:
                values[column] = parse_pair(raw[key], integer=(column == "wind_dir"))
            except JmaFormatError as exc:
                values[column] = (None, None)
                warnings.append(f"{station_id}.{key}: {exc}")
        records.append(ObservationRecord(station_id=station_id, values=values))
    return MapParseResult(records=records, warnings=warnings)


def dm_to_degrees(pair: Any) -> float:
    if not isinstance(pair, list) or len(pair) != 2:
        raise JmaFormatError(f"緯度経度の形式が不正: {pair!r}")
    degrees, minutes = pair
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (degrees, minutes)):
        raise JmaFormatError(f"緯度経度の形式が不正: {pair!r}")
    return round(degrees + minutes / 60.0, 6)


def parse_station_table(payload: Any) -> list[StationRecord]:
    """const/amedastable.json（観測所一覧）を正規化する。"""
    if not isinstance(payload, dict) or not payload:
        raise JmaFormatError("amedastable が空、またはオブジェクトではありません")
    stations: list[StationRecord] = []
    for station_id, raw in payload.items():
        if not isinstance(station_id, str) or not STATION_ID_RE.match(station_id):
            raise JmaFormatError(f"想定外の観測所ID: {station_id!r}")
        if not isinstance(raw, dict) or "kjName" not in raw:
            raise JmaFormatError(f"観測所 {station_id} の形式が不正")
        elems = str(raw.get("elems", ""))
        if len(elems) != 8:
            raise JmaFormatError(f"観測所 {station_id} の elems が8桁ではありません: {elems!r}")

        def has(name: str) -> int:
            return int(elems[ELEM_INDEX[name]] != "0")

        pref_number = station_id[:2]
        region = region_for(pref_number)
        alt = raw.get("alt")
        stations.append(
            StationRecord(
                station_id=station_id,
                name_ja=str(raw["kjName"]),
                name_kana=raw.get("knName"),
                name_en=raw.get("enName"),
                station_type=raw.get("type"),
                pref_number=pref_number,
                pref_name=region.pref_name if region else None,
                area_name=region.area_name if region else None,
                region_name=region.region_name if region else None,
                lat=dm_to_degrees(raw.get("lat")),
                lon=dm_to_degrees(raw.get("lon")),
                alt_m=float(alt) if isinstance(alt, (int, float)) else None,
                elems=elems,
                has_temp=has("temp"),
                has_precip=has("precip"),
                has_wind=int(has("wind_dir") or has("wind_speed")),
                has_sun=has("sun"),
                has_snow=has("snow"),
                has_humidity=has("humidity"),
                has_pressure=has("pressure"),
            )
        )
    return stations


@dataclass(frozen=True)
class DailyExtremes:
    """地点別 point ファイルの「翌日0時」の値＝その日（1時〜24時）の確定した日別値。"""

    station_id: str
    obs_date: str  # YYYY-MM-DD（JST）
    max_temp: tuple[float | None, int | None]
    max_temp_time: str | None
    min_temp: tuple[float | None, int | None]
    min_temp_time: str | None
    gust: tuple[float | None, int | None]
    gust_dir: int | None
    gust_time: str | None


def _utc_clock_to_jst(raw: Any) -> str | None:
    """point ファイルの *Time は UTC の時・分（2026-12 に実データで確認）。JSTの HH:MM にする。"""
    if not isinstance(raw, dict):
        return None
    hour, minute = raw.get("hour"), raw.get("minute")
    if not isinstance(hour, int) or not isinstance(minute, int) or not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    jst = (hour + 9) % 24
    if jst == 0 and minute == 0:
        return "24:00"  # 日界は1時〜24時。日の終わりちょうどは気象庁の表記に合わせて 24:00
    return f"{jst:02d}:{minute:02d}"


def parse_point_daily(payload: Any, station_id: str, obs_date: str, key: str) -> DailyExtremes | None:
    """point/{id}/{翌日}_00.json の key（翌日 000000）の値を読む。キーが無ければ None。"""
    if not isinstance(payload, dict):
        raise JmaFormatError("point データがオブジェクトではありません")
    raw = payload.get(key)
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise JmaFormatError(f"point {station_id} {key} の形式が不正")

    def pair(name: str, integer: bool = False):
        try:
            return parse_pair(raw.get(name), integer=integer)
        except JmaFormatError:
            return (None, None)

    max_temp, min_temp, gust = pair("maxTemp"), pair("minTemp"), pair("gust")
    gust_dir = pair("gustDirection", integer=True)[0]
    return DailyExtremes(
        station_id=station_id,
        obs_date=obs_date,
        max_temp=max_temp,
        max_temp_time=_utc_clock_to_jst(raw.get("maxTempTime")) if max_temp[0] is not None else None,
        min_temp=min_temp,
        min_temp_time=_utc_clock_to_jst(raw.get("minTempTime")) if min_temp[0] is not None else None,
        gust=gust,
        gust_dir=gust_dir,
        gust_time=_utc_clock_to_jst(raw.get("gustTime")) if gust[0] is not None else None,
    )
