from datetime import date

from kazami.collector import collect
from kazami.daily import collect_daily
from kazami.jma.parse import parse_point_daily

from .conftest import load_fixture

MAP19 = load_fixture("map_20261201190000.json")


def point_record(max_temp=3.4, gust=12.3, gust_aq=0, gust_dir=15):
    return {
        "temp": [-1.2, 0],
        "maxTemp": [max_temp, 0],
        "maxTempTime": {"hour": 5, "minute": 20},  # UTC → JST 14:20
        "minTemp": [-4.5, 0],
        "minTempTime": {"hour": 20, "minute": 50},  # UTC 20:50 → JST 05:50
        "gust": [gust, gust_aq],
        "gustDirection": [gust_dir, 0],
        "gustTime": {"hour": 23, "minute": 0},  # UTC 23:00 → JST 08:00
    }


def test_parse_point_daily_converts_utc_clock():
    payload = {"20261202000000": point_record()}
    d = parse_point_daily(payload, "15041", "2026-12-01", "20261202000000")
    assert d is not None
    assert d.max_temp == (3.4, 0) and d.max_temp_time == "14:20"
    assert d.min_temp_time == "05:50"
    assert d.gust == (12.3, 0) and d.gust_dir == 15 and d.gust_time == "08:00"
    assert parse_point_daily(payload, "15041", "2026-12-01", "20261203000000") is None


def test_end_of_day_is_written_as_24():
    rec = point_record()
    rec["minTempTime"] = {"hour": 15, "minute": 0}  # UTC 15:00 = JST 24:00
    rec["maxTempTime"] = {"hour": 15, "minute": 10}  # JST 00:10（日の始まり）
    d = parse_point_daily({"k": rec}, "15041", "2026-12-01", "k")
    assert d.min_temp_time == "24:00" and d.max_temp_time == "00:10"


def test_parse_point_daily_keeps_missing_as_none():
    rec = point_record()
    rec["gust"] = [None, 5]
    d = parse_point_daily({"k": rec}, "15041", "2026-12-01", "k")
    assert d.gust == (None, 5) and d.gust_time is None


def seeded(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = MAP19
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    return jma


def test_collect_daily_saves_and_logs(conn, settings, fake_jma, clock):
    jma = seeded(conn, settings, fake_jma, clock)
    stations = [r[0] for r in conn.execute(
        "SELECT station_id FROM stations WHERE active = 1 AND (has_temp = 1 OR has_wind = 1) ORDER BY station_id")]
    assert len(stations) >= 2
    for sid in stations[:-1]:  # 最後の1地点は 404（point ファイルなし）
        jma.points[f"{sid}/20261202_00"] = {"20261202000000": point_record()}
    clk = clock(2026, 12, 2, 0, 40)
    with jma.client() as client:
        results = collect_daily(conn, client, settings, dates=[date(2026, 12, 1)], now=clk, sleep=clk.sleep)
    assert [r.status for r in results] == ["success"]
    assert results[0].saved == len(stations) - 1 and results[0].not_found == 1
    row = conn.execute("SELECT gust, gust_time, max_temp_time, source FROM daily_extremes WHERE station_id = ?",
                       (stations[0],)).fetchone()
    assert tuple(row) == (12.3, "08:00", "14:20", "jma_point")
    log = conn.execute("SELECT status, target_time FROM ingestion_logs WHERE kind = 'daily'").fetchone()
    assert tuple(log) == ("success", "2026-12-01")

    # 再実行しても重複しない。値が変わったら更新される
    jma.points[f"{stations[0]}/20261202_00"] = {"20261202000000": point_record(gust=20.0)}
    with jma.client() as client:
        collect_daily(conn, client, settings, dates=[date(2026, 12, 1)], now=clk, sleep=clk.sleep)
    assert conn.execute("SELECT COUNT(*) FROM daily_extremes").fetchone()[0] == len(stations) - 1
    assert conn.execute("SELECT gust FROM daily_extremes WHERE station_id = ?", (stations[0],)).fetchone()[0] == 20.0


def test_collect_daily_skips_done_dates_and_marks_failures(conn, settings, fake_jma, clock):
    jma = seeded(conn, settings, fake_jma, clock)
    stations = [r[0] for r in conn.execute(
        "SELECT station_id FROM stations WHERE active = 1 AND (has_temp = 1 OR has_wind = 1)")]
    # 12/1 分はすべて 500 → failed（次回やり直し）
    for sid in stations:
        jma.fail_paths[f"/bosai/amedas/data/point/{sid}/20261202_00.json"] = [500, 500, 500]
    clk = clock(2026, 12, 2, 0, 40)
    with jma.client() as client:
        results = collect_daily(conn, client, settings, days_back=1, now=clk, sleep=clk.sleep)
    assert [(r.obs_date, r.status) for r in results] == [("2026-12-01", "failed")]
    # 次の実行では取れる
    for sid in stations:
        jma.points[f"{sid}/20261202_00"] = {"20261202000000": point_record()}
    with jma.client() as client:
        results = collect_daily(conn, client, settings, days_back=1, now=clk, sleep=clk.sleep)
    assert [(r.obs_date, r.status) for r in results] == [("2026-12-01", "success")]
    # 成功済みの日は取りに行かない
    with jma.client() as client:
        assert collect_daily(conn, client, settings, days_back=1, now=clk, sleep=clk.sleep) == []


def test_collect_daily_waits_for_midnight_record(conn, settings, fake_jma, clock):
    jma = seeded(conn, settings, fake_jma, clock)
    clk = clock(2026, 12, 2, 0, 10)  # 0:20 前は前々日までしか対象にしない
    with jma.client() as client:
        results = collect_daily(conn, client, settings, days_back=1, now=clk, sleep=clk.sleep)
    assert [r.obs_date for r in results] == ["2026-11-30"]
    assert results[0].status == "not_available"
