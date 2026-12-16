import json
from pathlib import Path

import pytest
import requests

from tests.conftest import FakeClock, FakeSession, make_response
from unf_scrapers.http_client import FetchError, HttpClient, HttpResponse, _DiskCache

URL = "https://example.test/data"


def build_client(
    session: FakeSession | list[FakeSession],
    clock: FakeClock,
    cache_dir: Path | None = None,
    **kwargs: float,
) -> HttpClient:
    sessions = iter(session if isinstance(session, list) else [session])
    reuse = None if isinstance(session, list) else session
    return HttpClient(
        cache_dir=cache_dir,
        session_factory=lambda: reuse if reuse is not None else next(sessions),
        clock=clock.monotonic,
        sleep=clock.sleep,
        **kwargs,
    )


def ok(text: str = "body") -> list:
    return [make_response(200, text)]


def test_second_get_uses_cache(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok('{"a": 1}')})
    client = build_client(session, clock, tmp_path)
    first = client.get(URL)
    second = client.get(URL)
    assert not first.from_cache and second.from_cache
    assert second.json() == {"a": 1}
    assert len(session.calls) == 1


def test_new_client_reads_cache_offline(tmp_path: Path, clock: FakeClock) -> None:
    build_client(FakeSession({("GET", URL): ok()}), clock, tmp_path).get(URL)
    offline = build_client(FakeSession(strict=True), clock, tmp_path)
    assert offline.get(URL).text == "body"


def test_get_and_post_keys_differ(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok("get"), ("POST", URL): ok("post")})
    client = build_client(session, clock, tmp_path, min_interval=0)
    assert client.get(URL).text == "get"
    assert client.post(URL).text == "post"
    assert client.get(URL).text == "get"


def test_param_order_irrelevant(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok()})
    client = build_client(session, clock, tmp_path)
    client.get(URL, params={"a": "1", "b": "2"})
    assert client.get(URL, params={"b": "2", "a": "1"}).from_cache
    assert not client.get(URL, params={"a": "1", "b": "3"}).from_cache


def test_different_post_bodies_differ(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("POST", URL): ok()})
    client = build_client(session, clock, tmp_path, min_interval=0)
    client.post(URL, data={"x": "1"})
    assert client.post(URL, data={"x": "1"}).from_cache
    assert not client.post(URL, data={"x": "2"}).from_cache


def test_rate_limit_between_network_requests_only(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok()})
    client = build_client(session, clock, tmp_path)
    client.get(URL, params={"n": "1"})
    client.get(URL, params={"n": "1"})
    assert clock.sleeps == []
    client.get(URL, params={"n": "2"})
    assert clock.sleeps == [pytest.approx(1.0)]


def test_retries_with_exponential_backoff(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [make_response(503), make_response(503), make_response(200, "ok")]})
    client = build_client(session, clock, min_interval=0)
    assert client.get(URL).text == "ok"
    assert clock.sleeps == [1.0, 2.0]


def test_repeated_failure_raises_fetch_error(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [make_response(503)]})
    client = build_client(session, clock, min_interval=0)
    with pytest.raises(FetchError) as error:
        client.get(URL)
    assert error.value.status == 503
    assert len(session.calls) == 4


def test_404_not_retried_or_cached(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [make_response(404)]})
    client = build_client(session, clock, tmp_path)
    for _ in range(2):
        with pytest.raises(FetchError) as error:
            client.get(URL)
        assert error.value.status == 404
    assert len(session.calls) == 2
    assert list(tmp_path.glob("*.json")) == []


def test_connection_error_is_retried(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [requests.ConnectionError("boom"), make_response(200, "ok")]})
    client = build_client(session, clock, min_interval=0)
    assert client.get(URL).text == "ok"
    assert clock.sleeps == [1.0]


def test_connection_error_exhausted_has_no_status(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [requests.Timeout("slow")]})
    client = build_client(session, clock, min_interval=0, max_retries=1)
    with pytest.raises(FetchError) as error:
        client.get(URL)
    assert error.value.status is None


def test_retry_after_is_honored(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [make_response(429, headers={"Retry-After": "7"}), make_response(200)]})
    client = build_client(session, clock, min_interval=0)
    client.get(URL)
    assert clock.sleeps == [7.0]


def test_sessions_are_fresh_and_setup_runs_once_on_first_miss(tmp_path: Path, clock: FakeClock) -> None:
    first = FakeSession({("GET", URL): ok(), ("GET", "https://example.test/login"): ok()})
    second = FakeSession({("GET", URL): ok()})
    client = build_client([first, second], clock, tmp_path, min_interval=0)
    setups: list[int] = []

    def setup(session) -> None:
        setups.append(1)
        session.get("https://example.test/login")

    with client.session(setup) as session:
        assert setups == []
        session.get(URL, params={"n": "1"})
        session.get(URL, params={"n": "2"})
    assert setups == [1]
    assert [call["url"] for call in first.calls] == ["https://example.test/login", URL, URL]
    assert second.calls == []


def test_setup_skipped_when_everything_cached(tmp_path: Path, clock: FakeClock) -> None:
    build_client(FakeSession({("GET", URL): ok()}), clock, tmp_path).get(URL)
    setups: list[int] = []
    with build_client(FakeSession(strict=True), clock, tmp_path).session(lambda s: setups.append(1)) as session:
        assert session.get(URL).from_cache
    assert setups == []


def test_session_has_own_cookie_jar_and_closes(clock: FakeClock) -> None:
    shared, own = FakeSession({("GET", URL): ok()}), FakeSession({("GET", URL): ok()})
    closed: list[FakeSession] = []
    for fake in (shared, own):
        fake.close = lambda fake=fake: closed.append(fake)  # type: ignore[method-assign]
    client = build_client([shared, own], clock, min_interval=0)
    client.get(URL)
    with client.session() as session:
        session.get(URL)
        assert closed == []
    assert shared.cookies is not own.cookies
    assert len(shared.calls) == 1 and len(own.calls) == 1
    assert closed == [own]


def test_setup_failure_is_retried_on_next_request(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok()})
    client = build_client(session, clock, min_interval=0)
    attempts: list[int] = []

    def setup(_: object) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("login failed")

    with client.session(setup) as client_session:
        with pytest.raises(RuntimeError):
            client_session.get(URL)
        client_session.get(URL)
        client_session.get(URL, params={"n": "2"})
    assert attempts == [1, 1]


def reject(response: HttpResponse) -> None:
    raise ValueError("rejected")


def test_rejected_response_is_not_cached(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok()})
    client = build_client(session, clock, tmp_path, min_interval=0)
    for _ in range(2):
        with pytest.raises(ValueError):
            client.get(URL, validate=reject)
    assert len(session.calls) == 2
    assert list(tmp_path.glob("*.json")) == []


def test_corrupt_cache_file_is_a_miss(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok()})
    build_client(session, clock, tmp_path).get(URL)
    (entry,) = tmp_path.glob("*.json")
    entry.write_text("{not json", encoding="utf-8")
    assert not build_client(session, clock, tmp_path, min_interval=0).get(URL).from_cache
    assert len(session.calls) == 2


def test_retry_after_is_capped(clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): [make_response(429, headers={"Retry-After": "9999"}), make_response(200)]})
    build_client(session, clock, min_interval=0).get(URL)
    assert clock.sleeps == [60.0]


def test_negative_max_retries_rejected(clock: FakeClock) -> None:
    with pytest.raises(ValueError):
        build_client(FakeSession(), clock, max_retries=-1)


def test_cache_disabled_writes_nothing(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("GET", URL): ok()})
    client = build_client(session, clock, None, min_interval=0)
    client.get(URL)
    client.get(URL)
    assert len(session.calls) == 2
    assert list(tmp_path.iterdir()) == []


def test_poisoned_cache_entry_is_refetched_and_replaced(tmp_path: Path) -> None:
    url = "https://example.test/search"

    def reject_null_data(response: HttpResponse) -> None:
        if response.json()["data"] is None:
            raise ValueError("no data")

    poisoned = FakeSession({("GET", url): [make_response(200, '{"data": null}')]})
    with pytest.raises(ValueError):
        HttpClient(cache_dir=tmp_path, min_interval=0, session_factory=lambda: poisoned).get(url, validate=reject_null_data)
    key = _DiskCache.key("GET", url, None, None)
    (tmp_path / f"{key}.json").write_text('{"status": 200, "text": "{\\"data\\": null}"}', encoding="utf-8")

    good = FakeSession({("GET", url): [make_response(200, '{"data": []}')]})
    response = HttpClient(cache_dir=tmp_path, min_interval=0, session_factory=lambda: good).get(url, validate=reject_null_data)
    assert response.from_cache is False
    assert len(good.calls) == 1
    assert json.loads((tmp_path / f"{key}.json").read_text(encoding="utf-8"))["text"] == '{"data": []}'


def test_json_body_key_ignores_dict_order_and_differs_by_body() -> None:
    first = _DiskCache.key("POST", URL, None, None, {"a": 1, "b": 2})
    assert first == _DiskCache.key("POST", URL, None, None, {"b": 2, "a": 1})
    assert first != _DiskCache.key("POST", URL, None, None, {"a": 1, "b": 3})
    assert first != _DiskCache.key("POST", URL, None, None)


def test_key_without_json_body_matches_the_original_formula() -> None:
    import hashlib

    expected = hashlib.sha256(json.dumps(["POST", URL, "a=1"]).encode("utf-8")).hexdigest()
    assert _DiskCache.key("POST", URL, None, {"a": "1"}) == expected


def test_post_sends_and_caches_json_body(tmp_path: Path, clock: FakeClock) -> None:
    session = FakeSession({("POST", URL): ok('{"ok": true}')})
    client = build_client(session, clock, tmp_path)
    client.post(URL, json_body={"q": 1})
    assert session.calls[0]["json"] == {"q": 1}
    assert client.post(URL, json_body={"q": 1}).from_cache
    assert not client.post(URL, json_body={"q": 2}).from_cache


def test_offline_serves_cache_hit_and_refuses_miss_without_touching_network(tmp_path: Path, clock: FakeClock) -> None:
    online = build_client(FakeSession({("GET", URL): ok("cached")}), clock, tmp_path)
    online.get(URL)
    strict = FakeSession(strict=True)
    offline = HttpClient(cache_dir=tmp_path, session_factory=lambda: strict, clock=clock.monotonic, sleep=clock.sleep, offline=True)
    assert offline.get(URL).text == "cached"
    with pytest.raises(FetchError) as caught:
        offline.get(f"{URL}/other")
    assert caught.value.status is None and "offline" in caught.value.message
    assert strict.calls == [] and clock.sleeps == []


def test_offline_keeps_cache_entry_that_fails_validation(tmp_path: Path, clock: FakeClock) -> None:
    build_client(FakeSession({("GET", URL): ok("stale")}), clock, tmp_path).get(URL)
    strict = FakeSession(strict=True)
    offline = HttpClient(cache_dir=tmp_path, session_factory=lambda: strict, clock=clock.monotonic, sleep=clock.sleep, offline=True)

    def reject(response: HttpResponse) -> None:
        raise ValueError("rejected")

    with pytest.raises(FetchError):
        offline.get(URL, validate=reject)
    assert offline.get(URL).text == "stale"
