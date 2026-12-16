"""Shared test doubles: a scripted requests session and a fake clock."""

from collections import defaultdict
from typing import Any

import pytest
import requests


def make_response(status: int = 200, text: str = "", headers: dict[str, str] | None = None) -> requests.Response:
    """Build a requests.Response without touching the network."""
    response = requests.Response()
    response.status_code = status
    response._content = text.encode("utf-8")
    response.encoding = "utf-8"
    response.headers.update(headers or {})
    return response


class FakeSession(requests.Session):
    """Serves scripted responses per (method, url); strict mode forbids any request."""

    def __init__(self, script: dict[tuple[str, str], list[Any]] | None = None, strict: bool = False) -> None:
        super().__init__()
        self.script = defaultdict(list, script or {})
        self.strict = strict
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Record the call and return or raise the next scripted item."""
        if self.strict:
            raise AssertionError(f"Unexpected network request: {method} {url}")
        self.calls.append({"method": method, "url": url, **kwargs})
        queue = self.script[(method, url)]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item


class FakeClock:
    """A controllable clock whose sleep advances time and is recorded."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """Return the fake current time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Advance time instead of sleeping."""
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    """A fresh fake clock."""
    return FakeClock()
