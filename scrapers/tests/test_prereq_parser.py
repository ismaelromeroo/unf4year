import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from unf_scrapers import catalog_source, course_code
from unf_scrapers.prereq_parser import (
    PrereqText,
    build_prereqs,
    extract_banner_text,
    extract_catalog_text,
    has_raw,
    main,
    parse_prereq,
    parse_report,
)

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures" / "prereqs"
CATALOG_GZ = TESTS / "fixtures" / "catalog" / "courses_2026-2027.json.gz"
SAMPLE_PREREQS = TESTS.parents[1] / "web" / "public" / "data" / "sample" / "prereqs.json"
PARSE_RATE_FLOOR = 0.60


def course(code: str, min_grade: str | None = None, coreq: bool = False) -> dict[str, Any]:
    node: dict[str, Any] = {"course": code}
    if min_grade:
        node["minGrade"] = min_grade
    if coreq:
        node["coreq"] = True
    return node


def raw(text: str) -> dict[str, str]:
    return {"raw": text}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("COP 3503 and COT 3100.", {"and": [course("COP 3503"), course("COT 3100")]}),
        ("MAC 2311 or MAC 2241", {"or": [course("MAC 2311"), course("MAC 2241")]}),
        (
            "BSC 1010C, CHM 2211, and CHM 2211L",
            {"and": [course("BSC 1010C"), course("CHM 2211"), course("CHM 2211L")]},
        ),
        (
            "MVS 1413, MVS 2423, MVS 3433, or MVS 4443",
            {"or": [course("MVS 1413"), course("MVS 2423"), course("MVS 3433"), course("MVS 4443")]},
        ),
        ("NUR 3065L, NUR3805, NUR4635", {"and": [course("NUR 3065L"), course("NUR 3805"), course("NUR 4635")]}),
        (
            "PHY 2049 OR (PHY2054C AND MAC 2311)",
            {"or": [course("PHY 2049"), {"and": [course("PHY 2054C"), course("MAC 2311")]}]},
        ),
        (
            "COP3530, CAP3784, and (MAS3105 or PHZ3113C)",
            {"and": [course("COP 3530"), course("CAP 3784"), {"or": [course("MAS 3105"), course("PHZ 3113C")]}]},
        ),
        (
            "Either (MAC 1105 and MAC 1114 ) OR MAC 1147",
            {"or": [{"and": [course("MAC 1105"), course("MAC 1114")]}, course("MAC 1147")]},
        ),
    ],
)
def test_boolean_structure(text: str, expected: dict[str, Any]) -> None:
    assert parse_prereq(text) == expected


def test_or_binds_tighter_than_and() -> None:
    expected = {"and": [course("PSY 3213"), {"or": [course("STA 2014"), course("STA 2023")]}]}
    assert parse_prereq("PSY 3213 and STA 2014 or STA 2023") == expected
    chained = parse_prereq("MUG 6205 or MUG 6305 and MUL 6645 or MUG 6256 or MUG 6356")
    assert chained == {
        "and": [
            {"or": [course("MUG 6205"), course("MUG 6305")]},
            {"or": [course("MUL 6645"), course("MUG 6256"), course("MUG 6356")]},
        ]
    }


def test_slash_code_pairs_become_groups() -> None:
    expected = {
        "or": [
            {"and": [course("CHM 1025"), course("CHM 1025L")]},
            {"and": [course("CHM 2045"), course("CHM 2045L")]},
        ]
    }
    assert parse_prereq("CHM 1025/1025L or CHM 2045/2045L") == expected


def test_nested_same_kind_groups_merge_and_duplicates_drop() -> None:
    assert parse_prereq("MAC 2311 and (MAC 2312 and MAC 2313)") == {
        "and": [course("MAC 2311"), course("MAC 2312"), course("MAC 2313")]
    }
    assert parse_prereq("MAC 2311 and (MAC 2311)") == course("MAC 2311")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ACG 3113 with \"C\" or better.", course("ACG 3113", "C")),
        (
            'ACG 4361 with a "C" or better or ACG 6305 with a "C" or better',
            {"or": [course("ACG 4361", "C"), course("ACG 6305", "C")]},
        ),
        (
            "CHM2045 (\ufffdC\" or better), CHM2045L (\u201cC\u201d or better), and MAC2311 Calculus I (\u201cC\u201d or better)",
            {"and": [course("CHM 2045", "C"), course("CHM 2045L", "C"), course("MAC 2311", "C")]},
        ),
        (
            "B or better in CHM 1025 or qualifying score on chemistry placement assessment and MAC 1105.",
            {"and": [{"or": [course("CHM 1025", "B"), raw("qualifying score on chemistry placement assessment")]}, course("MAC 1105")]},
        ),
        ("MAC 2311 with a minimum grade of B+", course("MAC 2311", "B+")),
        (
            "MAC 2313 and MAS 3105 with a grade of C or higher",
            {"and": [course("MAC 2313", "C"), course("MAS 3105", "C")]},
        ),
    ],
)
def test_min_grade(text: str, expected: dict[str, Any]) -> None:
    assert parse_prereq(text) == expected


@pytest.mark.parametrize(
    ("text", "coreq", "expected"),
    [
        ("CHM 2045", True, course("CHM 2045", coreq=True)),
        ("EEX 3202 (May be taken concurrently.)", False, course("EEX 3202", coreq=True)),
        (
            "EEC 6611, EEC 6205 (May be taken concurrently.)",
            False,
            {"and": [course("EEC 6611", coreq=True), course("EEC 6205", coreq=True)]},
        ),
    ],
)
def test_corequisites(text: str, coreq: bool, expected: dict[str, Any]) -> None:
    assert parse_prereq(text, coreq=coreq) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MAC 2312 or the approval of the department", {"or": [course("MAC 2312"), raw("approval of the department")]}),
        ("CRW3110 or permission of instructor", {"or": [course("CRW 3110"), raw("permission of instructor")]}),
        (
            "COP 2220 and CGS 3559 or permission",
            {"or": [{"and": [course("COP 2220"), course("CGS 3559")]}, raw("permission")]},
        ),
        (
            "MAC 2311 and (CHM 2045 or permission)",
            {"and": [course("MAC 2311"), {"or": [course("CHM 2045"), raw("permission")]}]},
        ),
        (
            "COP 5615 and COT 5405, or equivalent",
            {"or": [{"and": [course("COP 5615"), course("COT 5405")]}, raw("equivalent")]},
        ),
        (
            "ARH 2050 Art History Survey I, ARH 2051 Art History Survey II, 3 upper level ARH courses",
            {"and": [course("ARH 2050"), course("ARH 2051"), raw("3 upper level ARH courses")]},
        ),
    ],
)
def test_partial_text_stays_raw_inside_tree(text: str, expected: dict[str, Any]) -> None:
    assert parse_prereq(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Students must take two semesters of MUO3503 (Opera Ensemble) before taking this course.",
        "3043C",
        "(MAC 2311 or MAC 2312",
        "Senior standing",
        "Consent of instructor.",
        "Admission to the Master of Science in Nursing program.",
        "Admission: Senior standing and MAC 2311",
        "MAC 2311, MAC 2312 and MAC 2313, STA 2014 or STA 2023",
    ],
)
def test_unparseable_text_is_whole_entry_raw(text: str) -> None:
    node = parse_prereq(text)
    assert set(node) == {"raw"}
    assert has_raw(node)


def test_extract_catalog_text_cuts_description_and_splits_labels() -> None:
    assert extract_catalog_text("Prerequisite: ECO 3203. Analysis of markets.\nDescription: x") == PrereqText(
        "ECO 3203", None
    )
    assert extract_catalog_text("Prerequisites: Prerequisite: MAC 2311 (C or better. Really.) Foo. Bar") == PrereqText(
        "MAC 2311 (C or better. Really.) Foo", None
    )
    assert extract_catalog_text(
        "Prerequisite: EGN 3311. Corequisite: EGN 3321. The purpose of this course.\nDescription: y"
    ) == PrereqText("EGN 3311", "EGN 3321")
    assert extract_catalog_text("Prerequisite/Corequisite: MAC 2311") == PrereqText(None, "MAC 2311")
    assert extract_catalog_text("Prerequisite: MAR 3023 Recommended prerequisite: SOP 3004") == PrereqText(
        "MAR 3023", None
    )
    assert extract_catalog_text("Description: nothing here\nPrerequisite is mentioned later") == PrereqText(None, None)


def test_second_sentence_mentioning_a_course_is_ignored() -> None:
    description = "Prerequisite: MAC 2312. Students who took MAC 2311 may not enroll."
    assert parse_prereq(extract_catalog_text(description).prerequisite or "") == course("MAC 2312")


def test_extract_banner_text() -> None:
    assert extract_banner_text((FIXTURES / "banner_maa4211.html").read_text(encoding="utf-8")) == (
        "MAC 2313 and MAS 3105 and MHF 3202 with a grade of C or higher."
    )
    assert extract_banner_text((FIXTURES / "banner_none.html").read_text(encoding="utf-8")) is None
    assert extract_banner_text("") is None


def test_banner_fixture_matches_sample_entry() -> None:
    sample = json.loads(SAMPLE_PREREQS.read_text(encoding="utf-8"))
    banner_html = (FIXTURES / "banner_maa4211.html").read_text(encoding="utf-8")
    assert build_prereqs({"MAA 4211": ""}, {"MAA 4211": banner_html}) == {"MAA 4211": sample["MAA 4211"]}


def test_build_prereqs_priorities_and_omissions() -> None:
    none_html = (FIXTURES / "banner_none.html").read_text(encoding="utf-8")
    descriptions = {
        "ZZZ 1000": "Description: no prerequisites.",
        "AAA 1000": "Prerequisite: BBB 2000\nCorequisite: CCC 3000",
        "DDD 1000": "Prerequisite: EEE 2000",
    }
    banner = {
        "AAA 1000": "<p>Prior to taking AAA 1000, students must complete FFF 4000 with a grade of B or higher.</p>",
        "DDD 1000": none_html,
    }
    result = build_prereqs(descriptions, banner)
    assert list(result) == ["AAA 1000", "DDD 1000"]
    assert result["AAA 1000"] == {"and": [course("FFF 4000", "B"), course("CCC 3000", coreq=True)]}
    assert result["DDD 1000"] == course("EEE 2000")
    assert build_prereqs({"AAA 1000": "Prerequisite: BBB 2000\nCorequisite: CCC 3000"}) == {
        "AAA 1000": {"and": [course("BBB 2000"), course("CCC 3000", coreq=True)]}
    }


def test_parse_report() -> None:
    prereqs = {
        "A": course("MAC 2311"),
        "B": {"or": [course("MAC 2311"), raw("permission")]},
        "C": raw("Senior standing"),
        "D": {"and": [course("MAC 2311"), course("MAC 2312")]},
    }
    assert parse_report(prereqs) == {"prereqsParsed": 2, "prereqsRaw": 2, "prereqParseRate": 0.5}
    assert parse_report({})["prereqParseRate"] == 0.0


def test_main_writes_prereqs_and_prints_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    courses = {
        "AAA 1000": {"description": "Prerequisite: BBB 2000 or CCC 3000.\nDescription: x"},
        "DDD 1000": {"description": "Prerequisite: Senior standing"},
        "EEE 1000": {"description": "Nothing."},
    }
    courses_path, out_path = tmp_path / "courses.json", tmp_path / "out" / "prereqs.json"
    courses_path.write_text(json.dumps(courses), encoding="utf-8")
    assert main(["--courses", str(courses_path), "--out", str(out_path)]) == 0
    assert json.loads(out_path.read_text(encoding="utf-8")) == {
        "AAA 1000": {"or": [course("BBB 2000"), course("CCC 3000")]},
        "DDD 1000": raw("Senior standing"),
    }
    assert "Parsed 1/2 (50.0%) fully, 1 with raw ->" in capsys.readouterr().out


def test_main_uses_banner_file(tmp_path: Path) -> None:
    courses_path, banner_path, out_path = tmp_path / "c.json", tmp_path / "b.json", tmp_path / "p.json"
    courses_path.write_text(json.dumps({"MAA 4211": {"description": "x"}}), encoding="utf-8")
    banner_path.write_text(
        json.dumps({"MAA 4211": (FIXTURES / "banner_maa4211.html").read_text(encoding="utf-8")}), encoding="utf-8"
    )
    main(["--courses", str(courses_path), "--banner", str(banner_path), "--out", str(out_path)])
    sample = json.loads(SAMPLE_PREREQS.read_text(encoding="utf-8"))
    assert json.loads(out_path.read_text(encoding="utf-8")) == {"MAA 4211": sample["MAA 4211"]}


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield every node, asserting each has exactly one valid PrereqNode shape."""
    keys = set(node)
    if keys in ({"and"}, {"or"}):
        (kind,) = keys
        assert isinstance(node[kind], list) and len(node[kind]) >= 2
        for child in node[kind]:
            yield from walk(child)
        return
    if "course" in node:
        assert keys <= {"course", "minGrade", "coreq"}
        assert course_code.normalize(node["course"]) == node["course"]
    else:
        assert keys == {"raw"} and isinstance(node["raw"], str) and node["raw"]
    yield node


def test_whole_catalog_parses_without_losing_codes() -> None:
    with gzip.open(CATALOG_GZ, "rt", encoding="utf-8") as handle:
        courses = catalog_source.map_courses(json.load(handle))
    descriptions = {c.code: c.description for c in courses}
    prereqs = build_prereqs(descriptions)
    assert len(prereqs) > 1500
    for code, tree in prereqs.items():
        leaves = list(walk(tree))
        in_tree = " ".join(leaf.get("course") or leaf["raw"] for leaf in leaves)
        text = extract_catalog_text(descriptions[code])
        for sentence in (text.prerequisite, text.corequisite):
            for token in (sentence or "").replace("/", " ").split():
                stripped = token.strip(",.;()\"")
                if len(stripped) >= 7 and stripped[:3].isalpha() and stripped[:3].isupper() and stripped[3:7].isdigit():
                    assert course_code.normalize(stripped[:7]) in in_tree or stripped[:7] in in_tree
    assert parse_report(prereqs)["prereqParseRate"] >= PARSE_RATE_FLOOR
