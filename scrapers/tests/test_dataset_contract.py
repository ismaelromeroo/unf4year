import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from unf_scrapers.dataset_contract import dataset_warnings, load_dataset_dir, main, validate_dataset

SAMPLE_DIR = Path(__file__).parents[2] / "web" / "public" / "data" / "sample"
Mutation = Callable[[dict[str, Any]], None]


def sample_files() -> dict[str, Any]:
    return load_dataset_dir(SAMPLE_DIR)


def first_course(files: dict[str, Any]) -> dict[str, Any]:
    return next(iter(files["courses"].values()))


def first_offering(files: dict[str, Any]) -> dict[str, Any]:
    return next(entry for entry in files["offerings"].values() if entry["terms"])


def first_rated(files: dict[str, Any]) -> dict[str, Any]:
    return next(iter(files["professors"].values()))


def first_select(files: dict[str, Any]) -> dict[str, Any]:
    return next(rule for program in files["programs"] for section in program["sections"] for rule in section["rules"] if rule["type"] == "select")


def set_key(path: str, key: str, value: Any) -> Mutation:
    getter = {"course": first_course, "offering": first_offering, "professor": first_rated, "select": first_select}[path]
    return lambda files: getter(files).update({key: value})


def meta_set(key: str, value: Any) -> Mutation:
    return lambda files: files["meta"].update({key: value})


def rename_first_course(files: dict[str, Any]) -> None:
    files["courses"] = {"mac 2311": first_course(files)}


def drop_course_from_counts(files: dict[str, Any]) -> None:
    files["meta"]["counts"]["courses"] += 1


def bad_prereq(node: Any) -> Mutation:
    return lambda files: files["prereqs"].update({"STA 4321": node})


def hide_professor(files: dict[str, Any]) -> None:
    name = next(iter(files["professors"]))
    del files["professors"][name]


def duplicate_program(files: dict[str, Any]) -> None:
    files["programs"].append(copy.deepcopy(files["programs"][0]))


def unrated_with_rating(files: dict[str, Any]) -> None:
    professor = first_rated(files)
    professor.update(numRatings=0, avgRating=3.5)


def parse_rate_drift(files: dict[str, Any]) -> None:
    files["meta"]["parseReport"]["prereqsParsed"] += 1


def unlisted_instructor(files: dict[str, Any]) -> None:
    first_offering(files)["instructorsByTerm"][first_offering(files)["terms"][0]].append("Nobody, Nemo")


def term_outside_meta(files: dict[str, Any]) -> None:
    files["meta"]["termsCovered"] = files["meta"]["termsCovered"][:1]


EXPECTED_MESSAGE = {
    'course key not canonical': 'not a canonical course code',
    'course empty title': 'title must be',
    'course fractional credits': 'credits must be',
    'course negative credits': 'credits must be',
    'course creditsMax not above credits': 'creditsMax must be',
    'course bad level': 'level must be',
    'course attributes not strings': 'attributes must be',
    'course code mismatch': 'must agree',
    'offering terms descending': 'ascending',
    'offering invalid term': 'valid term codes',
    'offering term outside meta': 'outside meta.termsCovered',
    'offering wrong seasons': 'seasons must equal',
    'offering instructors for unknown term': 'instructorsByTerm',
    'offering fill rate above 1': 'avgFillRate',
    'prereq empty and': 'non-empty list',
    'prereq two kinds': 'exactly one',
    'prereq non-canonical course': 'canonical course code',
    'prereq bad minGrade': 'minGrade must be a string',
    'prereq coreq false': 'coreq must be true',
    'prereq raw not string': 'raw must be a string',
    'program duplicate id': 'duplicate id',
    'program bad type': 'type must be',
    'program notes not strings': 'notes must be',
    'program fractional section credits': 'credits must be an integer or null',
    'select count zero': 'count must be between',
    'select count too large': 'count must be between',
    'select empty label': 'label must be',
    'select non-canonical course': 'canonical course codes',
    'professor id not int': 'legacyId',
    'professor too many decimals': 'at most 1 decimal',
    'professor unrated with rating': 'null when numRatings is 0',
    'meta schema version': 'schemaVersion',
    'meta sample flag': 'sample must be',
    'meta bad builtAt': 'builtAt',
    'meta bad catalog year': 'catalogYear',
    'meta counts wrong': 'counts',
    'meta parse report drift': 'parseReport fields',
    'meta instructor unaccounted': 'every instructor',
    'meta professor also unmatched': 'must not also be unmatched',
    'meta professor missing from files': 'every instructor'}

NEGATIVE_CASES: list[tuple[str, Mutation]] = [
    ("course key not canonical", rename_first_course),
    ("course empty title", set_key("course", "title", "")),
    ("course fractional credits", set_key("course", "credits", 1.5)),
    ("course negative credits", set_key("course", "credits", -1)),
    ("course creditsMax not above credits", lambda files: first_course(files).update(credits=3, creditsMax=3)),
    ("course bad level", set_key("course", "level", "doctoral")),
    ("course attributes not strings", set_key("course", "attributes", [1])),
    ("course code mismatch", set_key("course", "code", "ZZZ 9999")),
    ("offering terms descending", set_key("offering", "terms", ["202580", "202480"])),
    ("offering invalid term", set_key("offering", "terms", ["202599"])),
    ("offering term outside meta", term_outside_meta),
    ("offering wrong seasons", set_key("offering", "seasons", {"fall": 9, "spring": 0, "summer": 0})),
    ("offering instructors for unknown term", set_key("offering", "instructorsByTerm", {"199910": []})),
    ("offering fill rate above 1", set_key("offering", "avgFillRate", 1.5)),
    ("prereq empty and", bad_prereq({"and": []})),
    ("prereq two kinds", bad_prereq({"and": [{"raw": "x"}], "or": [{"raw": "x"}]})),
    ("prereq non-canonical course", bad_prereq({"course": "mac2311"})),
    ("prereq bad minGrade", bad_prereq({"course": "MAC 2311", "minGrade": 3})),
    ("prereq coreq false", bad_prereq({"course": "MAC 2311", "coreq": False})),
    ("prereq raw not string", bad_prereq({"raw": 5})),
    ("program duplicate id", duplicate_program),
    ("program bad type", lambda files: files["programs"][0].update(type="certificate")),
    ("program notes not strings", lambda files: files["programs"][0].update(notes="x")),
    ("program fractional section credits", lambda files: files["programs"][0]["sections"][0].update(credits=1.5)),
    ("select count zero", set_key("select", "count", 0)),
    ("select count too large", set_key("select", "count", 999)),
    ("select empty label", set_key("select", "label", "")),
    ("select non-canonical course", set_key("select", "courses", ["mac2311"])),
    ("professor id not int", set_key("professor", "legacyId", "x")),
    ("professor too many decimals", set_key("professor", "avgRating", 3.14)),
    ("professor unrated with rating", unrated_with_rating),
    ("meta schema version", meta_set("schemaVersion", 2)),
    ("meta sample flag", meta_set("sample", False)),
    ("meta bad builtAt", meta_set("builtAt", "yesterday")),
    ("meta bad catalog year", meta_set("catalogYear", "2026-2028")),
    ("meta counts wrong", drop_course_from_counts),
    ("meta parse report drift", parse_rate_drift),
    ("meta instructor unaccounted", unlisted_instructor),
    ("meta professor also unmatched", lambda files: files["meta"]["parseReport"].update(unmatchedProfessors=[next(iter(files["professors"]))])),
    ("meta professor missing from files", hide_professor),
]


def test_sample_dataset_is_valid() -> None:
    assert validate_dataset(sample_files(), sample=True) == []
    assert dataset_warnings(sample_files()) == []


def test_sample_flag_must_match() -> None:
    assert any("sample" in error for error in validate_dataset(sample_files()))


@pytest.mark.parametrize("mutate", [case[1] for case in NEGATIVE_CASES], ids=[case[0] for case in NEGATIVE_CASES])
def test_each_rule_is_enforced(mutate: Mutation, request: pytest.FixtureRequest) -> None:
    files = sample_files()
    mutate(files)
    expected = EXPECTED_MESSAGE[request.node.callspec.id]
    assert any(expected in error for error in validate_dataset(files, sample=True))


def test_missing_file_is_reported() -> None:
    files = sample_files()
    del files["meta"]
    assert validate_dataset(files, sample=True) == ["missing files: meta"]


def test_warnings_list_unknown_codes() -> None:
    files = sample_files()
    files["courses"].pop(next(iter(files["offerings"])))
    assert any(warning.endswith("not in courses.json") for warning in dataset_warnings(files))


def test_main_validates_a_directory(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["--dir", str(SAMPLE_DIR), "--sample"]) == 0
    assert main(["--dir", str(SAMPLE_DIR)]) == 1
    assert main(["--dir", str(tmp_path)]) == 1
    assert "cannot read dataset" in capsys.readouterr().out
