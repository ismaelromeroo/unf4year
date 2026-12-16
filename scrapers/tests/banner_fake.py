"""A fake Banner server: a cookie-session requests.Session serving saved fixtures."""

import json
from pathlib import Path
from typing import Any

import requests

from tests.conftest import make_response
from unf_scrapers import banner_source

FIXTURES = Path(__file__).parent / "fixtures" / "banner"


def load_sections(term: str) -> dict[str, Any]:
    """Load the saved search response for ``term``."""
    return json.loads((FIXTURES / f"sections_{term}.json").read_text(encoding="utf-8"))


class BannerFake(requests.Session):
    """Remembers the term from POST term/search as its cookie, like Banner's session."""

    def __init__(self, responses: dict[str, dict[str, Any]], log: list[tuple[str, str, dict[str, Any]]]) -> None:
        super().__init__()
        self.responses = responses
        self.log = log
        self.session_term: str | None = None

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Record the call and answer like Banner would."""
        self.log.append((method, url, kwargs))
        if url == banner_source.TERM_SEARCH_URL:
            self.session_term = kwargs["data"]["term"]
            return make_response(200, json.dumps({"fwdURL": "/ssb/classSearch/classSearch"}))
        if url == banner_source.SEARCH_RESULTS_URL:
            return make_response(200, json.dumps(self._search(kwargs["params"])))
        if url == banner_source.TERMS_URL:
            return make_response(200, (FIXTURES / "terms.json").read_text(encoding="utf-8"))
        if url == banner_source.SECTION_PREREQS_URL:
            return make_response(200, (FIXTURES / "section_prereqs.html").read_text(encoding="utf-8"))
        raise AssertionError(f"Unexpected request: {method} {url}")

    def _search(self, params: dict[str, str]) -> dict[str, Any]:
        """Answer a search: null data without a session term, empty on a term mismatch, else a page."""
        if self.session_term is None:
            return {"success": True, "totalCount": 0, "data": None}
        full = self.responses.get(params["txt_term"])
        if params["txt_term"] != self.session_term or full is None:
            return {"success": True, "totalCount": 0, "data": []}
        start = int(params["pageOffset"])
        return {**full, "data": full["data"][start : start + int(params["pageMaxSize"])]}


class BannerServer:
    """Hands out one fresh ``BannerFake`` per session and keeps the combined call log."""

    def __init__(self, responses: dict[str, dict[str, Any]] | None = None) -> None:
        self.responses = responses if responses is not None else {t: load_sections(t) for t in TERMS}
        self.log: list[tuple[str, str, dict[str, Any]]] = []
        self.sessions: list[BannerFake] = []

    def __call__(self) -> BannerFake:
        """Session factory: a new cookie jar each time."""
        session = BannerFake(self.responses, self.log)
        self.sessions.append(session)
        return session

    def urls(self, method: str, url: str) -> list[dict[str, Any]]:
        """Return the kwargs of every logged call to ``method`` ``url``."""
        return [kwargs for logged_method, logged_url, kwargs in self.log if (logged_method, logged_url) == (method, url)]


TERMS = ("202480", "202510", "202580", "202610")
