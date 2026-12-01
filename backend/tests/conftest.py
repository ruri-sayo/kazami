from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from kazami.config import Settings
from kazami.db import connect
from kazami.jma.client import JmaClient
from kazami.timeutil import JST

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "data" / "kazami.sqlite3",
        raw_dir=tmp_path / "raw",
        backup_dir=tmp_path / "backups",
        request_interval=0,
        poll_interval=60,  # Clock.sleep が時計を進める
        backfill_hours=6,
        recheck_hours=2,
    )


@pytest.fixture
def conn(settings: Settings):
    c = connect(settings.db_path)
    yield c
    c.close()


class FakeJma:
    """気象庁サーバの代わり。maps に {YYYYMMDDHHMMSS: payload} を入れておくと返す。"""

    def __init__(self, latest: str):
        self.latest = [latest]  # 呼ぶたびに先頭から消費し、最後の値を返し続ける
        self.maps: dict[str, object] = {}
        self.points: dict[str, object] = {}  # {"{station_id}/{YYYYMMDD_HH}": payload}
        self.table = load_fixture("amedastable.json")
        self.requests: list[str] = []
        self.fail_paths: dict[str, list[int]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        if path in self.fail_paths and self.fail_paths[path]:
            return httpx.Response(self.fail_paths[path].pop(0))
        if path.endswith("/data/latest_time.txt"):
            value = self.latest.pop(0) if len(self.latest) > 1 else self.latest[0]
            return httpx.Response(200, text=value)
        if path.endswith("/const/amedastable.json"):
            return httpx.Response(200, json=self.table)
        if "/data/map/" in path:
            stamp = path.rsplit("/", 1)[1].removesuffix(".json")
            if stamp in self.maps:
                payload = self.maps[stamp]
                if isinstance(payload, (bytes, str)):
                    return httpx.Response(200, content=payload)
                return httpx.Response(200, json=payload)
            return httpx.Response(404)
        if "/data/point/" in path:
            key = path.split("/data/point/", 1)[1].removesuffix(".json")
            if key in self.points:
                return httpx.Response(200, json=self.points[key])
            return httpx.Response(404)
        return httpx.Response(404)

    def client(self) -> JmaClient:
        return JmaClient(
            "https://example.invalid/bosai/amedas",
            user_agent="kazami-test",
            transport=httpx.MockTransport(self.handler),
            retries=3,
            sleep=lambda _: None,
        )


@pytest.fixture
def fake_jma() -> Callable[[str], FakeJma]:
    return FakeJma


class Clock:
    def __init__(self, start: datetime):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        from datetime import timedelta

        self.current += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> Callable[..., Clock]:
    def make(*args) -> Clock:
        return Clock(datetime(*args, tzinfo=JST))

    return make
