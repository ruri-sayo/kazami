import json
from datetime import date, datetime, timedelta

import httpx
import pytest

from kazami.jma.parse import parse_station_table
from kazami.notify.compose import compose_daily, compose_hourly, fmt_time
from kazami.notify.config import GroupConfig, NotifyConfigError, StationEntry, parse_config, sync_config
from kazami.notify.discord import DiscordWebhook, split_content
from kazami.notify.runner import run_notifications
from kazami.store import upsert_stations
from kazami.timeutil import JST, to_iso

from .conftest import load_fixture

WEBHOOK = "https://discord.com/api/webhooks/123/abc"
T19 = datetime(2026, 12, 1, 19, tzinfo=JST)


def put(conn, station_id, at, temp=None, temp_aq=0, snow=None, snow_aq=0, source="jma_map"):
    conn.execute(
        "INSERT OR REPLACE INTO observations (station_id, observed_at, temp, temp_aq, snow_depth, snow_depth_aq,"
        " source, fetched_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (station_id, to_iso(at), temp, temp_aq, snow, snow_aq, source, to_iso(at), to_iso(at)),
    )


@pytest.fixture
def stations(conn):
    upsert_stations(conn, parse_station_table(load_fixture("amedastable.json")), seen_at="2026-12-01T00:00:00+09:00")
    return conn


def group(**kw):
    base = dict(
        group_id="hokkaido", title="北海道方面", webhook_env="HOOK",
        stations=(StationEntry("15041"), StationEntry("14296"), StationEntry("11016")),
    )
    base.update(kw)
    return GroupConfig(**base)


def test_hourly_diffs_state_comparison_time(stations):
    conn = stations
    put(conn, "15041", T19 - timedelta(hours=1), temp=-0.8, snow=38)
    put(conn, "15041", T19, temp=-1.1, snow=39)
    # 千歳: 18時の気温が欠測 → 17時と比較し、その時刻を明示
    put(conn, "14296", T19 - timedelta(hours=2), temp=4.0, snow=0)
    put(conn, "14296", T19 - timedelta(hours=1), temp=None, temp_aq=5, snow=0)
    put(conn, "14296", T19, temp=3.2, snow=0)
    # 稚内: 今回の値が無い（古い値を出さない）
    put(conn, "11016", T19 - timedelta(hours=1), temp=1.0, snow=0)
    text = compose_hourly(conn, group(), T19)
    lines = text.split("\n")
    assert lines[0] == "【北海道方面】12/01 19:00 の気温・積雪深"
    assert lines[1] == "朱鞠内：気温 -1.1℃（18:00比 -0.3℃）／積雪 39cm（18:00比 +1cm）"
    assert lines[2] == "千歳：気温 3.2℃（17:00比 -0.8℃）／積雪 0cm（18:00比 ±0cm）"
    assert lines[3] == "稚内：19:00 のデータ未取得"


def test_hourly_no_previous_means_no_diff_and_missing_is_explicit(stations):
    conn = stations
    put(conn, "15041", T19, temp=-1.1, snow=None, snow_aq=5)
    text = compose_hourly(conn, group(stations=(StationEntry("15041", "朱鞠内（幌加内町）"),)), T19)
    assert text.split("\n")[1] == "朱鞠内（幌加内町）：気温 -1.1℃／積雪 欠測"


def test_hourly_unobserved_snow_is_not_zero(stations):
    conn = stations
    put(conn, "11001", T19, temp=4.0, snow=None, snow_aq=None)  # 宗谷岬は積雪を観測しない
    text = compose_hourly(conn, group(stations=(StationEntry("11001"),)), T19)
    assert "積雪 観測なし" in text and "0cm" not in text


def test_hourly_baseline_across_midnight_shows_date(stations):
    conn = stations
    t0 = datetime(2026, 12, 2, 0, tzinfo=JST)
    put(conn, "15041", t0 - timedelta(hours=1), temp=-2.0, snow=40)
    put(conn, "15041", t0, temp=-2.5, snow=41)
    text = compose_hourly(conn, group(stations=(StationEntry("15041"),)), t0)
    assert "12/01 23:00比 -0.5℃" in text
    assert fmt_time(t0, t0) == "00:00"


def test_hourly_ignores_baseline_older_than_24h(stations):
    conn = stations
    put(conn, "15041", T19 - timedelta(hours=25), temp=0.0, snow=30)
    put(conn, "15041", T19, temp=-1.0, snow=31)
    text = compose_hourly(conn, group(stations=(StationEntry("15041"),)), T19)
    assert "比" not in text


def test_mention_is_prefixed(stations):
    put(stations, "63071", T19, temp=11.5, snow=0)
    g = group(group_id="uwano", title="兎和野高原", stations=(StationEntry("63071"),), mention="<@123456789012345678>")
    assert compose_hourly(stations, g, T19).startswith("<@123456789012345678> 【兎和野高原】")


def test_daily_summary_uses_jma_day_boundary(stations):
    conn = stations
    day = date(2026, 11, 30)
    base = datetime(2026, 11, 30, 0, tzinfo=JST)
    put(conn, "15041", base, temp=99.0, snow=30)  # 0時は前日分（日界）: 気温は集計に入れない
    for h in range(1, 25):
        put(conn, "15041", base + timedelta(hours=h), temp=-h / 2, snow=30 + (h // 12))
    text = compose_daily(conn, group(stations=(StationEntry("15041"),)), day)
    line = text.split("\n")[1]
    assert line.startswith("朱鞠内：最高 -0.5℃／最低 -12.0℃")
    assert "（24/24）" in line
    assert "積雪 最大 32cm・増減 +2cm" in line
    assert "公式の日最高・最低気温とは異なります" in text


def test_daily_summary_counts_valid_hours(stations):
    conn = stations
    base = datetime(2026, 11, 30, 0, tzinfo=JST)
    for h in range(1, 13):
        put(conn, "15041", base + timedelta(hours=h), temp=1.0, snow=None, snow_aq=5)
    text = compose_daily(conn, group(stations=(StationEntry("15041"), StationEntry("14296"))), date(2026, 11, 30))
    assert "（12/24）" in text
    assert "千歳：データなし" in text


def test_parse_config_validates():
    cfg = parse_config(
        {
            "groups": [
                {"id": "hokkaido", "title": "北海道方面", "webhook_env": "HOOK", "stations": ["14296", {"id": "15041", "name": "朱鞠内"}],
                 "daily_summary_hour": 9},
            ]
        }
    )
    assert cfg[0].stations[1].display_name == "朱鞠内"
    bad = [
        {"groups": []},
        {"groups": [{"id": "A", "title": "x", "webhook_env": "HOOK", "stations": ["14296"]}]},
        {"groups": [{"id": "a", "title": "x", "webhook_env": "https://discord.com/api/webhooks/1/x", "stations": ["14296"]}]},
        {"groups": [{"id": "a", "title": "x", "webhook_env": "HOOK", "stations": ["1429"]}]},
        {"groups": [{"id": "a", "title": "x", "webhook_env": "HOOK", "stations": ["14296"], "mention": "@everyone"}]},
        {"groups": [{"id": "a", "title": "x", "webhook_env": "HOOK", "stations": ["14296"], "daily_graph": True}]},
        {"groups": [{"id": "a", "title": "x", "webhook_env": "HOOK", "stations": ["14296"], "webhook": "x"}]},
    ]
    for data in bad:
        with pytest.raises(NotifyConfigError):
            parse_config(data)


def test_example_config_parses_and_matches_spec():
    import tomllib
    from pathlib import Path

    path = Path(__file__).parents[2] / "config" / "notifications.example.toml"
    groups = {g.group_id: g for g in parse_config(tomllib.loads(path.read_text(encoding="utf-8")))}
    hokkaido = [s.station_id for s in groups["hokkaido"].stations]
    assert len(hokkaido) == 11 and "16091" not in hokkaido  # 小樽は対象外
    assert [s.station_id for s in groups["uwano"].stations] == ["63071"]


def test_sync_config_rejects_unknown_station_and_disables_removed(stations):
    conn = stations
    sync_config(conn, [group(stations=(StationEntry("14296"),))], now="t1")
    sync_config(conn, [group(group_id="other", stations=(StationEntry("14296"),))], now="t2")
    rows = dict(conn.execute("SELECT group_id, enabled FROM notification_groups").fetchall())
    assert rows == {"hokkaido": 0, "other": 1}
    with pytest.raises(NotifyConfigError):
        sync_config(conn, [group(stations=(StationEntry("99999"),))], now="t3")


class FakeDiscord:
    def __init__(self, statuses=None):
        self.statuses = list(statuses or [])
        self.posts = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.posts.append(request)
        status = self.statuses.pop(0) if self.statuses else 204
        if status == 429:
            return httpx.Response(429, json={"retry_after": 0.1})
        return httpx.Response(status)

    def webhook(self):
        return DiscordWebhook(transport=httpx.MockTransport(self.handler), sleep=lambda _: None)


def test_runner_dry_run_does_not_post_and_does_not_block_send(stations):
    conn = stations
    put(conn, "14296", T19, temp=3.2, snow=0)
    discord = FakeDiscord()
    g = group(stations=(StationEntry("14296"),))
    with discord.webhook() as wh:
        out = run_notifications(conn, [g], send=False, webhook=wh, env={"HOOK": WEBHOOK}, at=T19, now=lambda: T19)
        assert [o.status for o in out] == ["dry_run"] and discord.posts == []
        out = run_notifications(conn, [g], send=True, webhook=wh, env={"HOOK": WEBHOOK}, at=T19, now=lambda: T19)
        assert [o.status for o in out] == ["sent"]
        out = run_notifications(conn, [g], send=True, webhook=wh, env={"HOOK": WEBHOOK}, at=T19, now=lambda: T19)
        assert [o.status for o in out] == ["skipped"]  # 二重送信しない
    assert len(discord.posts) == 1
    body = json.loads(discord.posts[0].content)
    assert body["content"].startswith("【北海道方面】12/01 19:00")
    assert body["allowed_mentions"] == {"parse": ["users", "roles"]}


def test_runner_failure_is_logged_without_url_and_retried_next_run(stations):
    conn = stations
    put(conn, "14296", T19, temp=3.2, snow=0)
    discord = FakeDiscord([500, 500, 500, 429, 204])
    g = group(stations=(StationEntry("14296"),))
    with discord.webhook() as wh:
        out = run_notifications(conn, [g], send=True, webhook=wh, env={"HOOK": WEBHOOK}, at=T19, now=lambda: T19)
        assert out[0].status == "failed"
        out = run_notifications(conn, [g], send=True, webhook=wh, env={"HOOK": WEBHOOK}, at=T19, now=lambda: T19)
        assert out[0].status == "sent"
    errors = [r[0] for r in conn.execute("SELECT error FROM notification_logs WHERE status='failed'")]
    assert errors and all("webhooks" not in e and "abc" not in e for e in errors)


def test_runner_missing_webhook_env_fails_cleanly(stations):
    put(stations, "14296", T19, temp=3.2, snow=0)
    with FakeDiscord().webhook() as wh:
        out = run_notifications(
            stations, [group(stations=(StationEntry("14296"),))], send=True, webhook=wh, env={}, at=T19, now=lambda: T19
        )
    assert out[0].status == "failed" and "HOOK" in out[0].error


def test_runner_sends_daily_with_graph_at_summary_hour(stations):
    conn = stations
    t9 = datetime(2026, 12, 1, 9, tzinfo=JST)
    for h in range(0, 25):
        put(conn, "63071", datetime(2026, 11, 30, 0, tzinfo=JST) + timedelta(hours=h), temp=1.0 + h, snow=5)
    put(conn, "63071", t9, temp=2.0, snow=5)
    g = group(group_id="uwano", title="兎和野高原", stations=(StationEntry("63071"),), daily_summary_hour=9, daily_graph=True)
    discord = FakeDiscord()
    with discord.webhook() as wh:
        out = run_notifications(
            conn, [g], send=True, webhook=wh, env={"HOOK": WEBHOOK}, at=t9, now=lambda: t9,
            render_graph=lambda points, **kw: b"\x89PNG fake " + str(len(points)).encode(),
        )
    assert [(o.kind, o.target_time, o.status) for o in out] == [
        ("hourly", "2026-12-01T09:00:00+09:00", "sent"),
        ("daily", "2026-11-30", "sent"),
    ]
    multipart = discord.posts[1]
    assert b'filename="kazami_63071_20261130.png"' in multipart.content
    assert b"\x89PNG fake 24" in multipart.content


def test_real_graph_renders_png(stations):
    pytest.importorskip("matplotlib")
    from kazami.notify.compose import daily_points
    from kazami.notify.graph import render_daily_graph

    for h in range(1, 25):
        put(stations, "63071", datetime(2026, 11, 30, 0, tzinfo=JST) + timedelta(hours=h), temp=h / 3, snow=h)
    png = render_daily_graph(daily_points(stations, "63071", date(2026, 11, 30)), station_label="Uwano", day=date(2026, 11, 30))
    assert png.startswith(b"\x89PNG")


def test_disabled_group_is_skipped(stations):
    with FakeDiscord().webhook() as wh:
        out = run_notifications(
            stations, [group(enabled=False, stations=(StationEntry("14296"),))], send=True, webhook=wh,
            env={"HOOK": WEBHOOK}, at=T19, now=lambda: T19,
        )
    assert out == []


def test_split_content_respects_limit():
    lines = ["あ" * 900, "い" * 900, "う" * 900]
    chunks = split_content("\n".join(lines), limit=2000)
    assert len(chunks) == 2 and all(len(c) <= 2000 for c in chunks)
    assert split_content("x" * 4500, limit=2000) == ["x" * 2000, "x" * 2000, "x" * 500]
