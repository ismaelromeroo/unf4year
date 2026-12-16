"""Validate a generated dataset against the shapes in ``docs/data-contracts.md``."""

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from unf_scrapers import course_code
from unf_scrapers.banner_source import TERM_CODE_RE
from unf_scrapers.json_output import DATA_DIR
from unf_scrapers.offering_history import season_of
from unf_scrapers.prereq_parser import parse_report
from unf_scrapers.rmp_source import instructor_names

DATASET_FILES = ("courses", "offerings", "prereqs", "programs", "professors", "meta")
LEVELS = ("undergraduate", "graduate")
PROGRAM_TYPES = ("major", "minor")
SEASON_NAMES = ("fall", "spring", "summer")
CATALOG_YEAR_RE = re.compile(r"^(\d{4})-(\d{4})$")
COUNTED_FILES = DATASET_FILES[:-1]
PROFESSOR_NUMBERS = ("avgRating", "avgDifficulty", "wouldTakeAgainPercent")
PROFESSOR_TEXT = ("rmpId", "firstName", "lastName", "department")


def _is_int(value: Any) -> bool:
    """True for an int that is not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    """True for an int or float that is not a bool."""
    return _is_int(value) or isinstance(value, float)


def _is_text_list(value: Any) -> bool:
    """True for a list of strings."""
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_canonical(code: Any) -> bool:
    """True for a string already in ``SUB 1234`` form."""
    if not isinstance(code, str):
        return False
    try:
        return course_code.normalize(code) == code
    except ValueError:
        return False


def _keyed(file: str, data: Any) -> tuple[list[str], dict[str, Any]]:
    """Check ``data`` is an object with canonical course-code keys; return errors and the object."""
    if not isinstance(data, dict):
        return [f"{file}: must be an object keyed by course code"], {}
    return [f"{file}: key {key!r} is not a canonical course code" for key in data if not _is_canonical(key)], data


def _course_errors(key: str, course: Any) -> list[str]:
    """Errors for one ``courses.json`` entry."""
    where = f"courses[{key}]"
    if not isinstance(course, dict):
        return [f"{where}: must be an object"]
    errors = []
    subject, number = course.get("subject"), course.get("number")
    if not (course.get("code") == key == f"{subject} {number}"):
        errors.append(f"{where}: code, key and subject + number must agree")
    if not isinstance(course.get("title"), str) or not course["title"]:
        errors.append(f"{where}: title must be a non-empty string")
    errors += [f"{where}: {field} must be a string" for field in ("department", "college") if not isinstance(course.get(field), str)]
    if not isinstance(course.get("description"), str):
        errors.append(f"{where}: description must be a string")
    credits = course.get("credits")
    if not _is_int(credits) or credits < 0:
        errors.append(f"{where}: credits must be an integer >= 0")
    elif "creditsMax" in course and not (_is_int(course["creditsMax"]) and course["creditsMax"] > credits):
        errors.append(f"{where}: creditsMax must be an integer greater than credits")
    if course.get("level") not in LEVELS:
        errors.append(f"{where}: level must be one of {LEVELS}")
    if not _is_text_list(course.get("attributes")):
        errors.append(f"{where}: attributes must be a list of strings")
    return errors


def _courses_errors(data: Any) -> list[str]:
    """Errors for ``courses.json``."""
    errors, courses = _keyed("courses", data)
    for key, course in courses.items():
        errors += _course_errors(key, course)
    return errors


def _offering_errors(key: str, offering: Any, terms_covered: set[str]) -> list[str]:
    """Errors for one ``offerings.json`` entry."""
    where = f"offerings[{key}]"
    if not isinstance(offering, dict):
        return [f"{where}: must be an object"]
    errors = []
    terms = offering.get("terms")
    if not isinstance(terms, list) or not all(isinstance(term, str) and TERM_CODE_RE.match(term) for term in terms):
        return [f"{where}: terms must be a list of valid term codes"]
    if terms != sorted(set(terms)):
        errors.append(f"{where}: terms must be ascending and unique")
    if not set(terms) <= terms_covered:
        errors.append(f"{where}: terms outside meta.termsCovered")
    counts = {season: 0 for season in SEASON_NAMES}
    for term in terms:
        counts[season_of(term)] += 1
    if offering.get("seasons") != counts:
        errors.append(f"{where}: seasons must equal the season counts of terms {counts}")
    by_term = offering.get("instructorsByTerm")
    if not isinstance(by_term, dict) or not set(by_term) <= set(terms) or not all(_is_text_list(names) for names in by_term.values()):
        errors.append(f"{where}: instructorsByTerm must map terms of this course to lists of names")
    rate = offering.get("avgFillRate")
    if rate is not None and not (_is_number(rate) and 0 <= rate <= 1):
        errors.append(f"{where}: avgFillRate must be null or between 0 and 1")
    return errors


def _offerings_errors(data: Any, terms_covered: set[str]) -> list[str]:
    """Errors for ``offerings.json``."""
    errors, offerings = _keyed("offerings", data)
    for key, offering in offerings.items():
        errors += _offering_errors(key, offering, terms_covered)
    return errors


def _node_errors(where: str, node: Any) -> list[str]:
    """Errors for one prerequisite node, recursively."""
    if not isinstance(node, dict):
        return [f"{where}: node must be an object"]
    kinds = [kind for kind in ("and", "or", "course", "raw") if kind in node]
    if len(kinds) != 1:
        return [f"{where}: node must have exactly one of and, or, course, raw"]
    kind = kinds[0]
    if kind in ("and", "or"):
        children = node[kind]
        if len(node) != 1 or not isinstance(children, list) or not children:
            return [f"{where}: {kind} must be a non-empty list and the only key"]
        return [error for index, child in enumerate(children) for error in _node_errors(f"{where}.{kind}[{index}]", child)]
    if kind == "raw":
        return [] if len(node) == 1 and isinstance(node["raw"], str) else [f"{where}: raw must be a string and the only key"]
    errors = [] if _is_canonical(node["course"]) else [f"{where}: course must be a canonical course code"]
    if not set(node) <= {"course", "minGrade", "coreq"}:
        errors.append(f"{where}: unknown course node keys")
    if "minGrade" in node and not isinstance(node["minGrade"], str):
        errors.append(f"{where}: minGrade must be a string")
    if "coreq" in node and node["coreq"] is not True:
        errors.append(f"{where}: coreq must be true when present")
    return errors


def _prereqs_errors(data: Any) -> list[str]:
    """Errors for ``prereqs.json``."""
    errors, prereqs = _keyed("prereqs", data)
    for key, node in prereqs.items():
        errors += _node_errors(f"prereqs[{key}]", node)
    return errors


def _rule_errors(where: str, rule: Any) -> list[str]:
    """Errors for one requirement rule."""
    if not isinstance(rule, dict) or rule.get("type") not in ("all", "select"):
        return [f"{where}: rule type must be all or select"]
    courses = rule.get("courses")
    if not isinstance(courses, list) or not all(_is_canonical(code) for code in courses):
        return [f"{where}: courses must be a list of canonical course codes"]
    if rule["type"] == "all":
        return []
    count, label = rule.get("count"), rule.get("label")
    errors = []
    if not _is_int(count) or not 1 <= count <= len(courses):
        errors.append(f"{where}: count must be between 1 and the number of courses")
    if not isinstance(label, str) or not label:
        errors.append(f"{where}: label must be a non-empty string")
    return errors


def _section_errors(where: str, section: Any) -> list[str]:
    """Errors for one requirement section."""
    if not isinstance(section, dict) or not isinstance(section.get("name"), str):
        return [f"{where}: section needs a string name"]
    errors = []
    if section.get("credits") is not None and not _is_int(section["credits"]):
        errors.append(f"{where}: credits must be an integer or null")
    rules = section.get("rules")
    if not isinstance(rules, list):
        return errors + [f"{where}: rules must be a list"]
    for index, rule in enumerate(rules):
        errors += _rule_errors(f"{where}.rules[{index}]", rule)
    return errors


def _program_errors(index: int, program: Any, seen: set[str]) -> list[str]:
    """Errors for one ``programs.json`` entry; ``seen`` collects ids to catch duplicates."""
    where = f"programs[{index}]"
    if not isinstance(program, dict):
        return [f"{where}: must be an object"]
    errors = [f"{where}: {field} must be a string" for field in ("id", "name", "url") if not isinstance(program.get(field), str)]
    if isinstance(program.get("id"), str):
        if program["id"] in seen:
            errors.append(f"{where}: duplicate id {program['id']!r}")
        seen.add(program["id"])
    if program.get("type") not in PROGRAM_TYPES:
        errors.append(f"{where}: type must be one of {PROGRAM_TYPES}")
    if not _is_text_list(program.get("notes")):
        errors.append(f"{where}: notes must be a list of strings")
    sections = program.get("sections")
    if not isinstance(sections, list):
        return errors + [f"{where}: sections must be a list"]
    for position, section in enumerate(sections):
        errors += _section_errors(f"{where}.sections[{position}]", section)
    return errors


def _programs_errors(data: Any) -> list[str]:
    """Errors for ``programs.json``."""
    if not isinstance(data, list):
        return ["programs: must be an array"]
    seen: set[str] = set()
    return [error for index, program in enumerate(data) for error in _program_errors(index, program, seen)]


def _professor_errors(name: str, professor: Any) -> list[str]:
    """Errors for one ``professors.json`` entry."""
    where = f"professors[{name}]"
    if not isinstance(professor, dict):
        return [f"{where}: must be an object"]
    errors = [f"{where}: {field} must be a string" for field in PROFESSOR_TEXT if not isinstance(professor.get(field), str)]
    if not _is_int(professor.get("legacyId")):
        errors.append(f"{where}: legacyId must be an integer")
    num_ratings = professor.get("numRatings")
    if not _is_int(num_ratings) or num_ratings < 0:
        errors.append(f"{where}: numRatings must be an integer >= 0")
    for field in PROFESSOR_NUMBERS:
        value = professor.get(field)
        if value is None:
            continue
        if not _is_number(value) or round(value, 1) != value:
            errors.append(f"{where}: {field} must be null or a number with at most 1 decimal")
        elif num_ratings == 0:
            errors.append(f"{where}: {field} must be null when numRatings is 0")
    return errors


def _professors_errors(data: Any) -> list[str]:
    """Errors for ``professors.json``."""
    if not isinstance(data, dict):
        return ["professors: must be an object keyed by Banner name"]
    return [error for name, professor in data.items() for error in _professor_errors(name, professor)]


def _iso_timestamp(value: Any) -> bool:
    """True for an ISO 8601 timestamp string."""
    try:
        datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def _catalog_year(value: Any) -> bool:
    """True for ``YYYY-YYYY`` where the second year follows the first."""
    match = CATALOG_YEAR_RE.match(value) if isinstance(value, str) else None
    return match is not None and int(match.group(2)) == int(match.group(1)) + 1


def _meta_shape_errors(meta: Any, sample: bool) -> list[str]:
    """Errors for the scalar fields of ``meta.json``."""
    if not isinstance(meta, dict):
        return ["meta: must be an object"]
    errors = []
    if meta.get("schemaVersion") != 1 or not _is_int(meta.get("schemaVersion")):
        errors.append("meta: schemaVersion must be 1")
    if meta.get("sample") is not sample:
        errors.append(f"meta: sample must be {str(sample).lower()}")
    if not _iso_timestamp(meta.get("builtAt")):
        errors.append("meta: builtAt must be an ISO 8601 timestamp")
    if not _catalog_year(meta.get("catalogYear")):
        errors.append("meta: catalogYear must look like 2026-2027")
    terms = meta.get("termsCovered")
    if not isinstance(terms, list) or not all(isinstance(term, str) and TERM_CODE_RE.match(term) for term in terms) or terms != sorted(set(terms)):
        errors.append("meta: termsCovered must be ascending valid term codes")
    return errors


def _meta_count_errors(meta: Mapping[str, Any], files: Mapping[str, Any]) -> list[str]:
    """Errors for ``meta.counts`` against the actual file lengths."""
    counts = meta.get("counts")
    actual = {name: len(files[name]) for name in COUNTED_FILES}
    return [] if counts == actual else [f"meta: counts {counts} must equal the actual lengths {actual}"]


def _report_errors(meta: Mapping[str, Any], files: Mapping[str, Any]) -> list[str]:
    """Errors for ``meta.parseReport`` against the prerequisites and professors."""
    report = meta.get("parseReport")
    if not isinstance(report, dict):
        return ["meta: parseReport must be an object"]
    errors = []
    expected = parse_report(files["prereqs"])
    if {key: report.get(key) for key in expected} != expected:
        errors.append(f"meta: prereq parseReport fields must equal {expected}")
    failed = report.get("failedPrograms")
    if not isinstance(failed, list) or not all(isinstance(item, dict) and isinstance(item.get("url"), str) and isinstance(item.get("reason"), str) for item in failed):
        errors.append("meta: failedPrograms must be a list of {url, reason}")
    lists = [report.get("unmatchedProfessors"), report.get("ambiguousProfessors")]
    if not all(_is_text_list(names) for names in lists):
        return errors + ["meta: unmatchedProfessors and ambiguousProfessors must be lists of strings"]
    unaccounted = set(lists[0]) | set(lists[1])
    professors = set(files["professors"])
    if professors & unaccounted:
        errors.append("meta: professors must not also be unmatched or ambiguous")
    if not set(instructor_names(files["offerings"])) <= professors | unaccounted:
        errors.append("meta: every instructor must be in professors, unmatchedProfessors or ambiguousProfessors")
    return errors


def validate_dataset(files: Mapping[str, Any], *, sample: bool = False) -> list[str]:
    """Return every contract violation in ``files`` (name without extension -> parsed JSON)."""
    missing = [name for name in DATASET_FILES if name not in files]
    if missing:
        return [f"missing files: {', '.join(missing)}"]
    meta = files["meta"]
    terms_covered = set(meta["termsCovered"]) if isinstance(meta, dict) and isinstance(meta.get("termsCovered"), list) else set()
    errors = _meta_shape_errors(meta, sample)
    for name, check in (
        ("courses", _courses_errors),
        ("prereqs", _prereqs_errors),
        ("programs", _programs_errors),
        ("professors", _professors_errors),
    ):
        errors += check(files[name])
    errors += _offerings_errors(files["offerings"], terms_covered)
    if errors:
        return errors
    return _meta_count_errors(meta, files) + _report_errors(meta, files)


def _leaf_codes(node: Mapping[str, Any]) -> set[str]:
    """Course codes referenced by a prerequisite tree."""
    for kind in ("and", "or"):
        if kind in node:
            return {code for child in node[kind] for code in _leaf_codes(child)}
    return {node["course"]} if "course" in node else set()


def dataset_warnings(files: Mapping[str, Any]) -> list[str]:
    """Cross-file references to courses missing from ``courses.json`` (real data may have these)."""
    known = set(files["courses"])
    program_codes = {code for program in files["programs"] for section in program["sections"] for rule in section["rules"] for code in rule["courses"]}
    prereq_codes = {code for node in files["prereqs"].values() for code in _leaf_codes(node)}
    checks = (
        ("offerings", set(files["offerings"])),
        ("program", program_codes),
        ("prereq", prereq_codes),
    )
    return [f"{len(codes - known)} {label} course codes not in courses.json" for label, codes in checks if codes - known]


def load_dataset_dir(directory: Path) -> dict[str, Any]:
    """Read the six dataset files from ``directory``; raises OSError or ValueError when unreadable."""
    return {name: json.loads((directory / f"{name}.json").read_text(encoding="utf-8")) for name in DATASET_FILES}


def main(argv: Sequence[str] | None = None) -> int:
    """Validate a dataset directory; exit 0 when valid, 1 otherwise."""
    parser = argparse.ArgumentParser(description="Validate generated dataset files against the data contract.")
    parser.add_argument("--dir", type=Path, default=DATA_DIR)
    parser.add_argument("--sample", action="store_true", help="expect meta.sample to be true")
    args = parser.parse_args(argv)
    try:
        errors = validate_dataset(load_dataset_dir(args.dir), sample=args.sample)
    except (OSError, ValueError) as error:
        errors = [f"cannot read dataset: {error}"]
    for error in errors:
        print(error)
    print(f"{len(errors)} errors" if errors else f"{args.dir} is valid")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
