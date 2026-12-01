"""Discord Webhook への投稿。URL はログ・例外メッセージに出さない。"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

ALLOWED_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")
MAX_CONTENT = 2000


class DiscordError(RuntimeError):
    def __init__(self, message: str, *, status: int | None, attempts: int):
        super().__init__(message)
        self.status = status
        self.attempts = attempts


@dataclass(frozen=True)
class Attachment:
    filename: str
    content: bytes
    content_type: str = "image/png"


@dataclass(frozen=True)
class PostResult:
    status: int
    attempts: int


def is_valid_webhook_url(url: str | None) -> bool:
    return bool(url) and url.startswith(ALLOWED_PREFIXES) and len(url) < 300 and " " not in url


def split_content(content: str, limit: int = MAX_CONTENT) -> list[str]:
    """2000文字制限に合わせて行単位で分割する。"""
    chunks: list[str] = []
    current = ""
    for line in content.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


class DiscordWebhook:
    def __init__(
        self,
        *,
        timeout: float = 15.0,
        retries: int = 3,
        backoff: float = 2.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http = httpx.Client(timeout=timeout, transport=transport)
        self._retries = max(1, retries)
        self._backoff = backoff
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> DiscordWebhook:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def post(self, url: str, content: str, attachment: Attachment | None = None) -> PostResult:
        """本文を（必要なら分割して）投稿する。添付は最後の投稿に付ける。"""
        if not is_valid_webhook_url(url):
            raise DiscordError("Webhook URL が設定されていないか、Discord のURLではありません", status=None, attempts=0)
        chunks = split_content(content)
        total_attempts = 0
        status = 0
        for index, chunk in enumerate(chunks):
            file = attachment if index == len(chunks) - 1 else None
            result = self._post_one(url, chunk, file)
            total_attempts += result.attempts
            status = result.status
        return PostResult(status, total_attempts)

    def _post_one(self, url: str, content: str, attachment: Attachment | None) -> PostResult:
        payload = {"content": content, "allowed_mentions": {"parse": ["users", "roles"]}}
        last_status: int | None = None
        last_error = ""
        for attempt in range(1, self._retries + 1):
            try:
                if attachment is None:
                    response = self._http.post(url, json=payload)
                else:
                    response = self._http.post(
                        url,
                        data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                        files={"files[0]": (attachment.filename, attachment.content, attachment.content_type)},
                    )
            except httpx.HTTPError as exc:
                last_error = type(exc).__name__  # 例外文字列にはURLが含まれうるので型名だけ
                delay = self._backoff * (2 ** (attempt - 1))
            else:
                last_status = response.status_code
                if 200 <= response.status_code < 300:
                    return PostResult(response.status_code, attempt)
                last_error = f"HTTP {response.status_code}"
                if response.status_code == 429:
                    delay = _retry_after(response)
                elif response.status_code >= 500:
                    delay = self._backoff * (2 ** (attempt - 1))
                else:
                    raise DiscordError(f"Discord への投稿が拒否されました: {last_error}", status=last_status, attempts=attempt)
            if attempt < self._retries:
                log.warning("Discord への投稿に失敗（%s）。%.1f秒後に再試行 %d/%d", last_error, delay, attempt, self._retries)
                self._sleep(delay)
        raise DiscordError(f"Discord へ投稿できませんでした: {last_error}", status=last_status, attempts=self._retries)


def _retry_after(response: httpx.Response) -> float:
    try:
        value = float(response.json().get("retry_after", 1.0))
    except (ValueError, AttributeError, json.JSONDecodeError):
        value = float(response.headers.get("Retry-After", "1") or 1)
    return min(max(value, 0.5), 60.0)
