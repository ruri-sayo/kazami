"""コマンドライン入口: `kazami <サブコマンド>`。"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import uuid
from pathlib import Path

from . import __version__
from .backup import BackupError, create_backup, list_backups, restore_backup
from .collector import CollectorBusy, collect, collector_lock, refresh_stations
from .config import Settings
from .db import connect
from .jma.client import JmaClient
from .legacy import import_legacy_db
from .status import collect_status
from .timeutil import now_jst

log = logging.getLogger("kazami")


def _client(settings: Settings) -> JmaClient:
    return JmaClient(
        settings.base_url,
        user_agent=settings.user_agent,
        timeout=settings.http_timeout,
        retries=settings.http_retries,
    )


def cmd_init_db(settings: Settings, args) -> int:
    conn = connect(settings.db_path)
    conn.close()
    settings.db_path.chmod(0o600)
    print(f"DBを初期化しました: {settings.db_path}")
    return 0


def cmd_refresh_stations(settings: Settings, args) -> int:
    with collector_lock(settings.db_path), _client(settings) as client:
        conn = connect(settings.db_path)
        ok = refresh_stations(conn, client, settings, uuid.uuid4().hex[:12], now_jst)
        conn.close()
    return 0 if ok else 1


def cmd_collect(settings: Settings, args) -> int:
    with collector_lock(settings.db_path), _client(settings) as client:
        conn = connect(settings.db_path)
        result = collect(
            conn, client, settings, wait=not args.no_wait, backfill_hours=args.backfill_hours, max_hours=args.max_hours
        )
        conn.close()
    counts: dict[str, int] = {}
    for hour in result.hours:
        counts[hour.status] = counts.get(hour.status, 0) + 1
    print(
        f"run={result.run_id} target={result.target_hour} latest={result.latest_time} "
        f"target_ok={result.target_ok} results={counts}"
    )
    return 0 if result.target_ok else 1


def cmd_collect_daily(settings: Settings, args) -> int:
    from datetime import date

    from .daily import collect_daily

    dates = [date.fromisoformat(d) for d in args.date] if args.date else None
    with collector_lock(settings.db_path.with_name(settings.db_path.name + ".daily")), _client(settings) as client:
        conn = connect(settings.db_path)
        results = collect_daily(conn, client, settings, days_back=args.days, dates=dates)
        conn.close()
    for r in results:
        print(f"{r.obs_date}: {r.status} saved={r.saved}/{r.stations} not_found={r.not_found} failed={r.failed}")
    return 1 if any(r.status == "failed" for r in results) else 0


def cmd_import_legacy(settings: Settings, args) -> int:
    if not args.hokkaido and not args.uwano:
        print("--hokkaido か --uwano を指定してください", file=sys.stderr)
        return 2
    with collector_lock(settings.db_path):
        conn = connect(settings.db_path)
        for kind, path in (("hokkaido", args.hokkaido), ("uwano", args.uwano)):
            if path:
                stats = import_legacy_db(conn, Path(path).expanduser(), kind)
                print(json.dumps(stats.__dict__, ensure_ascii=False))
        conn.close()
    return 0


def cmd_backup(settings: Settings, args) -> int:
    path = create_backup(settings.db_path, settings.backup_dir, keep=settings.backup_keep)
    print(f"バックアップを作成しました: {path}")
    return 0


def cmd_list_backups(settings: Settings, args) -> int:
    for path in list_backups(settings.backup_dir):
        print(f"{path}\t{path.stat().st_size}")
    return 0


def cmd_restore(settings: Settings, args) -> int:
    target = Path(args.target).expanduser() if args.target else settings.db_path
    with collector_lock(target):
        moved = restore_backup(Path(args.backup).expanduser(), target, force=args.force)
    print(f"復元しました: {target}")
    if moved:
        print(f"復元前のDBは残してあります: {moved}")
    return 0


def cmd_status(settings: Settings, args) -> int:
    conn = connect(settings.db_path)
    status = collect_status(conn, settings.db_path, window_hours=args.hours)
    conn.close()
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0
    obs = status["observations"]
    rate = status["success_rate_window"]
    print(f"DB: {status['db_path']} ({status['db_size_bytes'] / 1e6:.1f} MB, schema v{status['schema_version']})")
    print(f"観測所: {status['stations']['active']} 稼働 / {status['stations']['total']} 登録")
    print(f"観測値: {obs['count']} 行（{obs['first']} 〜 {obs['last']}） 由来別 {obs['by_source']}")
    print(f"最終取得成功: {status['last_successful_fetch_at']}")
    print(f"直近{rate['hours']}時間の取得成功: {rate['successful_hours']}/{rate['hours']} 時刻")
    snap = status["latest_snapshot"]
    if snap:
        print(f"最新観測時刻: {snap['observed_at']}（{snap['stations_reported']} 地点）")
        for col, e in snap["elements"].items():
            if e["observing_stations"]:
                print(f"  {col:<20} 観測 {e['observing_stations']:>5} 地点 / 値なし {e['missing']:>4}")
    if status["notifications"]:
        print("Discord 通知:")
        for n in status["notifications"]:
            print(
                f"  {n['group_id']:<12} 有効={bool(n['enabled'])} 最終送信={n['last_sent']} "
                f"直近の状態={n['last_status']} 失敗({rate['hours']}h)={n['failed_in_window']}"
            )
    if status["recent_errors"]:
        print("直近のエラー:")
        for e in status["recent_errors"]:
            print(f"  {e['finished_at']} {e['kind']} {e['target_time']} {e['status']} {e['message']}")
    return 0


def cmd_notify(settings: Settings, args) -> int:
    from .notify.config import NotifyConfigError, load_config, sync_config
    from .notify.discord import DiscordWebhook, is_valid_webhook_url
    from .notify.runner import run_notifications
    from .timeutil import from_iso, to_iso

    try:
        groups = load_config(settings.notify_config_path)
    except NotifyConfigError as exc:
        log.error("%s", exc)
        return 1
    conn = connect(settings.db_path)
    try:
        if args.check:
            sync_config(conn, groups, now=to_iso(now_jst()))
            for g in groups:
                env_ok = is_valid_webhook_url(os.environ.get(g.webhook_env))
                print(
                    f"{g.group_id}: enabled={g.enabled} stations={len(g.stations)} "
                    f"daily={g.daily_summary_hour} graph={g.daily_graph} {g.webhook_env}={'設定済み' if env_ok else '未設定'}"
                )
            print(f"送信モード: {'送信する' if settings.notify_send else '試行のみ（KAZAMI_NOTIFY_SEND=0）'}")
            return 0
        send = settings.notify_send
        if args.dry_run:
            send = False
        elif args.send:
            send = True
        at = from_iso(args.at) if args.at else None
        with DiscordWebhook() as webhook:
            outcomes = run_notifications(
                conn, groups, send=send, webhook=webhook, at=at, only_group=args.group, force=args.force
            )
    except NotifyConfigError as exc:
        log.error("%s", exc)
        return 1
    finally:
        conn.close()
    for o in outcomes:
        print(f"--- {o.group_id} {o.kind} {o.target_time}: {o.status}{(' ' + o.error) if o.error else ''}")
        if o.status == "dry_run" or args.verbose:
            print(o.content)
    return 1 if any(o.status == "failed" for o in outcomes) else 0


def cmd_serve(settings: Settings, args) -> int:
    import uvicorn

    from .api.app import create_app, default_web_dist

    web_dist = Path(args.web_dist).expanduser() if args.web_dist else default_web_dist()
    if args.host not in ("127.0.0.1", "::1", "localhost") and not args.allow_non_loopback:
        log.error("ループバック以外での待ち受けは --allow-non-loopback が必要です（公開は Tailscale Serve で行う）")
        return 2
    app = create_app(settings, web_dist)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", proxy_headers=False, server_header=False)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kazami", description="かざみ: アメダス観測データの収集・蓄積")
    parser.add_argument("--version", action="version", version=f"kazami {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="DEBUGログを出す")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="DBを作成・マイグレーションする").set_defaults(func=cmd_init_db)
    sub.add_parser("refresh-stations", help="観測所一覧を取得し直す").set_defaults(func=cmd_refresh_stations)

    p = sub.add_parser("collect", help="毎時の全国データを取得する（タイマーから実行）")
    p.add_argument("--no-wait", action="store_true", help="今回の正時の公開を待たない")
    p.add_argument("--backfill-hours", type=int, default=None, help="補完する期間（時間）")
    p.add_argument("--max-hours", type=int, default=None, help="1回で取得する時刻数の上限")
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("collect-daily", help="前日の日最大瞬間風速・日最高/最低気温を取得する（1日1回）")
    p.add_argument("--date", action="append", help="取得する日（YYYY-MM-DD）。複数指定可")
    p.add_argument("--days", type=int, default=None, help="さかのぼる日数（既定 KAZAMI_DAILY_BACKFILL_DAYS）")
    p.set_defaults(func=cmd_collect_daily)

    p = sub.add_parser("import-legacy", help="旧通知スクリプトのDBを取り込む")
    p.add_argument("--hokkaido", help="北海道方面スクリプトのDB（Hokkaido_snow.db）")
    p.add_argument("--uwano", help="兎和野高原スクリプトのDB（weather_history.db）")
    p.set_defaults(func=cmd_import_legacy)

    sub.add_parser("backup", help="DBのバックアップを作成する").set_defaults(func=cmd_backup)
    sub.add_parser("list-backups", help="バックアップの一覧").set_defaults(func=cmd_list_backups)

    p = sub.add_parser("restore", help="バックアップから復元する（収集タイマー停止後に実行）")
    p.add_argument("backup", help="kazami-*.sqlite3.gz")
    p.add_argument("--target", help="復元先（既定は KAZAMI_DB_PATH）")
    p.add_argument("--force", action="store_true", help="既存DBを退避して置き換える")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("notify", help="Discord 定点通知（収集の後に実行）")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="送信せず文面を表示する（KAZAMI_NOTIFY_SEND より優先）")
    mode.add_argument("--send", action="store_true", help="送信する（KAZAMI_NOTIFY_SEND より優先）")
    mode.add_argument("--check", action="store_true", help="設定と Webhook の有無だけ確認する")
    p.add_argument("--group", help="このグループだけ")
    p.add_argument("--at", help="対象時刻（ISO 8601、例 2026-12-01T19:00:00+09:00）。既定は現在の正時")
    p.add_argument("--force", action="store_true", help="送信済みでも送り直す")
    p.set_defaults(func=cmd_notify)

    p = sub.add_parser("serve", help="Web ダッシュボードを起動する（ループバックで待ち受け）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--web-dist", help="フロントエンドのビルド結果（既定 KAZAMI_WEB_DIST または ~/apps/kazami/frontend/dist）")
    p.add_argument("--allow-non-loopback", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("status", help="取得状況を表示する")
    p.add_argument("--json", action="store_true")
    p.add_argument("--hours", type=int, default=24, help="成功率を数える期間")
    p.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings.from_env()
    try:
        return args.func(settings, args)
    except CollectorBusy as exc:
        log.error("%s", exc)
        return 75  # EX_TEMPFAIL
    except (BackupError, FileNotFoundError, RuntimeError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
