"""気象庁アメダスデータのHTTP取得。再試行と404の区別だけを担当する。"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from ..timeutil import parse_latest_time, to_jma_stamp
from .parse import JmaFormatError

log = logging.getLogger(__name__)


class JmaFetchError(RuntimeError):
    """再試行しても取得できなかった。"""

    def __init__(self, message: str, *, status: int | None, attempts: int):
        super().__init__(message)
        self.status = status
        self.attempts = attempts


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    attempts: int
    content: bytes | None  # 404 のとき None

    @property
    def found(self) -> bool:
        return self.content is not None

    def json(self) -> Any:
        if self.content is None:
            raise JmaFormatError(f"本文がありません: {self.url}")
        try:
            return json.loads(self.content)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise JmaFormatError(f"JSONとして読めません: {self.url}: {exc}") from exc


class JmaClient:
    def __init__(
        self,
        base_url: str,
        *,
        user_agent: str,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 2.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers={"User-Agent": user_agent},
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )
        self._retries = max(1, retries)
        self._backoff = backoff
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> JmaClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def get(self, path: str) -> FetchResult:
        """200 なら本文、404 なら content=None。それ以外は再試行し、尽きたら JmaFetchError。"""
        url = str(self._http.base_url.join(path))
        last_status: int | None = None
        last_error = ""
        for attempt in range(1, self._retries + 1):
            try:
                response = self._http.get(path)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                last_status = response.status_code
                if response.status_code == 200:
                    return FetchResult(url, 200, attempt, response.content)
                if response.status_code == 404:
                    return FetchResult(url, 404, attempt, None)
                last_error = f"HTTP {response.status_code}"
                if response.status_code < 500 and response.status_code != 429:
                    break  # 再試行しても変わらない
            if attempt < self._retries:
                delay = self._backoff * (2 ** (attempt - 1))
                log.warning("取得失敗 %s (%s)。%.0f秒後に再試行 %d/%d", url, last_error, delay, attempt, self._retries)
                self._sleep(delay)
        raise JmaFetchError(f"取得できませんでした: {url}: {last_error}", status=last_status, attempts=attempt)

    def latest_time(self) -> datetime:
        result = self.get("data/latest_time.txt")
        if not result.found:
            raise JmaFetchError("latest_time.txt が見つかりません", status=404, attempts=result.attempts)
        try:
            return parse_latest_time(result.content.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise JmaFormatError(f"latest_time.txt を解釈できません: {exc}") from exc

    def station_table(self) -> FetchResult:
        return self.get("const/amedastable.json")

    def map_at(self, observed_at: datetime) -> FetchResult:
        return self.get(f"data/map/{to_jma_stamp(observed_at)}.json")

    def point_block(self, station_id: str, block_start: datetime) -> FetchResult:
        """地点別の3時間ブロック（block_start は 0,3,…,21 時）。"""
        return self.get(f"data/point/{station_id}/{block_start:%Y%m%d}_{block_start.hour:02d}.json")
