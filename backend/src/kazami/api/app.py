"""Web ダッシュボードの API と静的ファイル配信（FastAPI）。

ループバックで待ち受け、Tailscale Serve から tailnet 内にだけ公開する前提。DB は読み取り専用で開く。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import Settings
from ..status import collect_status
from ..timeutil import JST, now_jst, to_iso
from . import queries as q
from .elements import ELEMENTS

ATTRIBUTION = {
    "data": "気象庁「アメダス」（https://www.jma.go.jp/bosai/amedas/）の観測データを毎時取得し加工して作成",
    "processing": "正時の値のみ保存。差分・ランキング・集計値は本システムで算出（気象庁の公式統計値ではありません）。"
                  "未観測と欠測は区別して表示し、補間・推定はしていません。",
    "map": "地図: 国土地理院 地理院タイル（淡色地図）",
}


def create_app(settings: Settings, web_dist: Path | None = None) -> FastAPI:
    app = FastAPI(title="Kazami", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    db_uri = f"file:{settings.db_path}?mode=ro"

    def get_conn() -> Iterator[sqlite3.Connection]:
        if not settings.db_path.exists():
            raise HTTPException(503, "DBがありません")
        conn = sqlite3.connect(db_uri, uri=True, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = 1")
        try:
            yield conn
        finally:
            conn.close()

    @app.exception_handler(q.QueryError)
    async def query_error(_: Request, exc: q.QueryError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(KeyError)
    async def key_error(_: Request, exc: KeyError):
        return JSONResponse({"detail": str(exc.args[0]) if exc.args else "不正な指定"}, status_code=400)

    def default_time(conn) -> datetime:
        latest = q.latest_time(conn)
        if latest is None:
            raise HTTPException(404, "観測データがまだありません")
        return latest

    def parse_date(text: str | None) -> date | None:
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise q.QueryError(f"日付の形式が不正: {text}") from exc

    def ids_param(text: str | None) -> list[str]:
        return [s for s in (text or "").split(",") if s]

    @app.get("/api/meta")
    def meta(conn=Depends(get_conn)):
        latest, earliest = q.latest_time(conn), q.earliest_time(conn)
        legacy = conn.execute("SELECT MIN(observed_at) FROM observations").fetchone()[0]
        daily = conn.execute("SELECT MIN(obs_date), MAX(obs_date) FROM daily_extremes").fetchone()
        return {
            "version": __version__,
            "now": to_iso(now_jst()),
            "latest_time": to_iso(latest) if latest else None,
            "earliest_time": to_iso(earliest) if earliest else None,
            "earliest_any": legacy,
            "daily_range": [daily[0], daily[1]],
            "elements": [e.as_dict() for e in ELEMENTS.values()],
            "rankings": [{"kind": k, "label": v["label"]} for k, v in q.RANKINGS.items()],
            "attribution": ATTRIBUTION,
        }

    @app.get("/api/stations")
    def stations(conn=Depends(get_conn)):
        return {"stations": q.stations(conn)}

    @app.get("/api/frames")
    def frames(
        element: str = "temp", start: str | None = None, end: str | None = None, hours: int = Query(1, ge=1, le=192),
        conn=Depends(get_conn),
    ):
        end_t = q.parse_time(end, default_time(conn))
        start_t = q.parse_time(start, end_t - timedelta(hours=hours - 1))
        return q.frames(conn, element, start_t, end_t)

    @app.get("/api/station/{station_id}/at")
    def station_at(station_id: str, time: str | None = None, conn=Depends(get_conn)):
        at = q.parse_time(time, default_time(conn))
        return {"station_id": station_id, "time": to_iso(at), "observation": q.station_at(conn, station_id, at)}

    @app.get("/api/daily-map")
    def daily_map(field: str = "gust", date_: str | None = Query(None, alias="date"), conn=Depends(get_conn)):
        return q.daily_map(conn, field, parse_date(date_))

    @app.get("/api/timeseries")
    def timeseries(
        stations: str, element: str = "temp", start: str | None = None, end: str | None = None,
        hours: int = Query(72, ge=1, le=24 * 400), conn=Depends(get_conn),
    ):
        end_t = q.parse_time(end, default_time(conn))
        start_t = q.parse_time(start, end_t - timedelta(hours=hours - 1))
        return q.timeseries(conn, ids_param(stations), element, start_t, end_t)

    @app.get("/api/station/{station_id}/daily")
    def station_daily(station_id: str, start: str | None = None, end: str | None = None, conn=Depends(get_conn)):
        end_d = parse_date(end) or (default_time(conn) - timedelta(hours=1)).date()
        start_d = parse_date(start) or end_d - timedelta(days=29)
        return q.daily_summary(conn, station_id, start_d, end_d)

    @app.get("/api/ranking")
    def ranking(kind: str = "temp_min", time: str | None = None, date_: str | None = Query(None, alias="date"),
                limit: int = 20, conn=Depends(get_conn)):
        at = q.parse_time(time, default_time(conn)) if time or not kind.startswith(("gust", "daily")) else None
        return q.ranking(conn, kind, at, parse_date(date_), limit)

    @app.get("/api/analysis/heatmap")
    def heatmap(
        element: str = "temp", mode: str = "lat", stations: str | None = None, start: str | None = None,
        end: str | None = None, hours: int = Query(72, ge=1, le=24 * 31), bin: float = 1.0, agg: str = "mean",
        conn=Depends(get_conn),
    ):
        end_t = q.parse_time(end, default_time(conn))
        start_t = q.parse_time(start, end_t - timedelta(hours=hours - 1))
        return q.heatmap(conn, element, start_t, end_t, mode, ids_param(stations), bin, agg)

    @app.get("/api/analysis/scatter")
    def scatter(x: str = "alt", y: str = "temp", time: str | None = None, conn=Depends(get_conn)):
        return q.scatter(conn, x, y, q.parse_time(time, default_time(conn)))

    @app.get("/api/analysis/histogram")
    def histogram(element: str = "temp", time: str | None = None, bin_width: float = 1.0, conn=Depends(get_conn)):
        return q.histogram(conn, element, q.parse_time(time, default_time(conn)), bin_width)

    @app.get("/api/analysis/boxplot")
    def boxplot(element: str = "temp", time: str | None = None, conn=Depends(get_conn)):
        return q.boxplot(conn, element, q.parse_time(time, default_time(conn)))

    @app.get("/api/analysis/correlation")
    def correlation(stations: str, element: str = "temp", start: str | None = None, end: str | None = None,
                    hours: int = Query(24 * 7, ge=24, le=24 * 366), conn=Depends(get_conn)):
        end_t = q.parse_time(end, default_time(conn))
        start_t = q.parse_time(start, end_t - timedelta(hours=hours - 1))
        return q.correlation(conn, ids_param(stations), element, start_t, end_t)

    @app.get("/api/system")
    def system(conn=Depends(get_conn)):
        status = collect_status(conn, settings.db_path)
        logs = [dict(r) for r in conn.execute(
            "SELECT id, kind, target_time, status, started_at, finished_at, http_status, attempts, station_count,"
            " inserted, updated, unchanged, skipped, message FROM ingestion_logs ORDER BY id DESC LIMIT 60")]
        notifications = [dict(r) for r in conn.execute(
            "SELECT id, group_id, kind, target_time, status, attempts, http_status, created_at, error"
            " FROM notification_logs ORDER BY id DESC LIMIT 40")]
        daily = [dict(r) for r in conn.execute(
            "SELECT target_time, status, finished_at, message FROM ingestion_logs WHERE kind = 'daily'"
            " ORDER BY id DESC LIMIT 10")]
        backups = sorted(settings.backup_dir.glob("kazami-*.sqlite3.gz")) if settings.backup_dir.exists() else []
        status["backups"] = [{"name": b.name, "bytes": b.stat().st_size} for b in backups[-5:]]
        status["backup_count"] = len(backups)
        status["notify_send"] = settings.notify_send
        return {"status": status, "ingestion_logs": logs, "notification_logs": notifications, "daily_logs": daily}

    @app.get("/api/health")
    def health(conn=Depends(get_conn)):
        latest = q.latest_time(conn)
        age = (now_jst() - latest).total_seconds() / 3600 if latest else None
        ok = age is not None and age < 3
        return JSONResponse({"ok": ok, "latest_time": to_iso(latest) if latest else None,
                             "age_hours": round(age, 2) if age is not None else None},
                            status_code=200 if ok else 503)

    if web_dist and (web_dist / "index.html").exists():
        assets = web_dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")
        index = web_dist / "index.html"

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            candidate = (web_dist / path).resolve()
            if path and candidate.is_file() and web_dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def default_web_dist() -> Path:
    import os

    env = os.environ.get("KAZAMI_WEB_DIST")
    if env:
        return Path(env).expanduser()
    return Path.home() / "apps" / "kazami" / "frontend" / "dist"


__all__ = ["create_app", "default_web_dist", "JST"]
