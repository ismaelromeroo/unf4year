import json
import logging
from pathlib import Path

import pytest

from tests.banner_fake import FIXTURES, BannerServer, load_sections
from tests.conftest import FakeClock, FakeSession, make_response
from unf_scrapers.banner_source import (
    SEARCH_RESULTS_URL,
    SECTION_PREREQS_URL,
    TERM_SEARCH_URL,
    TERMS_URL,
    Section,
    Term,
    clean_display_name,
    fetch_section_prerequisites,
    fetch_term_sections,
    fetch_terms,
    parse_section,
    recent_terms,
)
from unf_scrapers.http_client import HttpClient


def build_client(session_factory: object, cache_dir: Path | None = None) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        cache_dir=cache_dir, min_interval=0, session_factory=session_factory, clock=clock.monotonic, sleep=clock.sleep
    )


def raw_row(**overrides: object) -> dict[str, object]:
    row = load_sections("202480")["data"][0]
    return {**row, **overrides}


def test_fetch_terms_flags_view_only() -> None:
    terms = fetch_terms(build_client(BannerServer()))
    by_code = {term.code: term for term in terms}
    assert len(terms) == 14
    assert by_code["202710"] == Term("202710", "Spring 2027", False)
    assert by_code["202680"].view_only is True


def test_fetch_terms_rejects_empty_list(tmp_path: Path) -> None:
    session = FakeSession({("GET", TERMS_URL): [make_response(200, "[]")]})
    with pytest.raises(ValueError):
        fetch_terms(build_client(lambda: session, tmp_path))
    assert list(tmp_path.glob("*.json")) == []


def test_recent_terms_are_standard_newest_and_ascending() -> None:
    terms = fetch_terms(build_client(BannerServer()))
    recent = recent_terms(terms)
    assert [term.code for term in recent] == sorted(term.code for term in recent)
    assert len(recent) == 12
    assert (recent[0].code, recent[-1].code) == ("202350", "202710")
    assert "201652" not in {term.code for term in recent}
    assert [term.code for term in recent_terms(terms, 2)] == ["202680", "202710"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Franco, Jose A. (", "Franco, Jose A."),
        ("Burns, Samantha Sam) ", "Burns, Samantha"),
        ("Bui-Lally, Ngoc Thanh Tuyen Tuyen) ", "Bui-Lally, Ngoc Thanh Tuyen"),
        ("Doe, Jane (Janie)", "Doe, Jane"),
        ("  Example,   Ada L. ", "Example, Ada L."),
        ("Example, Ada L.", "Example, Ada L."),
    ],
)
def test_clean_display_name(raw: str, expected: str) -> None:
    assert clean_display_name(raw) == expected


def test_parse_section_maps_fields() -> None:
    section = parse_section(raw_row())
    assert section == Section("202480", "10001", "MAA 4211", ("Example, Ada L.",), 20, 30, "FTF")


def test_parse_section_keeps_lab_suffix_letter() -> None:
    assert parse_section(raw_row(subjectCourse="CHM2045L")).course_code == "CHM 2045L"


def test_parse_section_primary_first_deduped_and_cleaned() -> None:
    faculty = [
        {"displayName": "Burns, Samantha Sam) ", "primaryIndicator": False},
        {"displayName": "Example, Ada L.", "primaryIndicator": True},
        {"displayName": "Burns, Samantha (", "primaryIndicator": False},
    ]
    assert parse_section(raw_row(faculty=faculty)).instructors == ("Example, Ada L.", "Burns, Samantha")


def test_parse_section_without_faculty() -> None:
    assert parse_section(raw_row(faculty=[])).instructors == ()


def test_parse_section_bad_code_raises() -> None:
    with pytest.raises(ValueError):
        parse_section(raw_row(subjectCourse="X1"))


def test_paging_and_single_term_setup_before_first_get() -> None:
    server = BannerServer()
    sections = fetch_term_sections(build_client(server), "202480", page_size=2)
    assert [section.crn for section in sections] == ["10001", "10002", "10003", "10004"]
    assert [call["params"]["pageOffset"] for call in server.urls("GET", SEARCH_RESULTS_URL)] == ["0", "2"]
    assert [call["data"] for call in server.urls("POST", TERM_SEARCH_URL)] == [{"term": "202480"}]
    assert [method for method, url, _ in server.log[:2]] == ["POST", "GET"]
    assert len(server.sessions) == 1


def test_each_term_gets_its_own_session() -> None:
    server = BannerServer()
    client = build_client(server)
    first = fetch_term_sections(client, "202480")
    second = fetch_term_sections(client, "202510")
    assert {s.term for s in first} == {"202480"}
    assert {s.term for s in second} == {"202510"}
    assert len(server.sessions) == 2
    assert [call["data"]["term"] for call in server.urls("POST", TERM_SEARCH_URL)] == ["202480", "202510"]


def test_null_data_raises_and_is_not_cached(tmp_path: Path) -> None:
    session = FakeSession({("GET", SEARCH_RESULTS_URL): [make_response(200, json.dumps({"success": True, "totalCount": 0, "data": None}))],
                           ("POST", TERM_SEARCH_URL): [make_response(200, "{}")]})
    with pytest.raises(ValueError):
        fetch_term_sections(build_client(lambda: session, tmp_path), "202480")
    assert [p.name for p in tmp_path.glob("*.json")] == []


def test_row_from_another_term_raises() -> None:
    page = load_sections("202480")
    page["data"][1]["term"] = "202510"
    with pytest.raises(ValueError):
        fetch_term_sections(build_client(BannerServer({"202480": page})), "202480")


def test_empty_term_returns_no_sections() -> None:
    server = BannerServer({"202510": {"success": True, "totalCount": 0, "data": []}})
    assert fetch_term_sections(build_client(server), "202510") == []


def test_rerun_is_served_from_cache_without_setup(tmp_path: Path) -> None:
    first = fetch_term_sections(build_client(BannerServer(), tmp_path), "202480", page_size=2)
    strict = FakeSession(strict=True)
    second = fetch_term_sections(build_client(lambda: strict, tmp_path), "202480", page_size=2)
    assert first == second
    assert strict.calls == []


def test_bad_row_skipped_and_duplicate_crn_removed(caplog: pytest.LogCaptureFixture) -> None:
    page = load_sections("202480")
    page["data"].append(raw_row(courseReferenceNumber="19999", subjectCourse="oops"))
    page["data"].append(dict(page["data"][0]))
    with caplog.at_level(logging.WARNING):
        sections = fetch_term_sections(build_client(BannerServer({"202480": page})), "202480")
    assert [section.crn for section in sections] == ["10001", "10002", "10003", "10004"]
    assert any("19999" in record.getMessage() for record in caplog.records)


def test_section_prerequisites_returns_html_and_is_cached(tmp_path: Path) -> None:
    server = BannerServer()
    html = fetch_section_prerequisites(build_client(server, tmp_path), "202480", "10001")
    assert html == (FIXTURES / "section_prereqs.html").read_text(encoding="utf-8")
    assert server.urls("POST", SECTION_PREREQS_URL)[0]["data"] == {"term": "202480", "courseReferenceNumber": "10001"}
    strict = FakeSession(strict=True)
    assert fetch_section_prerequisites(build_client(lambda: strict, tmp_path), "202480", "10001") == html
