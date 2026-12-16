"""One fake requests session that answers every host the dataset build talks to."""

from pathlib import Path
from typing import Any

import requests

from tests.banner_fake import BannerServer
from tests.conftest import FakeSession, make_response
from tests.rmp_fake import RmpFake
from unf_scrapers import banner_source, degree_requirements, rmp_source
from unf_scrapers.catalog_source import CATALOG_COURSES_URL

FIXTURES = Path(__file__).parent / "fixtures"
PROGRAMS_BASE = degree_requirements.PROGRAMS_INDEX_URL
ASTATS_URL = f"{PROGRAMS_BASE}ug/coas/COAS-BSASTA.html"
MINOR_URL = f"{PROGRAMS_BASE}ug/coas/MINORAMAT3.html"


def read_fixture(*parts: str) -> str:
    """Read a text fixture below ``tests/fixtures``."""
    return (FIXTURES.joinpath(*parts)).read_text(encoding="utf-8")


def happy_script() -> dict[tuple[str, str], list[requests.Response]]:
    """Scripted catalog and program responses that make a complete, valid build."""
    return {
        ("GET", CATALOG_COURSES_URL): [make_response(200, read_fixture("catalog", "courses_slice.json"))],
        ("GET", degree_requirements.PROGRAMS_INDEX_URL): [make_response(200, read_fixture("programs", "index_slice.html"))],
        ("GET", ASTATS_URL): [make_response(200, read_fixture("programs", "COAS-BSASTA.html"))],
        ("GET", MINOR_URL): [make_response(200, read_fixture("programs", "MINORAMAT3.html"))],
    }


class DatasetFake(requests.Session):
    """Routes Banner, RateMyProfessors and everything else to the matching fake."""

    def __init__(self, banner: BannerServer, rmp: RmpFake, scripted: FakeSession) -> None:
        super().__init__()
        self._banner = banner()
        self._rmp = rmp
        self._scripted = scripted

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        """Send the request to the fake that owns ``url``."""
        if url.startswith(banner_source.BANNER_BASE_URL):
            return self._banner.request(method, url, **kwargs)
        if url == rmp_source.GRAPHQL_URL:
            return self._rmp.request(method, url, **kwargs)
        return self._scripted.request(method, url, **kwargs)
