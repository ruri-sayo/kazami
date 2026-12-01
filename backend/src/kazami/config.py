"""設定。すべて環境変数から読む（systemd の EnvironmentFile で渡す想定）。"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import __version__

DEFAULT_DATA_DIR = Path.home() / ".local" / "share" / "kazami"
DEFAULT_CONFIG_DIR = Path.home() / ".config" / "kazami"
_TRUE = {"1", "true", "yes", "on"}
DEFAULT_USER_AGENT = f"kazami/{__version__} (personal AMeDAS observation archive)"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    raw_dir: Path | None
    backup_dir: Path
    backup_keep: int = 14
    base_url: str = "https://www.jma.go.jp/bosai/amedas"
    user_agent: str = DEFAULT_USER_AGENT
    http_timeout: float = 30.0
    http_retries: int = 3
    request_interval: float = 1.0
    backfill_hours: int = 168
    recheck_hours: int = 3
    max_not_available: int = 3
    wait_until_minute: int = 50
    poll_interval: float = 60.0
    station_refresh_hours: int = 24
    daily_backfill_days: int = 7
    notify_config_path: Path = DEFAULT_CONFIG_DIR / "notifications.toml"
    notify_send: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        def get(name: str) -> str | None:
            value = env.get(name)
            return value if value not in (None, "") else None

        data_dir = Path(get("KAZAMI_DATA_DIR") or DEFAULT_DATA_DIR).expanduser()
        raw_setting = env.get("KAZAMI_RAW_DIR")
        if raw_setting is None:
            raw_dir: Path | None = data_dir / "raw"
        elif raw_setting.strip().lower() in ("", "off", "none", "0"):
            raw_dir = None
        else:
            raw_dir = Path(raw_setting).expanduser()

        def num(name: str, default, cast):
            value = get(name)
            return default if value is None else cast(value)

        return cls(
            db_path=Path(get("KAZAMI_DB_PATH") or data_dir / "kazami.sqlite3").expanduser(),
            raw_dir=raw_dir,
            backup_dir=Path(get("KAZAMI_BACKUP_DIR") or data_dir / "backups").expanduser(),
            backup_keep=num("KAZAMI_BACKUP_KEEP", cls.backup_keep, int),
            base_url=(get("KAZAMI_JMA_BASE_URL") or cls.base_url).rstrip("/"),
            user_agent=get("KAZAMI_USER_AGENT") or cls.user_agent,
            http_timeout=num("KAZAMI_HTTP_TIMEOUT", cls.http_timeout, float),
            http_retries=num("KAZAMI_HTTP_RETRIES", cls.http_retries, int),
            request_interval=num("KAZAMI_REQUEST_INTERVAL", cls.request_interval, float),
            backfill_hours=num("KAZAMI_BACKFILL_HOURS", cls.backfill_hours, int),
            recheck_hours=num("KAZAMI_RECHECK_HOURS", cls.recheck_hours, int),
            max_not_available=num("KAZAMI_MAX_NOT_AVAILABLE", cls.max_not_available, int),
            wait_until_minute=num("KAZAMI_WAIT_UNTIL_MINUTE", cls.wait_until_minute, int),
            poll_interval=num("KAZAMI_POLL_INTERVAL", cls.poll_interval, float),
            station_refresh_hours=num("KAZAMI_STATION_REFRESH_HOURS", cls.station_refresh_hours, int),
            daily_backfill_days=num("KAZAMI_DAILY_BACKFILL_DAYS", cls.daily_backfill_days, int),
            notify_config_path=Path(
                get("KAZAMI_NOTIFY_CONFIG") or DEFAULT_CONFIG_DIR / "notifications.toml"
            ).expanduser(),
            notify_send=(get("KAZAMI_NOTIFY_SEND") or "0").strip().lower() in _TRUE,
        )
