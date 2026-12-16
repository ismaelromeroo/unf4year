import gzip
import json
import logging
from pathlib import Path

import pytest

from tests.conftest import FakeClock, FakeSession, make_response
from unf_scrapers import catalog_source
from unf_scrapers.catalog_source import (
    CATALOG_COURSES_URL,
    Course,
    clean_description,
    fetch_courses,
    fetch_raw_courses,
    main,
    map_course,
    parse_credits,
    split_title,
)
from unf_scrapers.http_client import HttpClient

FIXTURES = Path(__file__).parent / "fixtures" / "catalog"
SLICE_TEXT = (FIXTURES / "courses_slice.json").read_text(encoding="utf-8")


def build_client(session: FakeSession, cache_dir: Path | None) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        cache_dir=cache_dir, min_interval=0, session_factory=lambda: session, clock=clock.monotonic, sleep=clock.sleep
    )


def serve(text: str) -> FakeSession:
    return FakeSession({("GET", CATALOG_COURSES_URL): [make_response(200, text)]})


@pytest.mark.parametrize(
    ("text", "expected"),
    [("3", (3, None)), ("0", (0, None)), ("v. 1-3", (1, 3)), ("v. 0-1", (0, 1)), (" 4 ", (4, None)), ("3-3", (3, None)), ("v. 2-2", (2, None))],
)
def test_parse_credits(text: str, expected: tuple[int, int | None]) -> None:
    assert parse_credits(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "v."])
def test_parse_credits_invalid(text: str) -> None:
    with pytest.raises(ValueError):
        parse_credits(text)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(GM) Calculus I", ("Calculus I", ("GM",))),
        (" (FC) Aztecs/Incas/Mayas", ("Aztecs/Incas/Mayas", ("FC",))),
        ("(GW)Professional Communication", ("Professional Communication", ("GW",))),
        ("(CD) - The Global Economy", ("The Global Economy", ("CD",))),
        ("(GM) (H) Honors Calculus", ("Honors Calculus", ("GM", "H"))),
        ("(GM) (GM) Twice", ("Twice", ("GM",))),
        ("Exp: Business Communication", ("Exp: Business Communication", ())),
        ("Foundations of  Behavior\u202fLab\xa0A &amp; B", ("Foundations of Behavior Lab A & B", ())),
    ],
)
def test_split_title(raw: str, expected: tuple[str, tuple[str, ...]]) -> None:
    assert split_title(raw) == expected


def test_clean_description() -> None:
    raw = "<i>Prerequisite:&#160;</i> MAC 1147.\r\n<BR><i>Description:&#160;</i>Limits\u202fand  more. \n<BR>\n<BR>Last"
    assert clean_description(raw) == "Prerequisite: MAC 1147.\nDescription: Limits and more.\nLast"


def test_map_course_rejects_unknown_level() -> None:
    raw = {"subjectCode": "MAC", "number": "2311", "levelCode": "XX"}
    with pytest.raises(ValueError):
        map_course(raw)


def test_to_json_omits_credits_max_when_absent() -> None:
    course = Course("MAC 2311", "MAC", "2311", "Calculus I", 4, None, "d", "Math", "Arts", "undergraduate", ("GM",))
    assert "creditsMax" not in course.to_json()
    assert course.to_json()["attributes"] == ["GM"]
    assert Course("A B", "A", "B", "t", 1, 3, "", "", "", "graduate", ()).to_json()["creditsMax"] == 3


def test_fetch_courses_on_slice(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    client = build_client(serve(SLICE_TEXT), tmp_path)
    with caplog.at_level(logging.WARNING):
        courses = fetch_courses(client)
    by_code = {course.code: course for course in courses}
    assert "NUR 49491" not in by_code
    assert any("NUR" in record.getMessage() and "49491" in record.getMessage() for record in caplog.records)
    assert len(courses) == 17
    assert [c.code for c in courses] == sorted(by_code, key=lambda code: tuple(code.split(" ")))

    calculus = by_code["MAC 2311"]
    assert (calculus.title, calculus.credits, calculus.credits_max, calculus.attributes) == ("Calculus I", 4, None, ("GM",))
    assert calculus.level == "undergraduate"
    assert by_code["ACG 2021"].title == "Principles of Financial Accounting"
    assert by_code["ACG 2021"].description.startswith("Prerequisite:")
    assert by_code["MAA 4211"].attributes == ("GM",)
    assert by_code["ENC 2240"].attributes == ("GW",)
    assert by_code["ECO 3701"].title == "The Global Economy"
    assert by_code["LAH 3424"].attributes == ("FC",)
    assert by_code["IDH 2406"].attributes == ("H",)
    assert by_code["CHM 2045L"].number == "2045L"
    assert by_code["MAC 1105C"].code == "MAC 1105C"
    assert (by_code["ACG 4901"].credits, by_code["ACG 4901"].credits_max) == (1, 3)
    assert (by_code["IDH 3924"].credits, by_code["IDH 3924"].credits_max) == (0, 1)
    assert by_code["CGS 1930"].credits == 0
    assert by_code["ACG 6005"].level == "graduate"
    assert by_code["EAB 3013C"].title == "Foundations of Experimental Analysis of Behavior Lab"
    assert by_code["INT 3411"].title == "Deaf Perspectives on Interpreting"
    assert not by_code["PHT 7777"].title.startswith("\xa0")
    assert by_code["ENC 3991"].title == "Exp: Business Communication"


def test_second_run_is_served_from_cache(tmp_path: Path) -> None:
    first = fetch_courses(build_client(serve(SLICE_TEXT), tmp_path))
    second = fetch_courses(build_client(FakeSession(strict=True), tmp_path))
    assert first == second


def test_duplicate_codes_keep_first(caplog: pytest.LogCaptureFixture) -> None:
    records = json.loads(SLICE_TEXT)
    duplicate = dict(next(r for r in records if r["subjectCode"] == "MAC" and r["number"] == "2311"), title="Other")
    client = build_client(serve(json.dumps(records + [duplicate])), None)
    with caplog.at_level(logging.WARNING):
        courses = fetch_courses(client)
    assert next(c for c in courses if c.code == "MAC 2311").title == "Calculus I"
    assert any("Duplicate MAC 2311" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("text", ["[]", "{}", '"x"', "<html>oops</html>"])
def test_bad_payload_raises_and_is_not_cached(text: str, tmp_path: Path) -> None:
    session = serve(text)
    client = build_client(session, tmp_path)
    for _ in range(2):
        with pytest.raises(ValueError):
            fetch_courses(client)
    assert len(session.calls) == 2
    assert list(tmp_path.glob("*.json")) == []


def test_cached_bad_body_is_refetched(tmp_path: Path) -> None:
    build_client(serve("[]"), tmp_path).get(CATALOG_COURSES_URL, params={"year": "2026-2027"})
    session = serve(SLICE_TEXT)
    records = fetch_raw_courses(build_client(session, tmp_path))
    assert len(records) == 18
    assert len(session.calls) == 1
    assert fetch_raw_courses(build_client(FakeSession(strict=True), tmp_path)) == records


def test_cached_bad_body_with_bad_refetch_leaves_no_entry(tmp_path: Path) -> None:
    build_client(serve("[]"), tmp_path).get(CATALOG_COURSES_URL, params={"year": "2026-2027"})
    with pytest.raises(ValueError):
        fetch_raw_courses(build_client(serve("[]"), tmp_path))
    assert list(tmp_path.glob("*.json")) == []


def test_malformed_records_are_skipped(caplog: pytest.LogCaptureFixture) -> None:
    records = json.loads(SLICE_TEXT)
    good = len(records) - 1
    null_title = dict(records[0], title=None)
    null_credits = dict(records[1], creditHours=None)
    null_department = dict(records[2], departmentName=None)
    records += [null_title, null_credits, null_department, "junk", None, 5]
    with caplog.at_level(logging.WARNING):
        courses = fetch_courses(build_client(serve(json.dumps(records)), None))
    assert len(courses) == good
    assert sum("Skipping" in record.getMessage() for record in caplog.records) == 7


@pytest.mark.parametrize("raw", ["(GM)", "(GM) - "])
def test_split_title_empty_raises(raw: str) -> None:
    with pytest.raises(ValueError):
        split_title(raw)


def test_parse_credits_reversed_range_raises() -> None:
    with pytest.raises(ValueError):
        parse_credits("v. 3-1")


def test_full_snapshot_maps_every_record() -> None:
    text = gzip.decompress((FIXTURES / "courses_2026-2027.json.gz").read_bytes()).decode("utf-8")
    courses = fetch_courses(build_client(serve(text), None))
    assert len(courses) == 3507
    for course in courses:
        assert catalog_source.course_code.normalize(course.code) == course.code
        assert course.credits >= 0
        assert course.level in {"undergraduate", "graduate"}


def test_main_writes_keyed_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    session = serve(SLICE_TEXT)
    monkeypatch.setattr(catalog_source, "HttpClient", lambda: build_client(session, None))
    out = tmp_path / "out" / "courses.json"
    assert main(["--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert list(data) == sorted(data, key=lambda code: tuple(code.split(" ")))
    assert data["MAC 2311"]["title"] == "Calculus I"
    assert "creditsMax" not in data["MAC 2311"]
    assert "Mapped 17 courses, skipped 1" in capsys.readouterr().out
    assert len(session.calls) == 1
