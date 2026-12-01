"""SQLite 接続とスキーマ管理。

スキーマは PRAGMA user_version で版を管理し、MIGRATIONS を順に適用する。
既存の版を書き換えず、変更は必ず新しい版として末尾に追加すること。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# observations の値列。各列に品質フラグ列 <name>_aq が対応する。
VALUE_COLUMNS: tuple[str, ...] = (
    "temp",
    "humidity",
    "precip_1h",
    "precip_3h",
    "precip_24h",
    "wind_speed",
    "wind_dir",
    "sun_1h",
    "snow_depth",
    "snowfall_1h",
    "snowfall_6h",
    "snowfall_12h",
    "snowfall_24h",
    "pressure",
    "sea_level_pressure",
)
AQ_COLUMNS: tuple[str, ...] = tuple(f"{c}_aq" for c in VALUE_COLUMNS)
DATA_COLUMNS: tuple[str, ...] = tuple(x for c in VALUE_COLUMNS for x in (c, f"{c}_aq"))

_INTEGER_VALUE_COLUMNS = {"wind_dir"}


def _observation_value_ddl() -> str:
    lines = []
    for col in VALUE_COLUMNS:
        kind = "INTEGER" if col in _INTEGER_VALUE_COLUMNS else "REAL"
        lines.append(f"    {col} {kind},")
        lines.append(f"    {col}_aq INTEGER,")
    return "\n".join(lines)


MIGRATIONS: tuple[str, ...] = (
    # v1: Phase 1（観測所・観測値・訂正履歴・取得履歴）
    f"""
CREATE TABLE stations (
    station_id     TEXT PRIMARY KEY,
    name_ja        TEXT NOT NULL,
    name_kana      TEXT,
    name_en        TEXT,
    station_type   TEXT,
    pref_number    TEXT NOT NULL,
    pref_name      TEXT,
    area_name      TEXT,
    region_name    TEXT,
    lat            REAL NOT NULL,
    lon            REAL NOT NULL,
    alt_m          REAL,
    elems          TEXT NOT NULL,
    has_temp       INTEGER NOT NULL,
    has_precip     INTEGER NOT NULL,
    has_wind       INTEGER NOT NULL,
    has_sun        INTEGER NOT NULL,
    has_snow       INTEGER NOT NULL,
    has_humidity   INTEGER NOT NULL,
    has_pressure   INTEGER NOT NULL,
    active         INTEGER NOT NULL DEFAULT 1,
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE observations (
    station_id   TEXT NOT NULL REFERENCES stations(station_id),
    observed_at  TEXT NOT NULL,
{_observation_value_ddl()}
    source       TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (station_id, observed_at)
) WITHOUT ROWID;

CREATE INDEX idx_observations_observed_at ON observations(observed_at);

CREATE TABLE observation_revisions (
    id                   INTEGER PRIMARY KEY,
    station_id           TEXT NOT NULL,
    observed_at          TEXT NOT NULL,
    previous_json        TEXT NOT NULL,
    previous_source      TEXT NOT NULL,
    previous_fetched_at  TEXT NOT NULL,
    replaced_by_source   TEXT NOT NULL,
    replaced_at          TEXT NOT NULL
);

CREATE INDEX idx_observation_revisions_key ON observation_revisions(station_id, observed_at);

CREATE TABLE ingestion_logs (
    id             INTEGER PRIMARY KEY,
    run_id         TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('map', 'stations', 'legacy')),
    target_time    TEXT,
    status         TEXT NOT NULL CHECK (status IN ('success', 'not_available', 'failed')),
    started_at     TEXT NOT NULL,
    finished_at    TEXT NOT NULL,
    http_status    INTEGER,
    attempts       INTEGER NOT NULL DEFAULT 0,
    latest_time    TEXT,
    station_count  INTEGER,
    inserted       INTEGER,
    updated        INTEGER,
    unchanged      INTEGER,
    skipped        INTEGER,
    message        TEXT
);

CREATE INDEX idx_ingestion_logs_target ON ingestion_logs(kind, target_time);
CREATE INDEX idx_ingestion_logs_started ON ingestion_logs(started_at);
""",
    # v2: Phase 2（Discord 定点通知）。設定の正本は notifications.toml で、実行のたびにここへ同期する。
    """
CREATE TABLE notification_groups (
    group_id            TEXT PRIMARY KEY,
    title               TEXT NOT NULL,
    webhook_env         TEXT NOT NULL,
    mention             TEXT,
    enabled             INTEGER NOT NULL,
    daily_summary_hour  INTEGER,
    daily_graph         INTEGER NOT NULL DEFAULT 0,
    in_config           INTEGER NOT NULL DEFAULT 1,
    updated_at          TEXT NOT NULL
);

CREATE TABLE notification_stations (
    group_id      TEXT NOT NULL REFERENCES notification_groups(group_id) ON DELETE CASCADE,
    station_id    TEXT NOT NULL REFERENCES stations(station_id),
    sort_order    INTEGER NOT NULL,
    display_name  TEXT,
    PRIMARY KEY (group_id, station_id)
);

CREATE TABLE notification_logs (
    id           INTEGER PRIMARY KEY,
    group_id     TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('hourly', 'daily')),
    target_time  TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('sent', 'failed', 'dry_run')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    http_status  INTEGER,
    created_at   TEXT NOT NULL,
    content      TEXT,
    error        TEXT
);

CREATE UNIQUE INDEX ux_notification_logs_sent ON notification_logs(group_id, kind, target_time)
    WHERE status = 'sent';
CREATE INDEX idx_notification_logs_created ON notification_logs(created_at);
""",
    # v3: Phase 4（気象庁の日別値: 日最大瞬間風速・日最高/最低気温。地点別 point ファイルの翌日0時の値）
    """
CREATE TABLE daily_extremes (
    station_id      TEXT NOT NULL REFERENCES stations(station_id),
    obs_date        TEXT NOT NULL,
    max_temp        REAL,
    max_temp_aq     INTEGER,
    max_temp_time   TEXT,
    min_temp        REAL,
    min_temp_aq     INTEGER,
    min_temp_time   TEXT,
    gust            REAL,
    gust_aq         INTEGER,
    gust_dir        INTEGER,
    gust_time       TEXT,
    source          TEXT NOT NULL,
    fetched_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (station_id, obs_date)
) WITHOUT ROWID;

CREATE INDEX idx_daily_extremes_date ON daily_extremes(obs_date);

CREATE TABLE ingestion_logs_v3 (
    id             INTEGER PRIMARY KEY,
    run_id         TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('map', 'stations', 'legacy', 'daily')),
    target_time    TEXT,
    status         TEXT NOT NULL CHECK (status IN ('success', 'not_available', 'failed')),
    started_at     TEXT NOT NULL,
    finished_at    TEXT NOT NULL,
    http_status    INTEGER,
    attempts       INTEGER NOT NULL DEFAULT 0,
    latest_time    TEXT,
    station_count  INTEGER,
    inserted       INTEGER,
    updated        INTEGER,
    unchanged      INTEGER,
    skipped        INTEGER,
    message        TEXT
);

INSERT INTO ingestion_logs_v3 SELECT * FROM ingestion_logs;
DROP TABLE ingestion_logs;
ALTER TABLE ingestion_logs_v3 RENAME TO ingestion_logs;
CREATE INDEX idx_ingestion_logs_target ON ingestion_logs(kind, target_time);
CREATE INDEX idx_ingestion_logs_started ON ingestion_logs(started_at);
""",
)

SCHEMA_VERSION = len(MIGRATIONS)


def connect(path: Path | str, *, migrate_schema: bool = True) -> sqlite3.Connection:
    """WAL モードで接続する。トランザクションは transaction() で明示的に張る。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    if migrate_schema:
        migrate(conn)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"DBのスキーマ版 {current} はこのプログラム（{SCHEMA_VERSION}）より新しいです"
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        with transaction(conn):
            for statement in _split_sql(MIGRATIONS[version - 1]):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {version}")
    return SCHEMA_VERSION


def _split_sql(script: str) -> list[str]:
    """executescript は暗黙に COMMIT するため使わず、文単位で実行する。"""
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise ValueError(f"不完全なSQL文: {buffer!r}")
    return statements
