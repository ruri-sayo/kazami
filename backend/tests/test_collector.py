import copy
import gzip

from kazami.collector import collect, plan_hours
from kazami.timeutil import JST, to_iso

from .conftest import load_fixture

MAP15 = load_fixture("map_20261201150000.json")
MAP19 = load_fixture("map_20261201190000.json")


def count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def test_collect_waits_for_publication_then_stores(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T18:50:00+09:00")
    jma.latest = ["2026-12-01T18:50:00+09:00", "2026-12-01T18:50:00+09:00", "2026-12-01T19:00:00+09:00"]
    jma.maps["20261201190000"] = MAP19
    clk = clock(2026, 12, 1, 19, 10)
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert result.target_ok
    assert result.target_hour == "2026-12-01T19:00:00+09:00"
    assert result.stations_refreshed
    assert count(conn, "SELECT COUNT(*) FROM stations") == 10
    assert count(conn, "SELECT COUNT(*) FROM observations WHERE observed_at = ?", "2026-12-01T19:00:00+09:00") == 10
    # 原データが保存される
    raw = settings.raw_dir / "map/2026/12/01/20261201190000.json.gz"
    assert gzip.decompress(raw.read_bytes())
    row = conn.execute(
        "SELECT temp, temp_aq, snow_depth, snow_depth_aq, fetched_at FROM observations"
        " WHERE station_id = '15041' AND observed_at = '2026-12-01T19:00:00+09:00'"
    ).fetchone()
    assert row["temp_aq"] == 0 and row["snow_depth"] is not None
    assert row["fetched_at"] != "2026-12-01T19:00:00+09:00"  # 観測時刻と取得時刻は別


def test_collect_gives_up_waiting_and_fails(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T18:50:00+09:00")
    jma.maps["20261201180000"] = MAP15
    clk = clock(2026, 12, 1, 19, 45)
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert not result.target_ok
    # 公開済みの18時は取れている
    assert count(conn, "SELECT COUNT(*) FROM observations WHERE observed_at = '2026-12-01T18:00:00+09:00'") == 10
    statuses = dict(
        conn.execute("SELECT target_time, status FROM ingestion_logs WHERE kind='map' ORDER BY id").fetchall()
    )
    assert statuses["2026-12-01T19:00:00+09:00"] == "failed"


def test_collect_is_idempotent_and_backfills_missing_hours(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    for h in range(13, 20):
        jma.maps[f"20261201{h:02d}0000"] = MAP15
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep)
    assert count(conn, "SELECT COUNT(DISTINCT observed_at) FROM observations") == 7  # 13〜19時
    total = count(conn, "SELECT COUNT(*) FROM observations")
    assert total == 70

    jma.requests.clear()
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep)
    assert count(conn, "SELECT COUNT(*) FROM observations") == total  # 重複なし
    map_requests = [p for p in jma.requests if "/data/map/" in p]
    assert len(map_requests) == settings.recheck_hours  # 取得済みは直近の再確認だけ
    unchanged = conn.execute(
        "SELECT unchanged FROM ingestion_logs WHERE kind='map' ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]
    assert unchanged == 10


def test_correction_is_applied_and_previous_value_kept(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = MAP19
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    corrected = copy.deepcopy(MAP19)
    corrected["14296"]["temp"] = [-1.5, 0]
    jma.maps["20261201190000"] = corrected
    clk.current = clk.current.replace(minute=40)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    temp = conn.execute(
        "SELECT temp FROM observations WHERE station_id='14296' AND observed_at='2026-12-01T19:00:00+09:00'"
    ).fetchone()[0]
    assert temp == -1.5
    rev = conn.execute("SELECT previous_json, previous_source FROM observation_revisions").fetchall()
    assert len(rev) == 1 and '"temp": ' + str(MAP19["14296"]["temp"][0]) in rev[0]["previous_json"]


def test_404_hours_are_retried_then_given_up(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = MAP19  # 13〜18時は404
    clk = clock(2026, 12, 1, 19, 12)
    for _ in range(settings.max_not_available):
        with jma.client() as client:
            collect(conn, client, settings, now=clk, sleep=clk.sleep)
    from datetime import datetime

    plan = plan_hours(conn, settings, datetime(2026, 12, 1, 19, tzinfo=JST), settings.backfill_hours)
    assert [to_iso(h) for h in plan] == ["2026-12-01T19:00:00+09:00", "2026-12-01T18:00:00+09:00"]  # 再確認分のみ


def test_server_errors_are_retried(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = MAP19
    jma.fail_paths["/bosai/amedas/data/map/20261201190000.json"] = [503, 502]
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert result.target_ok
    attempts = conn.execute(
        "SELECT attempts FROM ingestion_logs WHERE kind='map' AND target_time='2026-12-01T19:00:00+09:00'"
    ).fetchone()[0]
    assert attempts == 3


def test_persistent_failure_is_logged(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = MAP19
    jma.fail_paths["/bosai/amedas/data/map/20261201190000.json"] = [500, 500, 500]
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert not result.target_ok
    row = conn.execute("SELECT status, http_status, message FROM ingestion_logs WHERE kind='map'").fetchone()
    assert row["status"] == "failed" and row["http_status"] == 500 and "HTTP 500" in row["message"]
    assert count(conn, "SELECT COUNT(*) FROM observations") == 0


def test_broken_json_is_failure(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = b"<html>maintenance</html>"
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert not result.target_ok
    assert "形式エラー" in conn.execute("SELECT message FROM ingestion_logs WHERE kind='map'").fetchone()[0]


def test_unknown_station_is_skipped(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    payload = copy.deepcopy(MAP19)
    payload["99999"] = {"temp": [1.0, 0]}
    jma.maps["20261201190000"] = payload
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert result.target_ok
    assert conn.execute("SELECT skipped FROM ingestion_logs WHERE kind='map'").fetchone()[0] == 1


def test_station_disappearing_is_deactivated_not_deleted(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = MAP19
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    del jma.table["11001"]
    clk.current = clk.current.replace(day=2)
    jma.latest = ["2026-12-02T19:00:00+09:00"]
    jma.maps["20261202190000"] = {k: v for k, v in MAP19.items() if k != "11001"}
    with jma.client() as client:
        result = collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    assert result.stations_refreshed
    assert conn.execute("SELECT active FROM stations WHERE station_id='11001'").fetchone()[0] == 0
