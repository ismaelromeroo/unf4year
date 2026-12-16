"""Polite HTTP client: on-disk cache, global rate limit, retries with backoff."""

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from unf_scrapers.json_output import write_text_atomic

DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[1] / ".cache"
DEFAULT_USER_AGENT = "unf4year-scraper/0.1 (+https://github.com/ismaelromeroo/unf4year)"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0

ResponseValidator = Callable[["HttpResponse"], None]
SessionSetup = Callable[["ClientSession"], None]


class FetchError(Exception):
    """A request failed for good (retries exhausted or a non-retryable status)."""

    def __init__(self, url: str, status: int | None, message: str) -> None:
        """Remember the URL and HTTP status (None for network errors)."""
        super().__init__(f"{url}: {message}")
        self.url = url
        self.status = status
        self.message = message


@dataclass(frozen=True)
class HttpResponse:
    """A successful response, from the network or the disk cache."""

    url: str
    status: int
    text: str
    from_cache: bool

    def json(self) -> Any:
        """Decode the response body as JSON."""
        return json.loads(self.text)


class _DiskCache:
    """One JSON file per request, named by a hash of method, URL and body."""

    def __init__(self, directory: Path | None) -> None:
        self._directory = directory

    @staticmethod
    def key(
        method: str,
        url: str,
        params: Mapping[str, str] | None,
        data: Mapping[str, str] | None,
        json_body: Any | None = None,
    ) -> str:
        """Hash the request identity; headers and cookies are deliberately excluded."""
        query = urlencode(sorted((params or {}).items()))
        full_url = f"{url}?{query}" if query else url
        body = urlencode(sorted((data or {}).items()))
        identity = [method, full_url, body]
        if json_body is not None:
            identity.append(json.dumps(json_body, sort_keys=True))
        return hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()

    def load(self, key: str) -> dict[str, Any] | None:
        """Return the stored entry for ``key``, or None when absent or disabled."""
        if self._directory is None:
            return None
        path = self._directory / f"{key}.json"
        if not path.exists():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            entry["status"], entry["text"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return entry

    def discard(self, key: str) -> None:
        """Delete the entry for ``key`` if it exists."""
        if self._directory is not None:
            (self._directory / f"{key}.json").unlink(missing_ok=True)

    def store(self, key: str, entry: dict[str, Any]) -> None:
        """Atomically write ``entry`` for ``key`` (no-op when caching is disabled)."""
        if self._directory is None:
            return
        write_text_atomic(self._directory / f"{key}.json", json.dumps(entry, ensure_ascii=False))


class _RateLimiter:
    """Allow at most one network request per ``min_interval`` seconds."""

    def __init__(self, min_interval: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last_request: float | None = None

    def wait(self) -> None:
        """Sleep as long as needed, then record that a request is starting."""
        if self._last_request is not None:
            remaining = self._min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()


def _retry_after_seconds(response: requests.Response) -> float:
    """Read a numeric Retry-After header (capped), treating anything else as zero."""
    try:
        seconds = float(response.headers.get("Retry-After", "0"))
    except ValueError:
        return 0.0
    return min(max(0.0, seconds), MAX_RETRY_AFTER_SECONDS)


class HttpClient:
    """Cached, rate-limited, retrying HTTP client shared by all scrapers."""

    def __init__(
        self,
        *,
        cache_dir: Path | None = DEFAULT_CACHE_DIR,
        min_interval: float = 1.0,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        timeout: float = 30.0,
        session_factory: Callable[[], requests.Session] = requests.Session,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        offline: bool = False,
    ) -> None:
        """Configure caching (None disables it), pacing, retries and injectable seams.

        ``offline`` serves only from the cache: a miss raises ``FetchError`` without any request.
        """
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self._cache = _DiskCache(cache_dir)
        self._limiter = _RateLimiter(min_interval, clock, sleep)
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._timeout = timeout
        self._session_factory = session_factory
        self._sleep = sleep
        self._offline = offline
        self._default_session: requests.Session | None = None

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache: bool = True,
        validate: ResponseValidator | None = None,
    ) -> HttpResponse:
        """GET ``url`` using the client's shared cookie jar.

        ``validate`` may raise to reject a body; a rejected response is never cached.
        """
        return self._send(self._shared_session(), "GET", url, params, None, None, headers, cache, None, validate)

    def post(
        self,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        json_body: Any | None = None,
        headers: Mapping[str, str] | None = None,
        cache: bool = True,
        validate: ResponseValidator | None = None,
    ) -> HttpResponse:
        """POST form ``data`` or a JSON body to ``url`` using the client's shared cookie jar."""
        return self._send(
            self._shared_session(), "POST", url, None, data, json_body, headers, cache, None, validate
        )

    def session(self, setup: SessionSetup | None = None) -> "ClientSession":
        """Open a session with its own cookie jar; ``setup`` runs before its first cache miss."""
        return ClientSession(self, self._new_session(), setup)

    def close(self) -> None:
        """Close the client's shared session, if one was opened."""
        if self._default_session is not None:
            self._default_session.close()
            self._default_session = None

    def _new_session(self) -> requests.Session:
        """Create a requests session carrying the scraper User-Agent."""
        http_session = self._session_factory()
        http_session.headers["User-Agent"] = DEFAULT_USER_AGENT
        return http_session

    def _shared_session(self) -> requests.Session:
        """Return the client's own session, creating it on first use."""
        if self._default_session is None:
            self._default_session = self._new_session()
        return self._default_session

    def _send(
        self,
        http_session: requests.Session,
        method: str,
        url: str,
        params: Mapping[str, str] | None,
        data: Mapping[str, str] | None,
        json_body: Any | None,
        headers: Mapping[str, str] | None,
        use_cache: bool,
        before_miss: Callable[[], None] | None,
        validate: ResponseValidator | None,
    ) -> HttpResponse:
        """Serve from cache when possible, otherwise fetch with pacing and retries."""
        key = _DiskCache.key(method, url, params, data, json_body)
        entry = self._cache.load(key) if use_cache else None
        if entry is not None:
            cached = HttpResponse(url, entry["status"], entry["text"], from_cache=True)
            if self._is_valid(cached, validate):
                return cached
            if not self._offline:
                self._cache.discard(key)
        if self._offline:
            raise FetchError(url, None, "not in cache (offline)")
        if before_miss is not None:
            before_miss()
        response = self._fetch_with_retries(http_session, method, url, params, data, json_body, headers)
        result = HttpResponse(url, response.status_code, response.text, from_cache=False)
        if validate is not None:
            validate(result)
        if use_cache:
            self._cache.store(key, {"status": result.status, "text": result.text})
        return result

    @staticmethod
    def _is_valid(response: HttpResponse, validate: ResponseValidator | None) -> bool:
        """Return whether ``validate`` (if any) accepts a cached response."""
        if validate is None:
            return True
        try:
            validate(response)
        except ValueError:
            return False
        return True

    def _fetch_with_retries(
        self,
        http_session: requests.Session,
        method: str,
        url: str,
        params: Mapping[str, str] | None,
        data: Mapping[str, str] | None,
        json_body: Any | None,
        headers: Mapping[str, str] | None,
    ) -> requests.Response:
        """Return a 2xx response, retrying transient failures with exponential backoff."""
        for attempt in range(self._max_retries + 1):
            self._limiter.wait()
            retry_after = 0.0
            try:
                response = http_session.request(
                    method, url, params=params, data=data, json=json_body, headers=headers, timeout=self._timeout
                )
            except (requests.ConnectionError, requests.Timeout) as error:
                failure = FetchError(url, None, f"network error: {error}")
            else:
                if 200 <= response.status_code < 300:
                    return response
                failure = FetchError(url, response.status_code, f"HTTP {response.status_code}")
                if response.status_code not in RETRY_STATUSES:
                    raise failure
                retry_after = _retry_after_seconds(response)
            if attempt == self._max_retries:
                raise failure
            self._sleep(max(retry_after, self._backoff_base * 2**attempt))
        raise AssertionError("unreachable")  # pragma: no cover


class ClientSession:
    """A session with its own cookies that shares the client's cache and rate limiter."""

    def __init__(self, client: HttpClient, http_session: requests.Session, setup: SessionSetup | None) -> None:
        self._client = client
        self._http_session = http_session
        self._setup = setup
        self._in_setup = False

    def __enter__(self) -> "ClientSession":
        """Return the session itself."""
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the underlying requests session."""
        self._http_session.close()

    def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache: bool = True,
        validate: ResponseValidator | None = None,
    ) -> HttpResponse:
        """GET ``url`` within this session's cookie jar."""
        return self._client._send(
            self._http_session, "GET", url, params, None, None, headers, cache and not self._in_setup, self._run_setup, validate
        )

    def post(
        self,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        cache: bool = True,
        validate: ResponseValidator | None = None,
    ) -> HttpResponse:
        """POST form ``data`` within this session's cookie jar."""
        return self._client._send(
            self._http_session, "POST", url, None, data, None, headers, cache and not self._in_setup, self._run_setup, validate
        )

    def _run_setup(self) -> None:
        """Run the setup callback once, uncached, just before the first network request."""
        if self._setup is None or self._in_setup:
            return
        self._in_setup = True
        try:
            self._setup(self)
            self._setup = None
        finally:
            self._in_setup = False
