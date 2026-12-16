"""A fake RateMyProfessors GraphQL server serving saved fixtures."""

import json
from pathlib import Path
from typing import Any

import requests

from tests.conftest import make_response
from unf_scrapers import rmp_source
from unf_scrapers.rmp_source import normalize_name

FIXTURES = Path(__file__).parent / "fixtures" / "rmp"
UNF_SCHOOL_ID = "U2Nob29sLTEwMDE="


def load_fixture(name: str) -> Any:
    """Load a saved response."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class RmpFake(requests.Session):
    """Routes a GraphQL POST by its variables; failing last names answer with a GraphQL error body."""

    def __init__(self, failing_last_names: frozenset[str] = frozenset(), strict: bool = False) -> None:
        super().__init__()
        self.failing_last_names = failing_last_names
        self.strict = strict
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Record the call and answer like RMP would."""
        if self.strict:
            raise AssertionError(f"Unexpected network request: {method} {url}")
        assert (method, url) == ("POST", rmp_source.GRAPHQL_URL)
        assert kwargs["headers"] == rmp_source.AUTH_HEADERS
        self.calls.append(kwargs["json"])
        variables = kwargs["json"]["variables"]
        if "schoolID" not in variables["query"]:
            return make_response(200, json.dumps(load_fixture("schools.json")))
        last = normalize_name(variables["query"]["text"])
        if last in self.failing_last_names:
            return make_response(200, json.dumps({"errors": [{"message": "rate limited"}], "data": None}))
        return make_response(200, json.dumps(self._teachers(last, variables.get("after"))))

    @staticmethod
    def _teachers(last: str, after: str | None) -> dict[str, Any]:
        """Serve page ``after`` (cursor ``page-N``) of the fixture for ``last``; unknown names find nobody."""
        if last == "endless":
            cursor = f"c{int(after[1:]) + 1 if after else 0}"
            return {"data": {"newSearch": {"teachers": {"didFallback": False, "pageInfo": {"hasNextPage": True, "endCursor": cursor}, "edges": []}}}}
        path = FIXTURES / f"teachers_{last}.json"
        if not path.exists():
            return {"data": {"newSearch": {"teachers": {"didFallback": False, "pageInfo": {"hasNextPage": False, "endCursor": None}, "edges": []}}}}
        pages = load_fixture(path.name)
        return pages[int(after.split("-")[1]) if after else 0]
