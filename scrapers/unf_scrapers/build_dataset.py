"""Regenerate every JSON file the web app reads, in one validated, all-or-nothing run.

Exit codes: 0 written; 1 fatal stage error, contract violation, or (with an existing dataset in
the output directory) a sharp count shrink, failed programs or RMP lookups, or an unreadable
meta.json, unless ``--force`` (nothing written); 2 usage error; 3 written, but some programs or
RMP lookups failed (first run, or ``--force``).
Responses are cached forever: delete ``scrapers/.cache`` (or use ``--offline`` to forbid the
network) to control refreshes.
"""

import argparse
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from unf_scrapers import dataset_contract
from unf_scrapers.banner_source import Term
from unf_scrapers.catalog_source import CATALOG_YEAR, fetch_raw_courses, is_catalog_year, map_courses
from unf_scrapers.degree_requirements import ProgramsResult, fetch_programs
from unf_scrapers.http_client import DEFAULT_CACHE_DIR, HttpClient
from unf_scrapers.json_output import DATA_DIR, PARTIAL_FAILURE_EXIT_CODE, write_json_files
from unf_scrapers.offering_history import DEFAULT_TERM_COUNT, fetch_offerings
from unf_scrapers.prereq_parser import build_prereqs, parse_report
from unf_scrapers.rmp_source import (
    LOOKUP_ERRORS,
    RMP_MIN_INTERVAL,
    MatchResult,
    departments_by_instructor,
    find_school_id,
    instructor_names,
    match_professors,
    match_report,
    print_match_summary,
)

MIN_KEEP_RATIO = 0.8
MAX_LISTED_NAMES = 30
MAX_LISTED_ERRORS = 20


class BuildError(Exception):
    """A pipeline stage failed in a way that makes the whole dataset unusable."""

    def __init__(self, stage: str, message: str) -> None:
        """Remember which stage failed and why."""
        super().__init__(f"{stage}: {message}")
        self.stage = stage
        self.message = message


@dataclass(frozen=True)
class BuildOptions:
    """Command-line choices for one build."""

    out_dir: Path
    catalog_year: str
    term_count: int
    skip_rmp: bool
    offline: bool
    cache_dir: Path
    force: bool


@dataclass(frozen=True)
class BuildResult:
    """The generated payloads (file name without extension -> JSON data) plus run details."""

    files: dict[str, Any]
    skipped_courses: int
    programs: ProgramsResult
    match: MatchResult | None

    @property
    def partial(self) -> bool:
        """True when some program pages or RMP lookups failed."""
        return bool(self.programs.failed) or (self.match is not None and bool(self.match.failed))


def catalog_year_arg(text: str) -> str:
    """Argparse type: ``YYYY-YYYY`` where the second year is the first plus one."""
    if not is_catalog_year(text):
        raise argparse.ArgumentTypeError("must look like 2026-2027")
    return text


def term_count_arg(text: str) -> int:
    """Argparse type: an integer of at least 1."""
    try:
        count = int(text)
    except ValueError:
        count = 0
    if count < 1:
        raise argparse.ArgumentTypeError("must be an integer >= 1")
    return count


def parse_args(argv: Sequence[str] | None = None) -> BuildOptions:
    """Parse the command line; exits with status 2 on bad usage."""
    parser = argparse.ArgumentParser(description="Regenerate every dataset JSON file the web app reads.")
    parser.add_argument("--out", type=Path, default=DATA_DIR, help="output directory (default: web/public/data)")
    parser.add_argument("--catalog-year", type=catalog_year_arg, default=CATALOG_YEAR)
    parser.add_argument("--terms", type=term_count_arg, default=DEFAULT_TERM_COUNT, help="number of recent Banner terms")
    parser.add_argument("--skip-rmp", action="store_true", help="keep the existing professors.json instead of querying RMP")
    parser.add_argument("--offline", action="store_true", help="use only cached responses; never touch the network")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--force", action="store_true", help="write over an existing dataset despite a sharp shrink, failed programs or RMP lookups, or an unreadable meta.json")
    args = parser.parse_args(argv)
    if args.out.resolve() == (DATA_DIR / "sample").resolve():
        parser.error("--out must not be the sample fixtures directory")
    return BuildOptions(args.out, args.catalog_year, args.terms, args.skip_rmp, args.offline, args.cache_dir, args.force)


def utc_now() -> str:
    """The current UTC time as ``2026-12-16T12:00:00Z``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def stage_errors(stage: str) -> Iterator[None]:
    """Turn fetch, parse and file errors inside the block into a ``BuildError`` for ``stage``."""
    try:
        yield
    except (*LOOKUP_ERRORS, OSError) as error:
        raise BuildError(stage, str(error)) from error


def build_courses(client: HttpClient, catalog_year: str) -> tuple[dict[str, Any], int]:
    """Fetch the catalog; return ``courses.json`` content and the number of skipped records."""
    with stage_errors("catalog"):
        raw_records = fetch_raw_courses(client, catalog_year)
    with stage_errors("catalog"):
        courses = map_courses(raw_records)
    if not courses:
        raise BuildError("catalog", "no valid courses")
    return {course.code: course.to_json() for course in courses}, len(raw_records) - len(courses)


def build_offerings(client: HttpClient, term_count: int) -> tuple[list[Term], dict[str, Any]]:
    """Fetch Banner history; return the terms covered and ``offerings.json`` content."""
    with stage_errors("offerings"):
        terms, offerings = fetch_offerings(client, term_count)
    if not offerings:
        raise BuildError("offerings", "no course sections found")
    return terms, {code: offering.to_json() for code, offering in offerings.items()}


def build_professors(
    client: HttpClient, offerings: Mapping[str, Any], courses: Mapping[str, Any]
) -> tuple[dict[str, Any], MatchResult]:
    """Match instructors to RateMyProfessors; return ``professors.json`` content and the match result."""
    names = instructor_names(offerings)
    if not names:
        raise BuildError("professors", "no instructors in the offerings; rerun with --skip-rmp")
    try:
        school_id = find_school_id(client)
    except LOOKUP_ERRORS as error:
        raise BuildError("professors", f"{error}; rerun with --skip-rmp") from error
    result = match_professors(client, school_id, names, departments_by_instructor(offerings, courses))
    if not result.matched:
        raise BuildError("professors", "no instructor matched on RateMyProfessors; rerun with --skip-rmp")
    return {name: result.matched[name].to_json() for name in sorted(result.matched)}, result


def read_previous(path: Path, stage: str) -> Any | None:
    """Load a JSON file from an earlier build; None when absent, ``BuildError`` when unreadable."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BuildError(stage, f"cannot read existing {path.name}: {error}") from error


def reuse_professors(out_dir: Path, names: Sequence[str]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Keep ``out_dir``'s professors.json and recompute the unmatched/ambiguous report for ``names``."""
    professors = read_previous(out_dir / "professors.json", "professors")
    previous = read_previous(out_dir / "meta.json", "professors")
    report = previous.get("parseReport", {}) if isinstance(previous, dict) else {}
    previous_ambiguous = report.get("ambiguousProfessors", []) if isinstance(report, dict) else None
    if professors is None:
        professors = {}
    if not isinstance(professors, dict) or not isinstance(previous_ambiguous, list) or not (previous is None or isinstance(previous, dict)):
        raise BuildError("professors", "existing professors.json or meta.json has an unexpected shape; delete it or run without --skip-rmp")
    ambiguous = (set(previous_ambiguous) & set(names)) - set(professors)
    unmatched = set(names) - set(professors) - ambiguous
    return professors, {"unmatchedProfessors": sorted(unmatched), "ambiguousProfessors": sorted(ambiguous)}


def build_meta(
    catalog_year: str,
    terms: Sequence[Term],
    payloads: Mapping[str, Any],
    professor_report: Mapping[str, list[str]],
    programs: ProgramsResult,
) -> dict[str, Any]:
    """Assemble ``meta.json`` from the other five payloads."""
    return {
        "schemaVersion": 1,
        "sample": False,
        "builtAt": utc_now(),
        "catalogYear": catalog_year,
        "termsCovered": sorted(term.code for term in terms),
        "counts": {name: len(payloads[name]) for name in dataset_contract.COUNTED_FILES},
        "parseReport": {
            **parse_report(payloads["prereqs"]),
            "unmatchedProfessors": sorted(professor_report["unmatchedProfessors"]),
            "ambiguousProfessors": sorted(professor_report["ambiguousProfessors"]),
            "failedPrograms": [{"url": failure.url, "reason": failure.reason} for failure in programs.failed],
        },
    }


def build_program_files(client: HttpClient) -> tuple[ProgramsResult, list[dict[str, Any]]]:
    """Fetch every program page; return the raw result and ``programs.json`` content."""
    with stage_errors("programs"):
        result = fetch_programs(client)
    if not result.programs:
        raise BuildError("programs", "no program page could be parsed")
    return result, [program.to_json() for program in result.programs]


def build(options: BuildOptions) -> BuildResult:
    """Run the whole pipeline in memory; raises ``BuildError`` when a stage cannot produce usable data."""
    with (
        closing(HttpClient(cache_dir=options.cache_dir, offline=options.offline)) as client,
        closing(HttpClient(cache_dir=options.cache_dir, offline=options.offline, min_interval=RMP_MIN_INTERVAL)) as rmp_client,
    ):
        courses, skipped = build_courses(client, options.catalog_year)
        terms, offerings = build_offerings(client, options.term_count)
        with stage_errors("prereqs"):
            prereqs = build_prereqs({code: course["description"] for code, course in courses.items()}, None)
        if not prereqs:
            raise BuildError("prereqs", "no prerequisites found in the catalog descriptions")
        programs, programs_json = build_program_files(client)
        match: MatchResult | None = None
        if options.skip_rmp:
            professors, report = reuse_professors(options.out_dir, instructor_names(offerings))
        else:
            professors, match = build_professors(rmp_client, offerings, courses)
            report = match_report(match)
    payloads = {"courses": courses, "offerings": offerings, "prereqs": prereqs, "programs": programs_json, "professors": professors}
    meta = build_meta(options.catalog_year, terms, payloads, report, programs)
    return BuildResult({**payloads, "meta": meta}, skipped, programs, match)


def shrink_errors(previous_meta: Any, meta: Mapping[str, Any]) -> list[str]:
    """Describe every count that fell below ``MIN_KEEP_RATIO`` of the previous build's count.

    A previous meta without usable counts is itself reported, since it cannot be compared.
    """
    if previous_meta is None:
        return []
    previous_counts = previous_meta.get("counts") if isinstance(previous_meta, dict) else None
    if not isinstance(previous_counts, dict):
        return ["existing meta.json has no usable counts to compare against"]
    return [
        f"{name} shrank from {before} to {meta['counts'][name]}"
        for name, before in previous_counts.items()
        if name in meta["counts"] and isinstance(before, int) and meta["counts"][name] < MIN_KEEP_RATIO * before
    ]


def partial_failures(result: BuildResult) -> list[str]:
    """Describe each failed program page and RMP lookup."""
    failures = [f"program {failure.url}: {failure.reason}" for failure in result.programs.failed]
    if result.match is not None:
        failures += [f"RMP lookup failed for {name}" for name in result.match.failed]
    return failures


def _print_names(label: str, names: Sequence[str]) -> None:
    """Print up to ``MAX_LISTED_NAMES`` names, then how many were left out."""
    if not names:
        return
    print(f"{label}: {'; '.join(names[:MAX_LISTED_NAMES])}")
    if len(names) > MAX_LISTED_NAMES:
        print(f"  ... and {len(names) - MAX_LISTED_NAMES} more (see meta.json)")


def print_summary(result: BuildResult, warnings: Sequence[str], out_dir: Path) -> None:
    """Print counts, prerequisite parse rate, failed programs, professor matching and warnings."""
    meta = result.files["meta"]
    report = meta["parseReport"]
    terms = meta["termsCovered"]
    print(f"Catalog {meta['catalogYear']}: {meta['counts']['courses']} courses ({result.skipped_courses} skipped)")
    span = f" ({terms[0]} to {terms[-1]})" if terms else ""
    print(f"Offerings: {meta['counts']['offerings']} courses over {len(terms)} terms{span}")
    print(
        f"Prereqs: {meta['counts']['prereqs']} trees, {report['prereqsParsed']} fully parsed "
        f"({report['prereqParseRate']:.1%}), {report['prereqsRaw']} with raw text"
    )
    print(f"Programs: {meta['counts']['programs']} parsed, {len(result.programs.failed)} failed, {result.programs.skipped} skipped")
    for failure in result.programs.failed:
        print(f"FAILED {failure.url}: {failure.reason}")
    if result.match is None:
        print(f"RMP skipped: kept {meta['counts']['professors']} existing professors")
        _print_names("Ambiguous professors", report["ambiguousProfessors"])
    else:
        print_match_summary(result.match, len(instructor_names(result.files["offerings"])))
    _print_names("Unmatched professors", report["unmatchedProfessors"])
    for warning in warnings:
        print(f"Warning: {warning}")
    print(f"Wrote {len(result.files)} files to {out_dir}")


def _refuse(reason: str) -> int:
    """Report that nothing was written and return the fatal exit code."""
    print(f"Nothing written: {reason}")
    return 1


def _blockers(options: BuildOptions, result: BuildResult) -> list[str]:
    """Reasons not to replace an existing dataset: sharp shrinkage, an unreadable meta.json or partial failures."""
    try:
        problems = shrink_errors(read_previous(options.out_dir / "meta.json", "meta"), result.files["meta"])
    except BuildError as error:
        problems = [error.message]
    has_previous = any((options.out_dir / f"{name}.json").exists() for name in dataset_contract.DATASET_FILES)
    return problems + (partial_failures(result) if has_previous else [])


def main(argv: Sequence[str] | None = None) -> int:
    """Build, validate and write the dataset; see the module docstring for exit codes."""
    options = parse_args(argv)
    try:
        result = build(options)
    except BuildError as error:
        print(f"Build failed at {error.stage}: {error.message}; nothing written")
        return 1
    errors = dataset_contract.validate_dataset(result.files)
    if errors:
        print("\n".join(errors[:MAX_LISTED_ERRORS]))
        return _refuse(f"{len(errors)} contract violations")
    blockers = _blockers(options, result)
    if blockers and not options.force:
        print("\n".join(blockers))
        return _refuse("the new build looks worse than the existing dataset; fix the cause or rerun with --force")
    try:
        write_json_files(options.out_dir, {f"{name}.json": data for name, data in result.files.items()})
    except OSError as error:
        print(f"Build failed at write: {error}; temp files removed, files not yet renamed are unchanged")
        return 1
    print_summary(result, dataset_contract.dataset_warnings(result.files), options.out_dir)
    return PARTIAL_FAILURE_EXIT_CODE if result.partial else 0


if __name__ == "__main__":
    raise SystemExit(main())
