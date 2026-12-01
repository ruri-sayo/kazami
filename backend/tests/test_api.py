from datetime import date

import pytest
from fastapi.testclient import TestClient

from kazami.api.app import create_app
from kazami.collector import collect
from kazami.daily import collect_daily

from .conftest import load_fixture
from .test_daily import point_record

MAP15 = load_fixture("map_20261201150000.json")
MAP19 = load_fixture("map_20261201190000.json")
T19 = "2026-12-01T19:00:00+09:00"


@pytest.fixture
def client(conn, settings, fake_jma, clock, tmp_path):
    jma = fake_jma(T19)
    jma.maps["20261201180000"] = MAP15
    jma.maps["20261201190000"] = MAP19
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as c:
        collect(conn, c, settings, now=clk, sleep=clk.sleep, backfill_hours=2)
        stations = [r[0] for r in conn.execute("SELECT station_id FROM stations")]
        for sid in stations:
            jma.points[f"{sid}/20261201_00"] = {"20261201000000": point_record(gust=10 + int(sid) % 7)}
        collect_daily(conn, c, settings, dates=[date(2026, 11, 30)], now=clk, sleep=clk.sleep)
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>kazami</title>", encoding="utf-8")
    (web / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    with TestClient(create_app(settings, web)) as tc:
        yield tc


def test_meta_and_stations(client):
    meta = client.get("/api/meta").json()
    assert meta["latest_time"] == T19
    assert meta["daily_range"] == ["2026-11-30", "2026-11-30"]
    assert "気象庁" in meta["attribution"]["data"] and "加工" in meta["attribution"]["data"]
    assert {e["key"] for e in meta["elements"]} >= {"temp", "snow_depth", "temp_diff_24h"}
    assert len(client.get("/api/stations").json()["stations"]) == 10


def test_frames_status_distinguishes_unobserved(client):
    f = client.get("/api/frames", params={"element": "temp", "hours": 2}).json()
    assert f["times"] == ["2026-12-01T18:00:00+09:00", T19]
    assert len(f["status"]) == 2 and len(f["status"][1]) == len(f["station_ids"])
    assert set(f["status"][1]) <= set("oqmn-")
    # 値なし（m/n/-）の地点は値が null
    for v, s in zip(f["values"][1], f["status"][1]):
        assert (v is None) == (s not in "oq")
    # 24時間差は比較元が無いので n か -
    d = client.get("/api/frames", params={"element": "temp_diff_24h"}).json()
    assert set(d["status"][0]) <= set("n-")


def test_timeseries_station_and_daily(client):
    ts = client.get("/api/timeseries", params={"stations": "15041", "element": "temp", "hours": 2}).json()
    assert ts["series"][0]["station_id"] == "15041" and len(ts["series"][0]["values"]) == 2
    at = client.get("/api/station/15041/at", params={"time": T19}).json()
    assert at["observation"]["temp_aq"] == 0
    daily = client.get("/api/station/15041/daily", params={"start": "2026-11-30", "end": "2026-12-01"}).json()
    nov30 = daily["days"][0]
    assert nov30["date"] == "2026-11-30" and nov30["gust"] is not None and nov30["gust_time"] == "08:00"
    assert client.get("/api/timeseries", params={"stations": ",".join(str(i) for i in range(21))}).status_code == 400


def test_rankings(client):
    for kind in [r["kind"] for r in client.get("/api/meta").json()["rankings"]]:
        res = client.get("/api/ranking", params={"kind": kind, "limit": 5})
        assert res.status_code == 200, kind
        body = res.json()
        assert body["valid_count"] >= len(body["rows"])
    temp_min = client.get("/api/ranking", params={"kind": "temp_min"}).json()
    values = [r["value"] for r in temp_min["rows"]]
    assert values == sorted(values) and temp_min["time"] == T19
    gust = client.get("/api/ranking", params={"kind": "gust_max"}).json()
    assert gust["date"] == "2026-11-30" and gust["rows"][0]["value"] >= gust["rows"][-1]["value"]
    assert client.get("/api/ranking", params={"kind": "nope"}).status_code == 400


def test_analysis_endpoints(client):
    hm = client.get("/api/analysis/heatmap", params={"mode": "lat", "hours": 2}).json()
    assert hm["counts"] and "面積加重平均ではありません" in hm["method"]
    st = client.get("/api/analysis/heatmap", params={"mode": "station", "stations": "15041,11016", "hours": 2}).json()
    assert st["row_ids"] == ["11016", "15041"] or set(st["row_ids"]) == {"11016", "15041"}
    assert client.get("/api/analysis/scatter", params={"x": "alt", "y": "temp"}).json()["n"] > 0
    assert client.get("/api/analysis/histogram", params={"element": "temp"}).json()["n"] > 0
    assert client.get("/api/analysis/boxplot", params={"element": "temp"}).json()["groups"]
    corr = client.get("/api/analysis/correlation", params={"stations": "15041,11016", "hours": 24})
    assert corr.status_code == 200 and len(corr.json()["matrix"]) == 2
    dm = client.get("/api/daily-map", params={"field": "gust"}).json()
    assert dm["date"] == "2026-11-30" and any(v is not None for v in dm["values"])


def test_system_health_and_static(client):
    sys_ = client.get("/api/system").json()
    assert sys_["status"]["schema_version"] >= 3 and sys_["daily_logs"][0]["status"] == "success"
    assert "webhook" not in str(sys_).lower()  # 通知先URLは出さない
    health = client.get("/api/health")
    assert health.status_code in (200, 503) and "latest_time" in health.json()
    assert "kazami" in client.get("/").text
    assert "kazami" in client.get("/station").text  # SPA へフォールバック
    assert client.get("/assets/app.js").status_code == 200
    assert client.get("/api/unknown").status_code == 404
    assert client.get("/../../etc/passwd").status_code in (200, 404)
    assert "root:" not in client.get("/../../etc/passwd").text


def test_db_is_read_only(client, settings):
    # API からは書き込めない（query_only）。書き込み系のエンドポイント自体が無い
    assert client.post("/api/meta").status_code == 405
