import gzip
import json
import random
import re
import string
import time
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
CODE_IN_TEXT_RE = re.compile(r"\b[A-Z]{3}\s?-?[0-9]{4}[A-Z]?\b")


def course(code: str, min_grade: str | None = None, coreq: bool = False) -> dict[str, Any]:
    """Expected course node."""
    node: dict[str, Any] = {"course": code}
    if min_grade:
        node["minGrade"] = min_grade
    if coreq:
        node["coreq"] = True
    return node


def raw(text: str) -> dict[str, str]:
    """Expected raw node."""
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


def test_non_ascii_digits_do_not_raise() -> None:
    assert parse_prereq("ABC \u0661\u0662\u0663\u0664") == raw("ABC \u0661\u0662\u0663\u0664")
    assert parse_prereq("MAC 2311 or ABC\u0661\u0662\u0663\u0664/\u0661\u0662\u0663\u0665") == {
        "or": [course("MAC 2311"), raw("ABC\u0661\u0662\u0663\u0664/\u0661\u0662\u0663\u0665")]
    }


@pytest.mark.parametrize(
    "text",
    [
        "MAC 2311, or MAC 2312, and MAC 2313",
        "MAC 2311, or MAC 2312, MAC 2313",
        "MAC 2311, MAC 2312 or MAC 2313",
        "MAC 2311 or MAC 2312, MAC 2313",
        "MAC 2311, MAC 2312, MAC 2313 or MAC 2314",
    ],
)
def test_mixed_comma_operators_are_ambiguous(text: str) -> None:
    assert set(parse_prereq(text)) == {"raw"}


def test_comma_list_with_matching_operators_parses() -> None:
    assert parse_prereq("MAC 2311, or MAC 2312, or MAC 2313") == {
        "or": [course("MAC 2311"), course("MAC 2312"), course("MAC 2313")]
    }
    assert parse_prereq("MAC 2311 or MAC 2312, and MAC 2313") == {
        "and": [{"or": [course("MAC 2311"), course("MAC 2312")]}, course("MAC 2313")]
    }


def test_pathological_inputs_finish_quickly() -> None:
    started = time.perf_counter()
    assert parse_prereq("MAC 2311 " + "I " * 5000 + "x")
    assert parse_prereq("(" * 2000) == raw("(" * 2000)
    assert parse_prereq("(" * 2000 + "MAC 2311" + ")" * 2000)["raw"]
    assert extract_catalog_text("Prerequisite: " + "a. A. " * 20000).prerequisite
    assert extract_catalog_text("x. " + "prerequisite: " * 20000).prerequisite is not None
    markers = "(MAC 2311) " + "(concurrent) " * 5000
    assert set(parse_prereq("MAC 2311 " + "".join(f"or (CHM {n:04d})" for n in range(1000, 4000)) + markers)) == {"raw"}
    assert parse_prereq("." * 100000) == raw("." * 100000)
    assert time.perf_counter() - started < 30


def test_abbreviations_do_not_end_the_sentence() -> None:
    assert extract_catalog_text("Prerequisite: Sr. Standing or MAC 2311. Extra.").prerequisite == "Sr. Standing or MAC 2311"
    assert extract_catalog_text("Prerequisite: CHM 2045 (e.g. Intro. Chem). Extra.").prerequisite == "CHM 2045 (e.g. Intro. Chem)"


def test_label_after_a_sentence_on_the_same_line() -> None:
    description = "Description: Sports analytics. Pre-requisites: MAC 2311 or MAC 2312. Sport majors only."
    assert extract_catalog_text(description) == PrereqText("MAC 2311 or MAC 2312", None)
    assert extract_catalog_text("as a prerequisite: CRW 5935; CRW 6925").prerequisite is None


def test_degenerate_input_keeps_original_text() -> None:
    assert parse_prereq(".") == raw(".")
    assert parse_prereq("(") == raw("(")


def test_banner_tree_with_coreq_merges_with_catalog_coreq() -> None:
    banner = {"AAA 1000": "<p>BBB 2000 (May be taken concurrently.)</p>"}
    result = build_prereqs({"AAA 1000": "Corequisite: CCC 3000"}, banner)
    assert result["AAA 1000"] == {"and": [course("BBB 2000", coreq=True), course("CCC 3000", coreq=True)]}


def test_parse_prereq_never_raises_on_random_text() -> None:
    generator = random.Random(5)
    alphabet = string.printable + "\u0661\u00e9\u201c\u201d\ufffd\u4e2d"
    pieces = ["MAC 2311", "and", "or", ",", ";", "(", ")", '"C" or better', "with a grade of B", "CHM1025/1025L", "(may be taken concurrently)"]
    for _ in range(3000):
        noise = "".join(generator.choice(alphabet) for _ in range(generator.randint(0, 40)))
        mixed = " ".join(generator.choice(pieces) for _ in range(generator.randint(0, 8)))
        for text in (noise, mixed, noise + mixed):
            if text.strip():
                list(walk(parse_prereq(text)))


LABEL_IN_LINE_RE = re.compile(
    r"(?i)(?P<recommended>recommended\s+)?(?:pre-?requisites?/co-?requisites?|pre-?requisites?|co-?requisites?)"
    r"(?:\s*:|(?=\s+[A-Z]{3}\s?[0-9]{4}))"
)
# Codes mentioned only in later description-prose sentences of a prerequisite line, which are
# deliberately not part of the prerequisite: course -> exact set of codes expected to be left out.
PROSE_LOST_CODES: dict[str, set[str]] = {
    "CHM 2211": {"CHM 2211L"},  # "Natural Science majors must co-enroll in CHM 2211L"
    "HSC 4800": {"HSC 4800"},  # "HSC3713 must be taken before or with HSC4800": its own code; HSC3713 is parsed
    "MAC 1114": {"MAC 1114", "MAC 1147"},  # later prose sentences
    "MAC 2241": {"MAC 2233", "MAC 2311"},  # later prose sentences
    "SPM 4705": {"SPM 4703"},  # "Sport management majors are required to complete SPM4703"
}
# Courses whose requisite text mentions codes but gets no entry, because the label is malformed (1 course).
NO_ENTRY_COURSES = {
    "CNT 4406": "label glued to the previous word: 'CIS 4360 and CNT 4504Prerequisites: CNT 4504'",
}


def codes_in(text: str) -> set[str]:
    """Normalized course codes in ``text``, expanding ``CHM 1025/1025L`` pairs."""
    expanded = re.sub(r"\b([A-Z]{3})\s?([0-9]{4}[A-Z]?)/([0-9]{4}[A-Z]?)", r"\1 \2 \1 \3", text)
    return {course_code.normalize(m.group()) for m in CODE_IN_TEXT_RE.finditer(expanded)}


def label_segments(description: str) -> Iterator[str]:
    """Yield the raw text after each non-recommended label, up to the next label on its line."""
    for line in description.splitlines():
        matches = list(LABEL_IN_LINE_RE.finditer(line))
        for match, following in zip(matches, [*matches[1:], None]):
            if not match.group("recommended"):
                yield line[match.end() : following.start() if following else len(line)]


def test_whole_catalog_parses_without_losing_codes() -> None:
    with gzip.open(CATALOG_GZ, "rt", encoding="utf-8") as handle:
        courses = catalog_source.map_courses(json.load(handle))
    descriptions = {c.code: c.description for c in courses}
    prereqs = build_prereqs(descriptions)
    expected_keys = {
        code
        for code, description in descriptions.items()
        if (text := extract_catalog_text(description)).prerequisite or text.corequisite
    }
    assert set(prereqs) == expected_keys
    assert len(prereqs) > 1000
    lost: dict[str, set[str]] = {}
    no_entry: set[str] = set()
    for code, description in descriptions.items():
        mentioned = set().union(*(codes_in(segment) for segment in label_segments(description)))
        if code not in prereqs:
            if mentioned:
                no_entry.add(code)
            continue
        leaves = list(walk(prereqs[code]))
        in_tree = {leaf["course"] for leaf in leaves if "course" in leaf}
        for leaf in leaves:
            in_tree |= codes_in(leaf.get("raw", ""))
        if mentioned - in_tree:
            lost[code] = mentioned - in_tree
    assert lost == PROSE_LOST_CODES
    assert no_entry == set(NO_ENTRY_COURSES)
    assert parse_report(prereqs)["prereqParseRate"] >= PARSE_RATE_FLOOR


def test_one_of_means_or_and_both_stays_and() -> None:
    assert parse_prereq("One of MAC 2311, MAC 2312") == {"or": [course("MAC 2311"), course("MAC 2312")]}
    assert parse_prereq("Both MAC 2311, MAC 2312") == {"and": [course("MAC 2311"), course("MAC 2312")]}
    assert parse_prereq("One of MAC 2311, MAC 2312, and MAC 2313")["and"]


def test_pinned_comma_operator_precedence() -> None:
    # The joiner of the last comma decides; an inner conjunction of the other kind in the last
    # segment is its own group.
    assert parse_prereq("MAC 2311, or MAC 2312 and MAC 2313") == {
        "or": [course("MAC 2311"), {"and": [course("MAC 2312"), course("MAC 2313")]}]
    }
    assert parse_prereq("MAC 2311, MAC 2312, or MAC 2313 and MAC 2314") == {
        "or": [course("MAC 2311"), course("MAC 2312"), {"and": [course("MAC 2313"), course("MAC 2314")]}]
    }


def test_more_abbreviations_and_unbalanced_parenthesis() -> None:
    assert extract_catalog_text("Prerequisite: Dept. Approval or MAC 2311. More.").prerequisite == (
        "Dept. Approval or MAC 2311"
    )
    assert extract_catalog_text("Prerequisite: U.S. History and Ph.D. Standing. More.").prerequisite == (
        "U.S. History and Ph.D. Standing"
    )
    assert extract_catalog_text("Prerequisite: MAC 2311 etc. CHM 2045. More.").prerequisite == "MAC 2311 etc"
    assert extract_catalog_text("Prerequisite: MAC 2311 (see advisor. More text").prerequisite == (
        "MAC 2311 (see advisor"
    )


def test_label_with_leading_whitespace_and_repeated_lines() -> None:
    assert extract_catalog_text("  Prerequisite: MAC 2311") == PrereqText("MAC 2311", None)
    assert extract_catalog_text("Prerequisite: MAC 2311\nPrerequisite: MAC 2312") == PrereqText(
        "MAC 2311; MAC 2312", None
    )


def test_missing_or_none_values_are_skipped(tmp_path: Path) -> None:
    assert build_prereqs({"AAA 1000": None, "BBB 1000": "Prerequisite: AAA 1000"}, {"BBB 1000": None}) == {
        "BBB 1000": course("AAA 1000")
    }
    courses_path, out_path = tmp_path / "c.json", tmp_path / "p.json"
    courses_path.write_text(json.dumps({"AAA 1000": {}, "BBB 1000": None, "CCC 1000": {"description": None}}))
    assert main(["--courses", str(courses_path), "--out", str(out_path)]) == 0
    assert json.loads(out_path.read_text(encoding="utf-8")) == {}


def test_other_entry_points_never_raise_on_random_text() -> None:
    generator = random.Random(11)
    alphabet = string.printable + "\u0661\u00e9\u201c\ufffd\u4e2d\u2028"
    pieces = ["Prerequisite:", "Co-requisite:", "\n", "MAC 2311", "(", ")", "<p>", "</p>", "Prior to taking MAC 2311,", ". "]
    for _ in range(1500):
        text = "".join(generator.choice(alphabet + "".join(pieces)) if generator.random() < 0.7 else generator.choice(pieces) for _ in range(generator.randint(0, 60)))
        extract_catalog_text(text)
        extract_banner_text(text)
        result = build_prereqs({"AAA 1000": text}, {"AAA 1000": text})
        for tree in result.values():
            list(walk(tree))


def test_one_of_applies_only_to_its_own_part() -> None:
    assert parse_prereq("One of MAC 2311, MAC 2312; CHM 2045, CHM 2046") == {
        "and": [
            {"or": [course("MAC 2311"), course("MAC 2312")]},
            course("CHM 2045"),
            course("CHM 2046"),
        ]
    }
    # An ambiguous later part is raw like anywhere else.
    assert set(parse_prereq("One of MAC 2311, MAC 2312; CHM 2045 or CHM 2046, STA 2014")) == {"raw"}


def test_colonless_label_followed_by_a_code() -> None:
    assert extract_catalog_text("Prerequisite: MAN 3025\nCo-requisite FIN 3124") == PrereqText("MAN 3025", "FIN 3124")
