"""Attach RateMyProfessors ratings to Banner instructors via RMP's GraphQL endpoint.

Build-time only (CLI), never from the browser. Requests go through ``HttpClient`` with a 2 second
pace and an on-disk cache, so a re-run is free: delete ``scrapers/.cache`` to refresh ratings.

Matching is conservative: a Banner ``"Last, First M."`` is attached to an RMP profile only when the
last names agree and exactly one profile fits best. Anything doubtful is reported as ambiguous or
unmatched instead of guessed. Departments never create a match on their own: they break ties,
promote an initial-only first-name match, and are required for compound last-name matches.
"""

import argparse
import json
import logging
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from unf_scrapers.http_client import FetchError, HttpClient, HttpResponse
from unf_scrapers.json_output import DATA_DIR, write_json

GRAPHQL_URL = "https://www.ratemyprofessors.com/graphql"
SCHOOL_NAME = "University of North Florida"
SCHOOL_STATE = "FL"
# RMP's public web client sends this placeholder credential with every request.
AUTH_HEADERS = {"Authorization": "Basic dGVzdDp0ZXN0"}
PAGE_SIZE = 20
RMP_MIN_INTERVAL = 2.0
PARTIAL_FAILURE_EXIT_CODE = 3
MAX_PAGES = 50
# Words too common across departments to show that two department names are the same field.
DEPARTMENT_STOPWORDS = frozenset(
    {
        "and", "of", "the", "school", "college", "department", "division", "institute",
        "science", "sciences", "studies", "engineering", "education", "health", "arts",
        "applied", "general", "technology", "management", "systems",
    }
)
# Failures of one lookup that must not abort the run: network, rejected body, unexpected shape.
LOOKUP_ERRORS = (FetchError, ValueError, KeyError, TypeError)

SCHOOL_QUERY = """
query SchoolSearch($query: SchoolSearchQuery!) {
  newSearch {
    schools(query: $query) {
      edges { node { id legacyId name city state } }
    }
  }
}
"""

TEACHER_QUERY = """
query TeacherSearch($query: TeacherSearchQuery!, $first: Int, $after: String) {
  newSearch {
    teachers(query: $query, first: $first, after: $after) {
      didFallback
      pageInfo { hasNextPage endCursor }
      edges {
        node {
          id legacyId firstName lastName department
          avgRating avgDifficulty numRatings wouldTakeAgainPercent
          school { id }
        }
      }
    }
  }
}
"""

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BannerName:
    """A Banner display name split into last name and first name."""

    last: str
    first: str


@dataclass(frozen=True)
class RmpTeacher:
    """One RateMyProfessors profile with its rating summary."""

    rmp_id: str
    legacy_id: int
    first_name: str
    last_name: str
    department: str
    avg_rating: float | None
    avg_difficulty: float | None
    num_ratings: int
    would_take_again_percent: float | None

    def to_json(self) -> dict[str, Any]:
        """Return the camelCase ``Professor`` shape used by ``professors.json``."""
        return {
            "rmpId": self.rmp_id,
            "legacyId": self.legacy_id,
            "firstName": self.first_name,
            "lastName": self.last_name,
            "department": self.department,
            "avgRating": self.avg_rating,
            "avgDifficulty": self.avg_difficulty,
            "numRatings": self.num_ratings,
            "wouldTakeAgainPercent": self.would_take_again_percent,
        }


@dataclass(frozen=True)
class Ambiguous:
    """Several equally plausible profiles (or one that is too weak to trust) for a name."""

    candidates: tuple[RmpTeacher, ...]


@dataclass(frozen=True)
class MatchResult:
    """Every Banner name lands in exactly one of matched, unmatched or ambiguous.

    ``failed`` names (their lookup errored) are also listed in ``unmatched``.
    """

    matched: dict[str, RmpTeacher]
    unmatched: tuple[str, ...]
    ambiguous: dict[str, tuple[int, ...]]
    failed: tuple[str, ...]


def normalize_name(text: str) -> str:
    """Casefold, strip accents and keep only letters and digits."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in decomposed if char.isalnum())


def parse_banner_name(display_name: str) -> BannerName | None:
    """Split ``"Last, First M."`` on the first comma; None without a comma or a real first name.

    Single-letter tokens (middle initials) are skipped when looking for the first name.
    """
    last, comma, rest = display_name.partition(",")
    if not comma or not last.strip():
        return None
    first = next((token for token in rest.split() if len(token.strip(".")) > 1), None)
    if first is None:
        return None
    return BannerName(last.strip(), first.strip("."))


def require_graphql_data(response: HttpResponse) -> None:
    """Reject a GraphQL body with ``errors`` or without ``data`` so it is never cached."""
    body = response.json()
    if not isinstance(body, dict) or body.get("errors") or body.get("data") is None:
        raise ValueError(f"GraphQL response rejected: {response.text[:200]}")


def graphql(client: HttpClient, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
    """POST one GraphQL query and return its ``data`` object."""
    response = client.post(
        GRAPHQL_URL,
        json_body={"query": query, "variables": variables},
        headers=AUTH_HEADERS,
        validate=require_graphql_data,
    )
    return response.json()["data"]


def find_school_id(client: HttpClient, name: str = SCHOOL_NAME, state: str = SCHOOL_STATE) -> str:
    """Return the id of the school named exactly ``name`` in ``state``; ValueError unless exactly one."""
    data = graphql(client, SCHOOL_QUERY, {"query": {"text": name}})
    nodes = [edge["node"] for edge in data["newSearch"]["schools"]["edges"]]
    ids = [node["id"] for node in nodes if node["name"] == name and node["state"] == state]
    if len(ids) != 1:
        raise ValueError(f"Expected exactly one school named {name!r} in {state}, found {len(ids)}")
    return ids[0]


def _clean_number(value: float | None, num_ratings: int) -> float | None:
    """Round to 1 decimal; RMP's -1 sentinel and unrated profiles become None."""
    if value is None or value < 0 or num_ratings == 0:
        return None
    return round(value, 1)


def parse_teacher(node: Mapping[str, Any]) -> RmpTeacher:
    """Convert a GraphQL teacher node into an ``RmpTeacher``."""
    num_ratings = node["numRatings"]
    return RmpTeacher(
        rmp_id=node["id"],
        legacy_id=node["legacyId"],
        first_name=node["firstName"],
        last_name=node["lastName"],
        department=node.get("department") or "",
        avg_rating=_clean_number(node["avgRating"], num_ratings),
        avg_difficulty=_clean_number(node["avgDifficulty"], num_ratings),
        num_ratings=num_ratings,
        would_take_again_percent=_clean_number(node["wouldTakeAgainPercent"], num_ratings),
    )


def search_teachers(client: HttpClient, school_id: str, last_name: str) -> list[RmpTeacher]:
    """Return every teacher at ``school_id`` that RMP finds for ``last_name``, across all pages.

    A ``didFallback`` page means RMP ignored the school filter, so its teachers are discarded.
    Paging stops when the cursor is missing or does not advance, and after ``MAX_PAGES`` pages.
    """
    teachers: dict[str, RmpTeacher] = {}
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        variables = {"query": {"text": last_name, "schoolID": school_id}, "first": PAGE_SIZE, "after": cursor}
        page = graphql(client, TEACHER_QUERY, variables)["newSearch"]["teachers"]
        if page["didFallback"]:
            break
        for edge in page["edges"]:
            if edge["node"]["school"]["id"] == school_id:
                found = parse_teacher(edge["node"])
                teachers[found.rmp_id] = found
        next_cursor = page["pageInfo"]["endCursor"]
        if not page["pageInfo"]["hasNextPage"] or next_cursor is None or next_cursor == cursor:
            break
        cursor = next_cursor
    return list(teachers.values())


def first_name_tier(banner_first: str, rmp_first: str) -> int:
    """Score first names: 3 exact, 2 one is a prefix of the other (>= 3 letters), 1 same initial, else 0."""
    left, right = normalize_name(banner_first), normalize_name(rmp_first)
    if not left or not right:
        return 0
    if left == right:
        return 3
    if right.startswith(left) and len(left) >= 3 or left.startswith(right) and len(right) >= 3:
        return 2
    return 1 if left[0] == right[0] else 0


def _last_name_parts(last_name: str) -> set[str]:
    """Normalized hyphen/space-separated parts of a last name."""
    return {normalize_name(part) for part in re.split(r"[-\s]+", last_name)} - {""}


def last_name_penalty(banner: BannerName, teacher: RmpTeacher) -> int | None:
    """0 for equal last names, 1 when one is a part of the other's compound name, else None."""
    banner_last, teacher_last = normalize_name(banner.last), normalize_name(teacher.last_name)
    if banner_last == teacher_last:
        return 0
    if banner_last in _last_name_parts(teacher.last_name) or teacher_last in _last_name_parts(banner.last):
        return 1
    return None


def candidate_tier(banner: BannerName, teacher: RmpTeacher) -> int:
    """Combined fit of ``teacher`` for ``banner`` (0 = reject).

    Equal last names keep the first-name tier; a compound last-name match
    (``Garcia`` vs ``Garcia-Lopez``) lowers it by one.
    """
    penalty = last_name_penalty(banner, teacher)
    if penalty is None:
        return 0
    return max(0, first_name_tier(banner.first, teacher.first_name) - penalty)


def department_overlap(left: str, right: str) -> bool:
    """Whether two department names are the same field.

    Equal names always overlap. Otherwise compares words outside ``DEPARTMENT_STOPWORDS``: two must be shared, or one if a name has
    only one (``Computing`` vs ``School of Computing``). Names that differ only by generic
    words (``Computer Science`` vs ``Political Science``) do not overlap.
    """

    def words(text: str) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", text.casefold())) - DEPARTMENT_STOPWORDS

    if left.casefold() == right.casefold():
        return True
    left_words, right_words = words(left), words(right)
    needed = min(2, len(left_words), len(right_words))
    return needed > 0 and len(left_words & right_words) >= needed


def _overlaps_any(teacher: RmpTeacher, departments: Iterable[str]) -> bool:
    """Whether ``teacher``'s department overlaps any of ``departments``."""
    return any(department_overlap(teacher.department, own) for own in departments)


def match_name(banner: BannerName, candidates: Iterable[RmpTeacher], departments: Iterable[str]) -> RmpTeacher | Ambiguous | None:
    """Pick the profile for ``banner`` among ``candidates``, or report it ambiguous or absent.

    Takes the best first-name tier. A compound last-name match counts only with a department
    overlap. A lone candidate matches, unless it only shares an initial and no department. With
    several, exactly one department overlap decides; otherwise ambiguous.
    """
    departments = list(departments)
    candidates = [
        teacher
        for teacher in candidates
        if last_name_penalty(banner, teacher) != 1 or _overlaps_any(teacher, departments)
    ]
    scored = [(candidate_tier(banner, teacher), teacher) for teacher in candidates]
    scored = [(tier, teacher) for tier, teacher in scored if tier >= 1]
    if not scored:
        return None
    best = max(tier for tier, _ in scored)
    top = tuple(teacher for tier, teacher in scored if tier == best)
    overlapping = tuple(teacher for teacher in top if _overlaps_any(teacher, departments))
    if len(top) == 1:
        return top[0] if best > 1 or overlapping else Ambiguous(top)
    return overlapping[0] if len(overlapping) == 1 else Ambiguous(top)


def resolve_conflicts(
    matched: Mapping[str, RmpTeacher], names: Mapping[str, BannerName]
) -> tuple[dict[str, RmpTeacher], dict[str, tuple[int, ...]]]:
    """Resolve Banner names that claim the same RMP profile.

    The single claim with the highest tier keeps it; on a tie, or for the losers, the names turn ambiguous.
    """
    claims: dict[str, list[str]] = defaultdict(list)
    for name, teacher in matched.items():
        claims[teacher.rmp_id].append(name)
    kept: dict[str, RmpTeacher] = {}
    ambiguous: dict[str, tuple[int, ...]] = {}
    for claimants in claims.values():
        tiers = {name: candidate_tier(names[name], matched[name]) for name in claimants}
        best = max(tiers.values())
        winners = [name for name in claimants if tiers[name] == best]
        for name in claimants:
            if name in winners and len(winners) == 1:
                kept[name] = matched[name]
            else:
                ambiguous[name] = (matched[name].legacy_id,)
    return kept, ambiguous


def match_professors(
    client: HttpClient,
    school_id: str,
    names: Iterable[str],
    departments_by_name: Mapping[str, Iterable[str]],
) -> MatchResult:
    """Match Banner display names to RMP profiles, one search per distinct last name."""
    parsed: dict[str, BannerName] = {}
    unmatched: set[str] = set()
    for name in names:
        banner = parse_banner_name(name)
        if banner is None:
            unmatched.add(name)
        else:
            parsed[name] = banner
    by_last: dict[str, list[str]] = defaultdict(list)
    for name, banner in parsed.items():
        by_last[normalize_name(banner.last)].append(name)

    matched: dict[str, RmpTeacher] = {}
    ambiguous: dict[str, tuple[int, ...]] = {}
    failed: set[str] = set()
    for group in by_last.values():
        try:
            candidates = search_teachers(client, school_id, parsed[group[0]].last)
        except LOOKUP_ERRORS as error:
            logger.warning(
                "RMP lookup failed for %r: %s (delete scrapers/.cache if this persists)", parsed[group[0]].last, error
            )
            failed.update(group)
            continue
        for name in group:
            decision = match_name(parsed[name], candidates, departments_by_name.get(name, ()))
            if isinstance(decision, RmpTeacher):
                matched[name] = decision
            elif isinstance(decision, Ambiguous):
                ambiguous[name] = tuple(sorted(teacher.legacy_id for teacher in decision.candidates))
            else:
                unmatched.add(name)
    matched, conflicted = resolve_conflicts(matched, parsed)
    ambiguous.update(conflicted)
    return MatchResult(matched, tuple(sorted(unmatched | failed)), dict(sorted(ambiguous.items())), tuple(sorted(failed)))


def instructor_names(offerings: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Sorted distinct instructor names across every course and term of ``offerings.json``."""
    return sorted({name for offering in offerings.values() for names in offering["instructorsByTerm"].values() for name in names})


def departments_by_instructor(
    offerings: Mapping[str, Mapping[str, Any]], courses: Mapping[str, Mapping[str, Any]]
) -> dict[str, set[str]]:
    """Departments of the courses each instructor taught, taken from ``courses.json``."""
    departments: dict[str, set[str]] = defaultdict(set)
    for code, offering in offerings.items():
        department = courses.get(code, {}).get("department")
        for names in offering["instructorsByTerm"].values():
            for name in names:
                if department:
                    departments[name].add(department)
    return dict(departments)


def match_report(result: MatchResult) -> dict[str, list[str]]:
    """The ``ParseReport`` fields for professors: unmatched and ambiguous Banner names."""
    return {"unmatchedProfessors": list(result.unmatched), "ambiguousProfessors": list(result.ambiguous)}


def _read_json(path: Path) -> Any:
    """Load a JSON file."""
    return json.loads(path.read_text(encoding="utf-8"))


def print_match_summary(result: MatchResult, total: int) -> None:
    """Print match counts, the match rate and each ambiguous name with its candidates."""
    print(
        f"{total} instructors: {len(result.matched)} matched, {len(result.unmatched)} unmatched, "
        f"{len(result.ambiguous)} ambiguous, {len(result.failed)} failed lookups"
    )
    print(f"Match rate: {len(result.matched) / total:.1%}" if total else "Match rate: n/a")
    for name, legacy_ids in result.ambiguous.items():
        print(f"  ambiguous: {name} -> legacyIds {', '.join(map(str, legacy_ids))}")


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``professors.json`` for the instructors in ``offerings.json``.

    Exit codes: 0 ok; 2 an explicit --courses file is missing; 1 no instructors, school not found, or nothing matched; 3 some lookups failed
    (or all of them, when nothing matched). On exit 1, or 3 with nothing matched, no file is written,
    so a previous ``professors.json`` stays untouched.

    Responses are cached forever: delete ``scrapers/.cache`` to refresh ratings.
    """
    parser = argparse.ArgumentParser(description="Match Banner instructors to RateMyProfessors.")
    parser.add_argument("--offerings", type=Path, default=DATA_DIR / "offerings.json")
    parser.add_argument("--courses", type=Path, help="courses.json for department tie-breaks (default: the data dir's, if present)")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "professors.json")
    parser.add_argument("--report", type=Path, help="write unmatched/ambiguous names here")
    parser.add_argument("--school-id", help="skip the school lookup")
    args = parser.parse_args(argv)
    offerings = _read_json(args.offerings)
    if args.courses and not args.courses.exists():
        print(f"--courses file not found: {args.courses}")
        return 2
    courses_path = args.courses or DATA_DIR / "courses.json"
    courses = _read_json(courses_path) if courses_path.exists() else {}
    names = instructor_names(offerings)
    if not names:
        print(f"No instructors in {args.offerings}; nothing written")
        return 1
    with closing(HttpClient(min_interval=RMP_MIN_INTERVAL)) as client:
        try:
            school_id = args.school_id or find_school_id(client)
        except LOOKUP_ERRORS as error:
            print(f"School not found: {error}")
            return 1
        result = match_professors(client, school_id, names, departments_by_instructor(offerings, courses))
    if not result.matched:
        print_match_summary(result, len(names))
        print("Nothing matched; professors.json left untouched")
        return PARTIAL_FAILURE_EXIT_CODE if result.failed else 1
    write_json(args.out, {name: result.matched[name].to_json() for name in sorted(result.matched)})
    if args.report:
        write_json(args.report, match_report(result))
    print_match_summary(result, len(names))
    return PARTIAL_FAILURE_EXIT_CODE if result.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
