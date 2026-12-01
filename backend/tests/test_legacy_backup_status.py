import sqlite3

import pytest

from kazami.backup import BackupError, create_backup, list_backups, restore_backup
from kazami.collector import collect
from kazami.db import SCHEMA_VERSION, connect, schema_version
from kazami.legacy import import_legacy_db
from kazami.status import collect_status
from kazami.store import upsert_stations
from kazami.jma.parse import parse_station_table

from .conftest import load_fixture


def make_hokkaido_db(path):
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE observations (station_id TEXT, timestamp TEXT, temp REAL, snow INTEGER,"
        " PRIMARY KEY (station_id, timestamp))"
    )
    db.executemany(
        "INSERT INTO observations VALUES (?, ?, ?, ?)",
        [
            ("14296", "20261130180000", 1.5, 0),
            ("14296", "20261130181000", 1.4, 0),  # 10分値は取り込まない
            ("14296", "20261201190000", 9.9, 3),  # 気象庁から取得済みの時刻
            ("16091", "20261130180000", 2.0, None),  # 小樽（フィクスチャの観測所一覧に無い）
        ],
    )
    db.commit()
    db.close()


def make_uwano_db(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE observations (timestamp TEXT PRIMARY KEY, temp REAL, snow INTEGER)")
    db.executemany("INSERT INTO observations VALUES (?, ?, ?)", [("20261130180000", -0.5, 12)])
    db.commit()
    db.close()


def test_migration_is_versioned(conn):
    assert schema_version(conn) == SCHEMA_VERSION
    conn.close()


def test_legacy_import(conn, settings, fake_jma, clock, tmp_path):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = load_fixture("map_20261201190000.json")
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)

    hokkaido, uwano = tmp_path / "h.db", tmp_path / "u.db"
    make_hokkaido_db(hokkaido)
    make_uwano_db(uwano)
    stats = import_legacy_db(conn, hokkaido, "hokkaido")
    assert (stats.read, stats.inserted, stats.existing, stats.non_hourly, stats.unknown_station) == (4, 1, 1, 1, 1)
    ustats = import_legacy_db(conn, uwano, "uwano")
    assert ustats.inserted == 1

    # 気象庁の値は上書きされない
    row = conn.execute(
        "SELECT temp, source FROM observations WHERE station_id='14296' AND observed_at='2026-12-01T19:00:00+09:00'"
    ).fetchone()
    assert row["source"] == "jma_map" and row["temp"] != 9.9
    legacy = conn.execute(
        "SELECT temp, temp_aq, snow_depth, source FROM observations WHERE station_id='63071'"
        " AND observed_at='2026-11-30T18:00:00+09:00'"
    ).fetchone()
    assert tuple(legacy) == (-0.5, None, 12.0, "legacy_uwano_bot")

    # 2回目は何も増えない
    again = import_legacy_db(conn, hokkaido, "hokkaido")
    assert again.inserted == 0


def test_jma_data_replaces_legacy_row(conn, settings, fake_jma, clock, tmp_path):
    upsert_stations(conn, parse_station_table(load_fixture("amedastable.json")), seen_at="2026-12-01T00:00:00+09:00")
    hokkaido = tmp_path / "h.db"
    make_hokkaido_db(hokkaido)
    import_legacy_db(conn, hokkaido, "hokkaido")
    assert conn.execute(
        "SELECT source FROM observations WHERE station_id='14296' AND observed_at='2026-12-01T19:00:00+09:00'"
    ).fetchone()[0] == "legacy_hokkaido_bot"

    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = load_fixture("map_20261201190000.json")
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    row = conn.execute(
        "SELECT source FROM observations WHERE station_id='14296' AND observed_at='2026-12-01T19:00:00+09:00'"
    ).fetchone()
    assert row[0] == "jma_map"
    assert conn.execute("SELECT previous_source FROM observation_revisions").fetchone()[0] == "legacy_hokkaido_bot"


def test_legacy_requires_stations(conn, tmp_path):
    hokkaido = tmp_path / "h.db"
    make_hokkaido_db(hokkaido)
    with pytest.raises(RuntimeError):
        import_legacy_db(conn, hokkaido, "hokkaido")


def test_backup_and_restore_roundtrip(conn, settings, fake_jma, clock, tmp_path):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = load_fixture("map_20261201190000.json")
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    rows = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]

    first = create_backup(settings.db_path, settings.backup_dir, keep=2, now=clk.current)
    assert first.stat().st_mode & 0o777 == 0o600
    for minute in (20, 30):
        create_backup(settings.db_path, settings.backup_dir, keep=2, now=clk.current.replace(minute=minute))
    assert len(list_backups(settings.backup_dir)) == 2  # 古いものは削除
    latest = list_backups(settings.backup_dir)[-1]

    target = tmp_path / "restored" / "kazami.sqlite3"
    assert restore_backup(latest, target) is None
    restored = connect(target)
    assert restored.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == rows
    restored.close()

    with pytest.raises(BackupError):
        restore_backup(latest, target)
    moved = restore_backup(latest, target, force=True, now=clk.current)
    assert moved is not None and moved.exists() and target.exists()


def test_status_reports_missing_rates(conn, settings, fake_jma, clock):
    jma = fake_jma("2026-12-01T19:00:00+09:00")
    jma.maps["20261201190000"] = load_fixture("map_20261201190000.json")
    clk = clock(2026, 12, 1, 19, 12)
    with jma.client() as client:
        collect(conn, client, settings, now=clk, sleep=clk.sleep, backfill_hours=0)
    status = collect_status(conn, settings.db_path)
    snap = status["latest_snapshot"]
    assert snap["observed_at"] == "2026-12-01T19:00:00+09:00"
    assert snap["stations_reported"] == 10
    snow = snap["elements"]["snow_depth"]
    assert snow["observing_stations"] >= 1
    assert status["stations"]["active"] == 10
