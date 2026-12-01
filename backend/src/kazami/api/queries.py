"""画面用の集計。DBを読むだけ。

各セルの状態コード（地図・グラフで正常値と区別して描くため）:
  o 正常（品質フラグ0、または旧スクリプト由来）
  q 値はあるが品質フラグが0以外（参考値。ランキング・統計からは除外）
  m 値なし（欠測など。品質フラグあり）
  n 差分指標で、比較する時刻の値が無い
  - 未観測（その地点が観測しない項目、または行が無い）
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

from ..store import SOURCE_JMA_MAP
from ..timeutil import JST, from_iso, hourly_range, to_iso
from .elements import ElementDef, get_element


class QueryError(ValueError):
    pass


@dataclass
class Matrix:
    times: list[datetime]
    station_ids: list[str]
    values: np.ndarray  # (T, N) float, NaN = 値なし
    status: np.ndarray  # (T, N) '<U1'


def station_order(conn: sqlite3.Connection, station_ids: list[str] | None = None) -> list[str]:
    if station_ids:
        known = {r[0] for r in conn.execute("SELECT station_id FROM stations")}
        unknown = [s for s in station_ids if s not in known]
        if unknown:
            raise QueryError(f"未知の観測所: {unknown}")
        return list(dict.fromkeys(station_ids))
    return [r[0] for r in conn.execute("SELECT station_id FROM stations WHERE active = 1 ORDER BY station_id")]


def _raw_matrix(conn, column: str, start: datetime, end: datetime, station_ids: list[str]) -> Matrix:
    times = list(hourly_range(start, end))
    t_index = {to_iso(t): i for i, t in enumerate(times)}
    s_index = {s: j for j, s in enumerate(station_ids)}
    values = np.full((len(times), len(station_ids)), np.nan)
    status = np.full((len(times), len(station_ids)), "-", dtype="<U1")
    sql = (
        f"SELECT station_id, observed_at, {column}, {column}_aq, source FROM observations"
        " WHERE observed_at BETWEEN ? AND ?"
    )
    params: list = [to_iso(times[0]), to_iso(times[-1])] if times else ["", ""]
    if len(station_ids) <= 200:
        sql += f" AND station_id IN ({','.join('?' * len(station_ids))})"
        params += station_ids
    for sid, obs, value, aq, source in conn.execute(sql, params):
        i, j = t_index.get(obs), s_index.get(sid)
        if i is None or j is None:
            continue
        if value is None:
            status[i, j] = "-" if (aq is None and source == SOURCE_JMA_MAP) else "m"
            continue
        values[i, j] = value
        status[i, j] = "o" if (aq == 0 or (aq is None and source != SOURCE_JMA_MAP)) else "q"
    return Matrix(times, station_ids, values, status)


def load_matrix(
    conn: sqlite3.Connection, element: ElementDef, start: datetime, end: datetime, station_ids: list[str]
) -> Matrix:
    if element.diff_hours is None:
        m = _raw_matrix(conn, element.column, start, end, station_ids)
        m.values = m.values * element.scale
        return m
    lag = element.diff_hours
    base = _raw_matrix(conn, element.column, start - timedelta(hours=lag), end, station_ids)
    cur_v, cur_s = base.values[lag:], base.status[lag:]
    prev_v, prev_s = base.values[:-lag], base.status[:-lag]
    values = np.where((cur_s == "o") & (prev_s == "o"), cur_v - prev_v, np.nan)
    status = np.where(
        (cur_s == "o") & (prev_s == "o"), "o", np.where(cur_s == "o", "n", np.where(cur_s == "q", "q", cur_s))
    )
    return Matrix(base.times[lag:], station_ids, values * element.scale, status.astype("<U1"))


def _round(values: np.ndarray, decimals: int) -> list:
    return [None if math.isnan(v) else round(float(v), decimals) for v in values]


def parse_time(text: str | None, default: datetime) -> datetime:
    if not text:
        return default
    try:
        dt = from_iso(text)
    except ValueError as exc:
        raise QueryError(f"時刻の形式が不正: {text}") from exc
    return dt.replace(minute=0, second=0, microsecond=0)


def latest_time(conn: sqlite3.Connection) -> datetime | None:
    row = conn.execute("SELECT MAX(observed_at) FROM observations WHERE source = ?", (SOURCE_JMA_MAP,)).fetchone()
    return from_iso(row[0]) if row and row[0] else None


def earliest_time(conn: sqlite3.Connection) -> datetime | None:
    row = conn.execute("SELECT MIN(observed_at) FROM observations WHERE source = ?", (SOURCE_JMA_MAP,)).fetchone()
    return from_iso(row[0]) if row and row[0] else None


# ---------------------------------------------------------------- 観測所・メタ情報


def stations(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT station_id, name_ja, name_kana, name_en, station_type, pref_name, area_name, region_name, lat, lon,"
        " alt_m, has_temp, has_precip, has_wind, has_sun, has_snow, has_humidity, has_pressure, active"
        " FROM stations ORDER BY station_id"
    )
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 地図（フレーム）


def frames(conn: sqlite3.Connection, element_key: str, start: datetime, end: datetime, max_hours: int = 24 * 8) -> dict:
    element = get_element(element_key)
    if end < start:
        raise QueryError("終了が開始より前です")
    if (end - start) > timedelta(hours=max_hours):
        raise QueryError(f"期間は最大 {max_hours} 時間です")
    ids = station_order(conn)
    m = load_matrix(conn, element, start, end, ids)
    return {
        "element": element.key,
        "station_ids": ids,
        "times": [to_iso(t) for t in m.times],
        "values": [_round(m.values[i], element.decimals) for i in range(len(m.times))],
        "status": ["".join(m.status[i]) for i in range(len(m.times))],
    }


def station_at(conn: sqlite3.Connection, station_id: str, at: datetime) -> dict:
    row = conn.execute(
        "SELECT * FROM observations WHERE station_id = ? AND observed_at = ?", (station_id, to_iso(at))
    ).fetchone()
    return dict(row) if row else {}


# ---------------------------------------------------------------- 時系列


def timeseries(
    conn: sqlite3.Connection, station_ids: list[str], element_key: str, start: datetime, end: datetime,
    max_days: int = 400, max_stations: int = 20,
) -> dict:
    element = get_element(element_key)
    if not station_ids:
        raise QueryError("観測所を指定してください")
    if len(station_ids) > max_stations:
        raise QueryError(f"観測所は最大 {max_stations} 地点です")
    if end < start or (end - start) > timedelta(days=max_days):
        raise QueryError(f"期間は最大 {max_days} 日です")
    ids = station_order(conn, station_ids)
    m = load_matrix(conn, element, start, end, ids)
    return {
        "element": element.key,
        "times": [to_iso(t) for t in m.times],
        "series": [
            {
                "station_id": sid,
                "values": _round(np.where(m.status[:, j] == "o", m.values[:, j], np.nan), element.decimals),
                "status": "".join(m.status[:, j]),
            }
            for j, sid in enumerate(ids)
        ],
    }


def daily_summary(conn: sqlite3.Connection, station_id: str, start_day: date, end_day: date) -> dict:
    """日別の値。気象庁の日界（1時〜24時）で、毎正時の値から算出したものと気象庁の日別値を並べる。"""
    if end_day < start_day or (end_day - start_day).days > 400:
        raise QueryError("期間が不正です（最大400日）")
    station_order(conn, [station_id])
    start = datetime.combine(start_day, datetime.min.time(), tzinfo=JST) + timedelta(hours=1)
    end = datetime.combine(end_day + timedelta(days=1), datetime.min.time(), tzinfo=JST)
    temp = _raw_matrix(conn, "temp", start, end, [station_id])
    precip = _raw_matrix(conn, "precip_1h", start, end, [station_id])
    official = {
        r["obs_date"]: dict(r)
        for r in conn.execute(
            "SELECT obs_date, max_temp, max_temp_aq, max_temp_time, min_temp, min_temp_aq, min_temp_time, gust,"
            " gust_aq, gust_dir, gust_time FROM daily_extremes WHERE station_id = ? AND obs_date BETWEEN ? AND ?",
            (station_id, start_day.isoformat(), end_day.isoformat()),
        )
    }
    days = []
    n_days = (end_day - start_day).days + 1
    for k in range(n_days):
        day = start_day + timedelta(days=k)
        sl = slice(k * 24, k * 24 + 24)
        t_ok = temp.status[sl, 0] == "o"
        p_ok = precip.status[sl, 0] == "o"
        tv = temp.values[sl, 0][t_ok]
        pv = precip.values[sl, 0][p_ok]
        off = official.get(day.isoformat(), {})
        days.append(
            {
                "date": day.isoformat(),
                "hourly_max": round(float(tv.max()), 1) if tv.size else None,
                "hourly_min": round(float(tv.min()), 1) if tv.size else None,
                "hourly_mean": round(float(tv.mean()), 1) if tv.size else None,
                "hourly_range": round(float(tv.max() - tv.min()), 1) if tv.size else None,
                "temp_hours": int(t_ok.sum()),
                "precip_sum": round(float(pv.sum()), 1) if pv.size else None,
                "precip_hours": int(p_ok.sum()),
                "official_max": off.get("max_temp") if off.get("max_temp_aq") == 0 else None,
                "official_max_time": off.get("max_temp_time"),
                "official_min": off.get("min_temp") if off.get("min_temp_aq") == 0 else None,
                "official_min_time": off.get("min_temp_time"),
                "gust": off.get("gust") if off.get("gust_aq") == 0 else None,
                "gust_dir": off.get("gust_dir"),
                "gust_time": off.get("gust_time"),
            }
        )
    return {"station_id": station_id, "days": days}


# ---------------------------------------------------------------- ランキング

RANKINGS: dict[str, dict] = {
    "temp_min": {"label": "最低気温", "element": "temp", "order": "asc"},
    "temp_max": {"label": "最高気温", "element": "temp", "order": "desc"},
    "snow_depth_max": {"label": "積雪深", "element": "snow_depth", "order": "desc", "positive": True},
    "snow_increase_24h": {"label": "24時間積雪深増加量", "element": "snow_diff_24h", "order": "desc", "positive": True,
                          "note": "積雪深の24時間差。降雪量ではありません"},
    "snow_decrease_24h": {"label": "24時間積雪深減少量", "element": "snow_diff_24h", "order": "asc", "negative": True},
    "temp_drop_24h": {"label": "24時間気温低下量", "element": "temp_diff_24h", "order": "asc", "negative": True},
    "temp_rise_24h": {"label": "24時間気温上昇量", "element": "temp_diff_24h", "order": "desc", "positive": True},
    "precip_24h": {"label": "24時間降水量", "element": "precip_24h", "order": "desc", "positive": True},
    "gust_max": {"label": "日最大瞬間風速", "daily": "gust", "order": "desc", "unit": "m/s"},
    "daily_range": {"label": "日較差（日最高−日最低）", "daily": "range", "order": "desc", "unit": "℃"},
}


def _names(conn) -> dict[str, dict]:
    return {
        r["station_id"]: dict(r)
        for r in conn.execute("SELECT station_id, name_ja, pref_name, area_name FROM stations")
    }


def _ranked(items: list[tuple[str, float]], order: str, limit: int, decimals: int) -> list[dict]:
    items = sorted(items, key=lambda x: x[1], reverse=(order == "desc"))
    rows, rank, prev = [], 0, None
    for index, (sid, value) in enumerate(items[:limit]):
        value = round(value, decimals)
        if value != prev:
            rank, prev = index + 1, value
        rows.append({"rank": rank, "station_id": sid, "value": value})
    return rows


def ranking(conn: sqlite3.Connection, kind: str, at: datetime | None, obs_date: date | None, limit: int = 20) -> dict:
    spec = RANKINGS.get(kind)
    if spec is None:
        raise QueryError(f"未知のランキング: {kind}")
    names = _names(conn)
    limit = max(1, min(limit, 100))
    if "daily" in spec:
        if obs_date is None:
            row = conn.execute("SELECT MAX(obs_date) FROM daily_extremes").fetchone()
            obs_date = date.fromisoformat(row[0]) if row and row[0] else None
        if obs_date is None:
            return {"kind": kind, **spec, "date": None, "valid_count": 0, "rows": []}
        if spec["daily"] == "gust":
            sql = "SELECT station_id, gust FROM daily_extremes WHERE obs_date = ? AND gust IS NOT NULL AND gust_aq = 0"
        else:
            sql = (
                "SELECT station_id, max_temp - min_temp FROM daily_extremes WHERE obs_date = ?"
                " AND max_temp IS NOT NULL AND min_temp IS NOT NULL AND max_temp_aq = 0 AND min_temp_aq = 0"
            )
        items = [(r[0], float(r[1])) for r in conn.execute(sql, (obs_date.isoformat(),))]
        rows = _ranked(items, spec["order"], limit, 1)
        result = {"kind": kind, **spec, "date": obs_date.isoformat(), "time": None, "valid_count": len(items)}
    else:
        element = get_element(spec["element"])
        at = at or latest_time(conn)
        if at is None:
            return {"kind": kind, **spec, "time": None, "valid_count": 0, "rows": []}
        ids = station_order(conn)
        m = load_matrix(conn, element, at, at, ids)
        ok = m.status[0] == "o"
        items = [(ids[j], float(m.values[0, j])) for j in np.nonzero(ok)[0]]
        valid = len(items)
        if spec.get("positive"):
            items = [x for x in items if x[1] > 0]
        if spec.get("negative"):
            items = [x for x in items if x[1] < 0]
        rows = _ranked(items, spec["order"], limit, element.decimals)
        result = {
            "kind": kind, **spec, "unit": element.unit, "time": to_iso(at), "date": None, "valid_count": valid,
            "compare_time": to_iso(at - timedelta(hours=element.diff_hours)) if element.diff_hours else None,
        }
    for row in rows:
        info = names.get(row["station_id"], {})
        row.update(name=info.get("name_ja"), pref=info.get("pref_name"), area=info.get("area_name"))
    result["rows"] = rows
    return result


# ---------------------------------------------------------------- 解析


def heatmap(
    conn: sqlite3.Connection, element_key: str, start: datetime, end: datetime, mode: str,
    station_ids: list[str] | None = None, bin_deg: float = 1.0, agg: str = "mean",
) -> dict:
    element = get_element(element_key)
    if end < start or (end - start) > timedelta(days=31):
        raise QueryError("期間は最大31日です")
    if mode == "station":
        if not station_ids:
            raise QueryError("観測所を指定してください")
        if len(station_ids) > 60:
            raise QueryError("観測所は最大60地点です")
        ids = station_order(conn, station_ids)
        m = load_matrix(conn, element, start, end, ids)
        names = _names(conn)
        return {
            "mode": mode, "element": element.key, "times": [to_iso(t) for t in m.times],
            "rows": [names[s]["name_ja"] for s in ids], "row_ids": ids,
            "values": [_round(np.where(m.status[:, j] == "o", m.values[:, j], np.nan), element.decimals)
                       for j in range(len(ids))],
            "counts": None,
            "method": "各地点の毎正時の観測値（品質フラグ0のみ）",
        }
    if mode not in ("lat", "lon"):
        raise QueryError("mode は station / lat / lon")
    if not (0.1 <= bin_deg <= 5):
        raise QueryError("bin_deg は 0.1〜5")
    if agg not in ("mean", "median"):
        raise QueryError("agg は mean / median")
    ids = station_order(conn)
    coord = {r[0]: r[1] for r in conn.execute(f"SELECT station_id, {'lat' if mode == 'lat' else 'lon'} FROM stations")}
    m = load_matrix(conn, element, start, end, ids)
    c = np.array([coord[s] for s in ids])
    bins = np.floor(c / bin_deg) * bin_deg
    edges = sorted(set(np.round(bins, 6)))
    if mode == "lat":
        edges = edges[::-1]  # 北を上に
    values, counts = [], []
    for edge in edges:
        cols = np.isclose(bins, edge)
        sub_v = np.where(m.status[:, cols] == "o", m.values[:, cols], np.nan)
        n = np.sum(~np.isnan(sub_v), axis=1)
        with np.errstate(all="ignore"):
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                agg_v = np.nanmean(sub_v, axis=1) if agg == "mean" else np.nanmedian(sub_v, axis=1)
        values.append(_round(agg_v, element.decimals))
        counts.append([int(x) for x in n])
    unit = "°N" if mode == "lat" else "°E"
    return {
        "mode": mode, "element": element.key, "times": [to_iso(t) for t in m.times],
        "rows": [f"{e:.1f}–{e + bin_deg:.1f}{unit}" for e in edges], "row_ids": None,
        "values": values, "counts": counts,
        "method": f"{'緯度' if mode == 'lat' else '経度'} {bin_deg}° ごとに、範囲内の観測点の値を"
                  f"{'単純平均' if agg == 'mean' else '中央値'}（観測点の単純集計で、面積加重平均ではありません。"
                  "観測点の分布は地域で偏ります。各セルの観測点数を併記）",
    }


def snapshot_values(conn: sqlite3.Connection, element_key: str, at: datetime) -> tuple[list[str], np.ndarray]:
    element = get_element(element_key)
    ids = station_order(conn)
    m = load_matrix(conn, element, at, at, ids)
    ok = m.status[0] == "o"
    return [ids[j] for j in np.nonzero(ok)[0]], m.values[0, ok]


def scatter(conn: sqlite3.Connection, x: str, y: str, at: datetime) -> dict:
    meta = {r[0]: r for r in conn.execute("SELECT station_id, alt_m, name_ja, region_name FROM stations")}
    if y not in ("temp", "snow_depth"):
        raise QueryError("y は temp / snow_depth")
    y_ids, y_vals = snapshot_values(conn, y, at)
    y_map = dict(zip(y_ids, y_vals.tolist()))
    if x == "alt":
        pairs = [(s, meta[s][1], v) for s, v in y_map.items() if meta[s][1] is not None]
    elif x == "temp":
        x_ids, x_vals = snapshot_values(conn, "temp", at)
        x_map = dict(zip(x_ids, x_vals.tolist()))
        pairs = [(s, x_map[s], v) for s, v in y_map.items() if s in x_map]
    else:
        raise QueryError("x は alt / temp")
    points = [
        {"station_id": s, "name": meta[s][2], "region": meta[s][3], "x": round(float(a), 1), "y": round(float(b), 1)}
        for s, a, b in pairs
    ]
    result = {"x": x, "y": y, "time": to_iso(at), "points": points, "n": len(points)}
    if len(points) >= 3:
        xs = np.array([p["x"] for p in points])
        ys = np.array([p["y"] for p in points])
        if np.ptp(xs) > 0:
            slope, intercept = np.polyfit(xs, ys, 1)
            r = float(np.corrcoef(xs, ys)[0, 1])
            result["fit"] = {"slope": float(slope), "intercept": float(intercept), "r": r}
    return result


def histogram(conn: sqlite3.Connection, element_key: str, at: datetime, bin_width: float) -> dict:
    element = get_element(element_key)
    if bin_width <= 0:
        raise QueryError("bin_width は正の数")
    _, values = snapshot_values(conn, element_key, at)
    if values.size == 0:
        return {"element": element.key, "time": to_iso(at), "bins": [], "n": 0}
    lo = math.floor(values.min() / bin_width) * bin_width
    hi = math.ceil((values.max() + 1e-9) / bin_width) * bin_width
    edges = np.arange(lo, hi + bin_width / 2, bin_width)
    if len(edges) < 2:
        edges = np.array([lo, lo + bin_width])
    counts, edges = np.histogram(values, bins=edges)
    return {
        "element": element.key, "time": to_iso(at), "n": int(values.size),
        "mean": round(float(values.mean()), 2), "median": round(float(np.median(values)), 2),
        "bins": [{"from": round(float(edges[i]), 3), "to": round(float(edges[i + 1]), 3), "count": int(c)}
                 for i, c in enumerate(counts)],
    }


REGION_ORDER = ["北海道", "東北", "関東甲信", "北陸", "東海", "近畿", "中国", "四国", "九州北部", "九州南部・奄美", "沖縄"]


def boxplot(conn: sqlite3.Connection, element_key: str, at: datetime) -> dict:
    element = get_element(element_key)
    region = {r[0]: r[1] for r in conn.execute("SELECT station_id, region_name FROM stations")}
    ids, values = snapshot_values(conn, element_key, at)
    groups: dict[str, list[float]] = {}
    for s, v in zip(ids, values.tolist()):
        groups.setdefault(region.get(s) or "不明", []).append(v)
    out = []
    for name in REGION_ORDER + sorted(set(groups) - set(REGION_ORDER)):
        vals = np.array(groups.get(name, []))
        if vals.size == 0:
            continue
        q1, med, q3 = np.percentile(vals, [25, 50, 75])
        out.append({
            "region": name, "n": int(vals.size), "min": float(vals.min()), "q1": float(q1), "median": float(med),
            "q3": float(q3), "max": float(vals.max()),
        })
    return {"element": element.key, "time": to_iso(at), "groups": out}


def correlation(conn: sqlite3.Connection, station_ids: list[str], element_key: str, start: datetime, end: datetime) -> dict:
    element = get_element(element_key)
    if not 2 <= len(station_ids) <= 20:
        raise QueryError("観測所は2〜20地点")
    if end < start or (end - start) > timedelta(days=366):
        raise QueryError("期間は最大366日です")
    ids = station_order(conn, station_ids)
    m = load_matrix(conn, element, start, end, ids)
    v = np.where(m.status == "o", m.values, np.nan)
    n = len(ids)
    corr = [[None] * n for _ in range(n)]
    pairs = [[0] * n for _ in range(n)]
    for a in range(n):
        for b in range(n):
            mask = ~np.isnan(v[:, a]) & ~np.isnan(v[:, b])
            pairs[a][b] = int(mask.sum())
            if mask.sum() >= 3 and np.std(v[mask, a]) > 0 and np.std(v[mask, b]) > 0:
                corr[a][b] = round(float(np.corrcoef(v[mask, a], v[mask, b])[0, 1]), 3)
    names = _names(conn)
    return {"element": element.key, "station_ids": ids, "names": [names[s]["name_ja"] for s in ids],
            "matrix": corr, "pairs": pairs, "method": "毎正時の値（品質フラグ0）で、両地点に値がある時刻のみを用いたピアソン相関"}


DAILY_FIELDS = {
    "gust": ("gust", "日最大瞬間風速", "m/s", (0, 30)),
    "max_temp": ("max_temp", "日最高気温（気象庁）", "℃", (-15, 35)),
    "min_temp": ("min_temp", "日最低気温（気象庁）", "℃", (-25, 30)),
}


def daily_map(conn: sqlite3.Connection, field: str, obs_date: date | None) -> dict:
    """気象庁の日別値（point ファイル由来）の全国分布。"""
    if field not in DAILY_FIELDS:
        raise QueryError(f"未知の日別値: {field}")
    column, label, unit, domain = DAILY_FIELDS[field]
    if obs_date is None:
        row = conn.execute("SELECT MAX(obs_date) FROM daily_extremes").fetchone()
        obs_date = date.fromisoformat(row[0]) if row and row[0] else None
    ids = station_order(conn)
    values: list = [None] * len(ids)
    status = ["-"] * len(ids)
    extra: list = [None] * len(ids)
    if obs_date is not None:
        index = {s: j for j, s in enumerate(ids)}
        time_col = {"gust": "gust_time", "max_temp": "max_temp_time", "min_temp": "min_temp_time"}[field]
        for sid, v, aq, t, d in conn.execute(
            f"SELECT station_id, {column}, {column}_aq, {time_col}, gust_dir FROM daily_extremes WHERE obs_date = ?",
            (obs_date.isoformat(),),
        ):
            j = index.get(sid)
            if j is None or aq is None:
                continue
            if v is None:
                status[j] = "m"
                continue
            values[j] = v
            status[j] = "o" if aq == 0 else "q"
            extra[j] = {"time": t, "dir": d if field == "gust" else None}
    return {
        "field": field, "label": label, "unit": unit, "domain": list(domain),
        "date": obs_date.isoformat() if obs_date else None,
        "station_ids": ids, "values": values, "status": "".join(status), "extra": extra,
    }
