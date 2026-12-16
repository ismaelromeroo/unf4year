import json
from pathlib import Path

import pytest
import requests
from bs4 import BeautifulSoup

from tests.conftest import FakeClock, FakeSession, make_response
from unf_scrapers import degree_requirements
from unf_scrapers.degree_requirements import (
    AllRule,
    CourseRef,
    Line,
    ProgramLink,
    SelectDirective,
    SelectRule,
    fetch_programs,
    flatten_lines,
    main,
    parse_course_line,
    parse_heading,
    parse_program_index,
    parse_program_page,
    parse_sections,
    parse_select_directive,
    require_program_index,
    require_program_page,
)
from unf_scrapers.http_client import HttpClient, HttpResponse

FIXTURES = Path(__file__).parent / "fixtures" / "programs"
BASE = "https://www.unf.edu/catalog/programs/ug"
LINKS = {
    "COAS-BSASTA": ProgramLink("COAS-BSASTA", f"{BASE}/coas/COAS-BSASTA.html", "major"),
    "MINORAMAT3": ProgramLink("MINORAMAT3", f"{BASE}/coas/MINORAMAT3.html", "minor"),
    "MINORCCISF": ProgramLink("MINORCCISF", f"{BASE}/ccec/MINORCCISF.html", "minor"),
    "CCEC-BSCCSC": ProgramLink("CCEC-BSCCSC", f"{BASE}/ccec/CCEC-BSCCSC.html", "major"),
}


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def parse_fixture(program_id: str) -> degree_requirements.Program:
    return parse_program_page(read_fixture(f"{program_id}.html"), LINKS[program_id])


def lines_of(html: str) -> list[Line]:
    section = BeautifulSoup(f'<section class="description">{html}</section>', "html.parser").section
    return flatten_lines(section)


def sections_of(html: str) -> tuple[list[degree_requirements.Section], list[str]]:
    return parse_sections(lines_of("<h3>Sec (6 credits)</h3>" + html))


def rules_of(html: str) -> list[dict]:
    sections, _ = sections_of(html)
    return [rule.to_json() for rule in sections[0].rules]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Major Requirements (19 credits)", ("Major Requirements", 19)),
        ("Minor: Mathematics (24-28 credits)", ("Minor: Mathematics", 24)),
        ("Prerequisites (1 Credit)", ("Prerequisites", 1)),
        ("Core (18 hours)", ("Core", 18)),
        ("Minor Required", ("Minor Required", None)),
        ("Informational Text", ("Informational Text", None)),
    ],
)
def test_parse_heading(text: str, expected: tuple[str, int | None]) -> None:
    assert parse_heading(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MAC2311 (GM) Calculus I (4 Credits)", [CourseRef("MAC 2311", 4)]),
        ("STA3163 (GM)Statistical Methods I (4 Credits)", [CourseRef("STA 3163", 4)]),
        ("PHY2048L Calculus Physics I Lab (1) must be taken", [CourseRef("PHY 2048L", 1)]),
        ("BSC1010C General Biology I", [CourseRef("BSC 1010C", None)]),
        (
            "MAD 4203 Combinatorics (3 credits) OR COT 4111 Computational Structures II (4 credits)",
            [CourseRef("MAD 4203", 3), CourseRef("COT 4111", 4)],
        ),
        ("FIN 3000-4000 Level", None),
        ("Prerequisite: MAC 1147", None),
        ("Note: COP2220 has a math prerequisite.", None),
    ],
)
def test_parse_course_line(text: str, expected: list[CourseRef] | None) -> None:
    assert parse_course_line(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT 5 COURSES FROM THE FOLLOWING:", SelectDirective(5, False, "SELECT 5 COURSES FROM THE FOLLOWING")),
        ("Select two of the following", SelectDirective(2, False, "Select two of the following")),
        ("Choose any 3 courses:", SelectDirective(3, False, "Choose any 3 courses")),
        ("SELECT 12 credit hours of the following:", SelectDirective(12, True, "SELECT 12 credit hours of the following")),
        ("SELECT 9 Credits of the following:", SelectDirective(9, True, "SELECT 9 Credits of the following")),
        ("SELECT 9 HOURS FROM THE FOLLOWING", SelectDirective(9, True, "SELECT 9 HOURS FROM THE FOLLOWING")),
        ("Select any 3000/4000 level free elective course", None),
        ("SELECT Any public speaking course", None),
        ("Required Courses:", None),
    ],
)
def test_parse_select_directive(text: str, expected: SelectDirective | None) -> None:
    assert parse_select_directive(text) == expected


def test_flatten_lines_splits_on_br_blocks_and_paragraphs() -> None:
    lines = lines_of(
        "<h3>H (3 credits)</h3>A<br/>B&#160;&#160;c<p>P1<br/><br/>P2</p>"
        '<div style="padding-left: 30px;">Indented</div>tail<ul><li>one</li><li>two</li></ul>'
    )
    assert lines == [
        Line("heading", "H (3 credits)"),
        Line("text", "A"),
        Line("text", "B c"),
        Line("text", "P1"),
        Line("break"),
        Line("text", "P2"),
        Line("break"),
        Line("text", "Indented", indented=True),
        Line("text", "tail"),
        Line("text", "one"),
        Line("text", "two"),
    ]


def test_flatten_lines_single_br_after_block_is_not_a_break() -> None:
    lines = lines_of('<div style="padding-left: 30px;">x</div>\n<br/>y')
    assert lines == [Line("text", "x", indented=True), Line("text", "y")]


def test_lone_or_line_becomes_select_one() -> None:
    assert rules_of("<p>MAC2311 Calc I (4 Credits)<br/>MAC 2233 Calc B (3 credits) OR MAC 2234 Calc C (3 credits)</p>") == [
        {"type": "all", "courses": ["MAC 2311"]},
        {"type": "select", "count": 1, "courses": ["MAC 2233", "MAC 2234"], "label": "MAC 2233 or MAC 2234"},
    ]


def test_credit_select_converts_when_credits_are_uniform() -> None:
    html = "SELECT 6 credit hours of the following:<br/>ART 3000 A (3)<br/>ART 3001 B (3)<br/>ART 3000 A (3)"
    assert rules_of(html) == [
        {
            "type": "select",
            "count": 2,
            "courses": ["ART 3000", "ART 3001"],
            "label": "SELECT 6 credit hours of the following",
        }
    ]


@pytest.mark.parametrize(
    "courses",
    ["ART 3000 A (3)<br/>ART 3001 B (4)", "ART 3000 A (4)<br/>ART 3001 B (4)", "ART 3000 A<br/>ART 3001 B"],
)
def test_credit_select_that_does_not_convert_becomes_a_note(courses: str) -> None:
    sections, notes = sections_of(f"SELECT 6 credit hours of the following:<br/>{courses}")
    assert sections[0].rules == ()
    assert notes == ["Sec: SELECT 6 credit hours of the following ART 3000, ART 3001"]


def test_select_larger_than_its_course_list_becomes_a_note() -> None:
    sections, notes = sections_of("SELECT 4 ELECTIVE COURSES<br/>ART 3000 A (3)")
    assert sections[0].rules == ()
    assert notes == ["Sec: SELECT 4 ELECTIVE COURSES ART 3000"]


def test_non_requirement_course_lists_are_ignored() -> None:
    html = (
        "<p>MAC2311 Calc (4)</p><p>Courses that cannot be used include:<br/>BSC1005 Bio (3)<br/>PHY2053 Phys (3)</p>"
        "<p>COP2220 Prog (3)</p>"
    )
    assert rules_of(html) == [
        {"type": "all", "courses": ["MAC 2311"]},
        {"type": "all", "courses": ["COP 2220"]},
    ]


def test_range_and_uppercase_lines_become_notes_without_ending_the_group() -> None:
    sections, notes = sections_of("MAC2311 Calc (4)<br/>FIN 3000-4000 Level<br/>ELECTIVES 8 HRS (3000/4000 LEVEL)<br/>COP2220 P (3)")
    assert sections[0].rules == (AllRule(("MAC 2311",)), AllRule(("COP 2220",)))
    assert notes == ["Sec: FIN 3000-4000 Level", "Sec: ELECTIVES 8 HRS (3000/4000 LEVEL)"]


def test_select_with_courses_ends_at_paragraph_break() -> None:
    sections, _ = sections_of("<p>Select one of:<br/>MAC 2311 A<br/>MAC 2312 B</p><p>COP 2220 P</p>")
    assert sections[0].rules == (
        SelectRule(1, ("MAC 2311", "MAC 2312"), "Select one of"),
        AllRule(("COP 2220",)),
    )


def test_minor_required_heading_is_a_note_not_a_section() -> None:
    sections, notes = parse_sections(lines_of("<h3>Minor Required</h3><p>Pick a minor.</p><h3>Core (3 credits)</h3>COP2220 P"))
    assert [section.name for section in sections] == ["Core"]
    assert notes == ["A minor is required. Pick a minor."]


def test_sections_without_rules_or_credits_are_dropped() -> None:
    sections, _ = parse_sections(lines_of("<h3>Info</h3><p>Text</p><h3>Free (8 credits)</h3><p>Any course</p>"))
    assert [(section.name, section.credits, section.rules) for section in sections] == [("Free", 8, ())]


@pytest.mark.parametrize("program_id", ["COAS-BSASTA", "MINORAMAT3", "MINORCCISF", "CCEC-BSCCSC"])
def test_program_matches_hand_checked_catalog(program_id: str) -> None:
    expected = json.loads(read_fixture(f"expected/{program_id}.json"))
    program = parse_fixture(program_id)
    assert program.to_json() == expected


def test_statistics_names_and_notes() -> None:
    assert parse_fixture("COAS-BSASTA").name == "Statistics, BS"
    assert parse_fixture("MINORAMAT3").name == "Mathematics, Minor"
    assert any(note.startswith("A minor is required. Bachelor of Science students") for note in parse_fixture("COAS-BSASTA").notes)


def test_concentration_goes_into_the_name() -> None:
    html = read_fixture("COAS-BSASTA.html").replace(
        '<span class="year">', '<span class="conc">Concentration: Actuarial Science</span><span class="year">'
    )
    assert parse_program_page(html, LINKS["COAS-BSASTA"]).name == "Statistics - Actuarial Science, BS"


def test_computer_science_page() -> None:
    program = parse_fixture("CCEC-BSCCSC")
    sections = {section.name: section for section in program.sections}
    all_codes = {code for section in program.sections for rule in section.rules for code in rule.courses}
    assert not {"BSC 1005", "PHY 2053", "AST 2002", "SPC 4064", "PHY 2048C"} & all_codes
    assert any(note.endswith("include: AST 2002, BSC 1010C, BSC 1011C, CHM 2045, CHM 2046, ESC 2000") for note in program.notes)
    assert not any("BSC 1005" in note for note in program.notes)
    assert any("grade of C or better" in note for note in program.notes)
    assert sections["Core Requirements"].rules == (
        AllRule(("COT 3100", "COP 3503", "COP 3530", "CIS 3253", "COP 3703", "CNT 4504")),
    )
    assert "Informational Text" not in sections
    assert "Exit Requirement" not in sections
    assert sections["Major Electives"].rules == ()
    assert any(note.startswith("Major Electives: SELECT 9 Credits") for note in program.notes)


def test_parse_program_page_errors() -> None:
    link = LINKS["COAS-BSASTA"]
    with pytest.raises(ValueError, match="no section.description"):
        parse_program_page("<h1>major: X</h1>", link)
    with pytest.raises(ValueError, match="title not found"):
        parse_program_page('<section class="description"><h3>A (3 credits)</h3>COP2220 P</section>', link)
    with pytest.raises(ValueError, match="no requirement sections"):
        parse_program_page('<h1>major: X</h1><section class="description">COP2220 P</section>', link)
    with pytest.raises(ValueError, match="no requirement rules"):
        parse_program_page(
            '<h1><span>major</span>: X</h1><section class="description"><h3>A (3 credits)</h3>Text</section>', link
        )


def test_missing_degree_on_a_major_is_noted() -> None:
    html = read_fixture("COAS-BSASTA.html").replace('class="degree"', 'class="other"')
    program = parse_program_page(html, LINKS["COAS-BSASTA"])
    assert program.name == "Statistics"
    assert degree_requirements.MISSING_DEGREE_NOTE in program.notes


def test_option_block_becomes_one_note_and_no_rules() -> None:
    html = (
        "<p>OPTION A:<br/>MAC2311 Calc (4)</p>"
        "<p>OPTION B:<br/>MAC2312 Calc (4)<br/><br/>COP2220 P (3)</p>"
    )
    sections, notes = sections_of(html)
    assert notes == ["Sec: OPTION A: MAC2311 Calc (4) OPTION B: MAC2312 Calc (4)"]
    assert sections[0].rules == (AllRule(("COP 2220",)),)


@pytest.mark.parametrize("directive", ["Select 2 courses from the following options:", "Choose 2 optional courses:"])
def test_select_mentioning_options_stays_a_normal_select(directive: str) -> None:
    rules = rules_of(f"<p>{directive}<br/>MAC2311 A (4)<br/>MAC2312 B (4)<br/>MAC2313 C (4)</p>")
    assert rules == [
        {"type": "select", "count": 2, "courses": ["MAC 2311", "MAC 2312", "MAC 2313"], "label": directive.rstrip(":")}
    ]


def test_example_lists_become_notes_and_exclusion_lists_are_ignored() -> None:
    html = (
        "Courses that satisfy this requirement include:<br/>AST2002 A (3)<br/>BSC1010C B (4)<br/><br/>COP2220 P (3)"
        "<p>Courses that may not be used:<br/>PHY2053 C (3)</p>"
    )
    sections, notes = sections_of(html)
    assert notes == [
        "Sec: Courses that satisfy this requirement include: AST 2002, BSC 1010C",
        "Sec: Courses that may not be used:",
    ]
    assert sections[0].rules == (AllRule(("COP 2220",)),)


def test_recommended_does_not_swallow_following_courses() -> None:
    assert rules_of("Taking X is recommended.<br/>COP2220 P (3)") == [{"type": "all", "courses": ["COP 2220"]}]


def test_condition_prose_becomes_a_deduplicated_capped_note() -> None:
    long_text = "Students must " + "x" * 600
    sections, notes = parse_sections(
        lines_of(f"<h3>A (3 credits)</h3>A grade of C is required.<br/>Nothing here.<br/>{long_text}<h3>B (3 credits)</h3>A grade of C is required.")
    )
    assert notes[0] == "A: A grade of C is required."
    assert notes[1].startswith("A: Students must xxx") and notes[1].endswith("...")
    assert len(notes[1]) == degree_requirements.MAX_NOTE_LENGTH
    assert len(notes) == 3 and notes[2] == "B: A grade of C is required."


def test_heading_like_lines_are_not_condition_notes() -> None:
    _, notes = sections_of("Required Courses:<br/>REQUIRED Courses (21 hours):<br/>Students must see an advisor each term.")
    assert notes == ["Sec: Students must see an advisor each term."]


def test_detail_notes_have_a_larger_cap_than_condition_prose() -> None:
    _, notes = sections_of("SELECT 3 credit hours of the following:<br/>" + "Extra detail. " * 100)
    assert 500 < len(notes[0]) <= degree_requirements.MAX_DETAIL_NOTE_LENGTH


def test_minor_required_note_keeps_the_whole_paragraph() -> None:
    _, notes = parse_sections(lines_of("<h3>Minor Required</h3><p>Pick a minor.</p><p>Not statistics.</p><h3>X (3 credits)</h3>"))
    assert notes == ["A minor is required. Pick a minor. Not statistics."]


def test_parse_program_index_keeps_ug_entries_with_absolute_urls() -> None:
    links = parse_program_index(read_fixture("index_slice.html"))
    assert links == [
        ProgramLink("CCB-UG-C-12BFAN", f"{BASE}/coggin/CCB-UG-C-12BFAN.html", "certificate"),
        ProgramLink("COAS-BSASTA", f"{BASE}/coas/COAS-BSASTA.html", "major"),
        ProgramLink("MINORAMAT3", f"{BASE}/coas/MINORAMAT3.html", "minor"),
    ]


def test_parse_program_index_rejects_duplicate_ids() -> None:
    item = '<li class="item" data-level="ug" data-type="major"><a href="ug/coas/A.html">A</a></li>'
    with pytest.raises(ValueError, match="Duplicate program id: A"):
        parse_program_index(f"<ul>{item}{item}</ul>")


def test_validators_reject_bad_pages() -> None:
    page = HttpResponse("u", 200, "<html>maintenance</html>", from_cache=False)
    with pytest.raises(ValueError):
        require_program_page(page)
    with pytest.raises(ValueError):
        require_program_index(HttpResponse("u", 200, read_fixture("index_slice.html"), from_cache=False))
    many = "".join(
        f'<li class="item" data-level="ug" data-type="major"><a href="ug/c/P{n}.html">P</a></li>' for n in range(100)
    )
    require_program_index(HttpResponse("u", 200, f"<ul>{many}</ul>", from_cache=False))


def build_client(session: FakeSession, cache_dir: Path | None) -> HttpClient:
    clock = FakeClock()
    return HttpClient(
        cache_dir=cache_dir, min_interval=0, session_factory=lambda: session, clock=clock.monotonic, sleep=clock.sleep
    )


def page_script() -> dict[tuple[str, str], list[requests.Response]]:
    missing = ProgramLink("GONE", f"{BASE}/x/GONE.html", "major")
    no_section = ProgramLink("NOSEC", f"{BASE}/x/NOSEC.html", "major")
    no_rules = ProgramLink("NORULES", f"{BASE}/x/NORULES.html", "minor")
    no_rules_page = '<h1><span>minor</span>: X</h1><section class="description"><h3>A (3 credits)</h3>Text</section>'
    return {
        ("GET", LINKS["COAS-BSASTA"].url): [make_response(200, read_fixture("COAS-BSASTA.html"))],
        ("GET", missing.url): [make_response(404)],
        ("GET", no_section.url): [make_response(200, "<html>maintenance</html>")],
        ("GET", f"{BASE}/x/NOH1.html"): [make_response(200, '<section class="description"><h3>A (3 credits)</h3>COP2220 P</section>')],
        ("GET", no_rules.url): [make_response(200, no_rules_page)],
    }


def test_fetch_programs_collects_failures_and_caches(tmp_path: Path) -> None:
    links = [
        LINKS["COAS-BSASTA"],
        ProgramLink("GONE", f"{BASE}/x/GONE.html", "major"),
        ProgramLink("NOSEC", f"{BASE}/x/NOSEC.html", "major"),
        ProgramLink("NOH1", f"{BASE}/x/NOH1.html", "major"),
        ProgramLink("NORULES", f"{BASE}/x/NORULES.html", "minor"),
        ProgramLink("CERT", f"{BASE}/x/CERT.html", "certificate"),
    ]
    result = fetch_programs(build_client(FakeSession(page_script()), tmp_path), links)
    assert [program.id for program in result.programs] == ["COAS-BSASTA"]
    assert {failure.url: failure.reason for failure in result.failed} == {
        f"{BASE}/x/GONE.html": "HTTP 404",
        f"{BASE}/x/NOSEC.html": "page has no section.description",
        f"{BASE}/x/NOH1.html": "program title not found",
        f"{BASE}/x/NORULES.html": "no requirement rules found",
    }
    assert result.skipped == 1

    refetch = FakeSession(page_script())
    fetch_programs(build_client(refetch, tmp_path), links)
    refetched = {call["url"] for call in refetch.calls}
    assert refetched == {f"{BASE}/x/{name}.html" for name in ("GONE", "NOSEC", "NOH1")}

    strict = fetch_programs(build_client(FakeSession(strict=True), tmp_path), [links[0], links[4]])
    assert [program.id for program in strict.programs] == ["COAS-BSASTA"]
    assert [failure.reason for failure in strict.failed] == ["no requirement rules found"]


def index_html(count: int = 100) -> str:
    items = "".join(
        f'<li class="item" data-level="ug" data-type="major"><a href="ug/c/P{n}.html">P</a></li>' for n in range(count)
    )
    return f"<ul>{items}{read_fixture('index_slice.html')}</ul>"


def run_main(monkeypatch: pytest.MonkeyPatch, script: dict[tuple[str, str], list[requests.Response]], args: list[str]) -> int:
    session = FakeSession({("GET", degree_requirements.PROGRAMS_INDEX_URL): [make_response(200, index_html())], **script})
    monkeypatch.setattr(degree_requirements, "HttpClient", lambda: build_client(session, None))
    return main(args)


GOOD_PAGES = {
    ("GET", LINKS["COAS-BSASTA"].url): [make_response(200, read_fixture("COAS-BSASTA.html"))],
    ("GET", LINKS["MINORAMAT3"].url): [make_response(200, read_fixture("MINORAMAT3.html"))],
}


def test_main_writes_sorted_programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "programs.json"
    assert run_main(monkeypatch, GOOD_PAGES, ["--out", str(out), "--only", "MINORAMAT3", "COAS-BSASTA"]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert [program["id"] for program in written] == ["COAS-BSASTA", "MINORAMAT3"]
    assert "Parsed 2 programs, 0 failed, 0 skipped (certificates/other)" in capsys.readouterr().out


def test_main_rejects_only_without_out(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, GOOD_PAGES, ["--only", "MINORAMAT3"])
    assert exit_info.value.code == 2


def test_main_unknown_only_id_fails_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "programs.json"
    out.write_text("keep", encoding="utf-8")
    assert run_main(monkeypatch, GOOD_PAGES, ["--out", str(out), "--only", "MINORAMAT3", "NOPE"]) == 1
    assert out.read_text(encoding="utf-8") == "keep"
    assert "Unknown program ids: NOPE" in capsys.readouterr().out


def test_main_does_not_overwrite_with_nothing_when_all_pages_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "programs.json"
    out.write_text("keep", encoding="utf-8")
    broken = {("GET", link.url): [make_response(404)] for link in parse_program_index(index_html())}
    assert run_main(monkeypatch, broken, ["--out", str(out)]) == 1
    assert out.read_text(encoding="utf-8") == "keep"
    printed = capsys.readouterr().out
    assert "FAILED" in printed and "nothing written" in printed


def test_recursion_error_on_a_page_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_deep(html: str, link: ProgramLink) -> None:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(degree_requirements, "parse_program_page", too_deep)
    session = FakeSession({("GET", LINKS["COAS-BSASTA"].url): [make_response(200, read_fixture("COAS-BSASTA.html"))]})
    result = fetch_programs(build_client(session, None), [LINKS["COAS-BSASTA"]])
    assert result.programs == ()
    assert [failure.reason for failure in result.failed] == ["maximum recursion depth exceeded"]


def test_main_writes_but_exits_3_when_some_pages_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "programs.json"
    script = {**GOOD_PAGES, ("GET", f"{BASE}/c/P0.html"): [make_response(404)]}
    assert run_main(monkeypatch, script, ["--out", str(out), "--only", "COAS-BSASTA", "P0"]) == 3
    assert [program["id"] for program in json.loads(out.read_text(encoding="utf-8"))] == ["COAS-BSASTA"]
    assert "FAILED" in capsys.readouterr().out
