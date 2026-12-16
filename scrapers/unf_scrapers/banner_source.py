"""Read UNF's Banner 9 self-service registration: terms, section search, section prerequisites."""

import logging
import re
from dataclasses import dataclass
from typing import Any

from unf_scrapers import course_code
from unf_scrapers.http_client import ClientSession, HttpClient, HttpResponse

BANNER_BASE_URL = "https://banregister.unf.edu/StudentRegistrationSsb/ssb"
TERMS_URL = f"{BANNER_BASE_URL}/classSearch/getTerms"
TERM_SEARCH_URL = f"{BANNER_BASE_URL}/term/search?mode=search"
SEARCH_RESULTS_URL = f"{BANNER_BASE_URL}/searchResults/searchResults"
SECTION_PREREQS_URL = f"{BANNER_BASE_URL}/searchResults/getSectionPrerequisites"
PAGE_SIZE = 500
TERMS_PAGE_SIZE = 200

SEASONS = {"10": "spring", "50": "summer", "80": "fall"}
TERM_CODE_RE = re.compile(rf"^\d{{4}}({'|'.join(SEASONS)})$")
VIEW_ONLY_SUFFIX = " (View Only)"
PREFERRED_NAME_TAIL_RE = re.compile(r"\s*(?:\([^()]*\)?|[^\s()]*\))$")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Term:
    """One Banner term; ``view_only`` terms are finished, so their enrollment is final."""

    code: str
    description: str
    view_only: bool


@dataclass(frozen=True)
class Section:
    """One class section in a term; ``instructors`` lists the primary instructor first."""

    term: str
    crn: str
    course_code: str
    instructors: tuple[str, ...]
    enrollment: int
    capacity: int
    instructional_method: str


def require_term_list(response: HttpResponse) -> None:
    """Reject a terms response that is not a non-empty JSON list (so it is never cached)."""
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise ValueError("Terms response is not a non-empty list")


def fetch_terms(client: HttpClient) -> list[Term]:
    """Fetch every Banner term, newest first as served."""
    response = client.get(
        TERMS_URL,
        params={"searchTerm": "", "offset": "1", "max": str(TERMS_PAGE_SIZE)},
        validate=require_term_list,
    )
    return [
        Term(raw["code"], raw["description"], raw["description"].endswith(VIEW_ONLY_SUFFIX))
        for raw in response.json()
    ]


def recent_terms(terms: list[Term], count: int = 12) -> list[Term]:
    """Return the newest ``count`` standard (spring/summer/fall) terms in ascending order."""
    standard = sorted((term for term in terms if TERM_CODE_RE.match(term.code)), key=lambda term: term.code)
    return standard[-count:]


def clean_display_name(raw: str) -> str:
    """Tidy a Banner instructor name, dropping the mangled preferred-name fragment at its end.

    ``"Doe, Jane A. ("`` becomes ``"Doe, Jane A."`` and ``"Roe, Richard Rick) "``
    becomes ``"Roe, Richard"``.
    """
    name = " ".join(raw.split())
    return PREFERRED_NAME_TAIL_RE.sub("", name)


def parse_instructors(faculty: list[dict[str, Any]]) -> tuple[str, ...]:
    """Return cleaned, de-duplicated instructor names with the primary instructor first."""
    ordered = sorted(faculty, key=lambda member: not member.get("primaryIndicator"))
    names = (clean_display_name(member["displayName"]) for member in ordered)
    return tuple(dict.fromkeys(name for name in names if name))


def parse_section(raw: dict[str, Any]) -> Section:
    """Map one raw search row to a ``Section``; raises when the row is invalid."""
    return Section(
        term=raw["term"],
        crn=raw["courseReferenceNumber"],
        course_code=course_code.normalize(raw["subjectCourse"]),
        instructors=parse_instructors(raw.get("faculty") or []),
        enrollment=int(raw["enrollment"]),
        capacity=int(raw["maximumEnrollment"]),
        instructional_method=raw.get("instructionalMethod") or "",
    )


def require_term_rows(term: str, response: HttpResponse) -> None:
    """Reject a search page that is unsuccessful, has no row list, or holds another term's rows.

    ``data: null`` means Banner had no term in the session; it must never be cached.
    """
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise ValueError(f"Search for {term} was not successful")
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise ValueError(f"Search for {term} returned no data list (term not set in session?)")
    if not isinstance(payload.get("totalCount"), int):
        raise ValueError(f"Search for {term} has no totalCount")
    if any(not isinstance(row, dict) or row.get("term") != term for row in rows):
        raise ValueError(f"Search for {term} returned rows from another term")


def select_term(term: str, session: ClientSession) -> None:
    """Set ``term`` as the session's current term (Banner keeps it in the cookie session)."""
    session.post(TERM_SEARCH_URL, data={"term": term})


def fetch_term_sections(client: HttpClient, term: str, page_size: int = PAGE_SIZE) -> list[Section]:
    """Fetch every section of ``term`` in a fresh cookie session, skipping bad or duplicate rows.

    Responses are cached forever, so an unfinished term stays stale until ``scrapers/.cache`` is cleared.
    """
    sections: dict[str, Section] = {}
    total = 0
    offset = 0
    with client.session(lambda session: select_term(term, session)) as session:
        while True:
            response = session.get(
                SEARCH_RESULTS_URL,
                params={
                    "txt_term": term,
                    "txt_subject": "",
                    "pageOffset": str(offset),
                    "pageMaxSize": str(page_size),
                    "sortColumn": "subjectDescription",
                    "sortDirection": "asc",
                },
                validate=lambda page: require_term_rows(term, page),
            )
            payload = response.json()
            total = payload["totalCount"]
            for raw in payload["data"]:
                try:
                    section = parse_section(raw)
                except (KeyError, ValueError, TypeError, AttributeError) as error:
                    crn = raw.get("courseReferenceNumber") if isinstance(raw, dict) else None
                    logger.warning("Skipping %s CRN %s: %s", term, crn, error)
                    continue
                sections.setdefault(section.crn, section)
            offset += page_size
            if offset >= total:
                break
    if len(sections) != total:
        logger.warning("Term %s: kept %d sections but Banner reports %d", term, len(sections), total)
    return list(sections.values())


def fetch_section_prerequisites(client: HttpClient, term: str, crn: str) -> str:
    """Return the raw prerequisites HTML for one section (works without a term session)."""
    response = client.post(SECTION_PREREQS_URL, data={"term": term, "courseReferenceNumber": crn})
    return response.text
