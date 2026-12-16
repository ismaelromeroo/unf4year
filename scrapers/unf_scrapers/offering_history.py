"""Aggregate Banner sections into per-course offering history (seasons, instructors, fill rate).

``avgFillRate`` pools enrollment over capacity (sum of ``enrollment`` / sum of ``maximumEnrollment``)
across a course's sections in finished (View Only) terms only, capped at 1.0 and rounded to 2 decimals.
It is null when no finished term has capacity. Responses are cached forever, so an unfinished term
stays stale until ``scrapers/.cache`` is deleted.
"""

import argparse
import logging
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from unf_scrapers import course_code
from unf_scrapers.banner_source import SEASONS, Section, Term, fetch_term_sections, fetch_terms, recent_terms
from unf_scrapers.http_client import HttpClient
from unf_scrapers.json_output import DATA_DIR, write_json

DEFAULT_TERM_COUNT = 12

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Offering:
    """How a course has been offered: terms it ran, season counts, instructors, fill rate."""

    terms: tuple[str, ...]
    seasons: dict[str, int]
    instructors_by_term: dict[str, list[str]]
    avg_fill_rate: float | None

    def to_json(self) -> dict[str, Any]:
        """Return the camelCase JSON form used by ``offerings.json``."""
        return {
            "terms": list(self.terms),
            "seasons": self.seasons,
            "instructorsByTerm": self.instructors_by_term,
            "avgFillRate": self.avg_fill_rate,
        }


def season_of(term: str) -> str:
    """Return ``spring``, ``summer`` or ``fall`` for a term code; raises on an unknown suffix."""
    season = SEASONS.get(term[-2:])
    if season is None:
        raise ValueError(f"Unknown term code: {term!r}")
    return season


def fill_rate(sections: Iterable[Section]) -> float | None:
    """Return total enrollment over total capacity (capped at 1, 2 decimals); None without capacity."""
    with_capacity = [section for section in sections if section.capacity > 0]
    capacity = sum(section.capacity for section in with_capacity)
    if capacity == 0:
        return None
    return round(min(1.0, sum(section.enrollment for section in with_capacity) / capacity), 2)


def build_offering(sections: list[Section], fill_rate_terms: Collection[str]) -> Offering:
    """Summarize one course's sections; fill rate only counts sections in ``fill_rate_terms``."""
    names_by_term: dict[str, set[str]] = defaultdict(set)
    for section in sections:
        names_by_term[section.term].update(section.instructors)
    terms = tuple(sorted(names_by_term))
    seasons = dict.fromkeys(SEASONS.values(), 0)
    for term in terms:
        seasons[season_of(term)] += 1
    return Offering(
        terms=terms,
        seasons=dict(sorted(seasons.items())),
        instructors_by_term={term: sorted(names_by_term[term]) for term in terms},
        avg_fill_rate=fill_rate(section for section in sections if section.term in fill_rate_terms),
    )


def aggregate(sections: Iterable[Section], fill_rate_terms: Collection[str]) -> dict[str, Offering]:
    """Group sections by course into offerings, ordered by course code."""
    by_course: dict[str, list[Section]] = defaultdict(list)
    for section in sections:
        by_course[section.course_code].append(section)
    return {
        code: build_offering(by_course[code], fill_rate_terms)
        for code in sorted(by_course, key=course_code.parse)
    }


def fetch_offerings(client: HttpClient, term_count: int = DEFAULT_TERM_COUNT) -> tuple[list[Term], dict[str, Offering]]:
    """Fetch the newest ``term_count`` terms and aggregate them; only finished terms feed fill rate."""
    terms = recent_terms(fetch_terms(client), term_count)
    sections = [section for term in terms for section in fetch_term_sections(client, term.code)]
    finished = {term.code for term in terms if term.view_only}
    if not finished:
        logger.warning("No finished (View Only) term in range: avgFillRate will be null everywhere")
    return terms, aggregate(sections, finished)


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``offerings.json`` (an object keyed by course code) and print counts.

    Responses are cached forever: delete ``scrapers/.cache`` to refresh unfinished terms.
    """
    parser = argparse.ArgumentParser(description="Build course offering history from Banner.")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "offerings.json")
    parser.add_argument("--terms", type=int, default=DEFAULT_TERM_COUNT)
    args = parser.parse_args(argv)
    with closing(HttpClient()) as client:
        terms, offerings = fetch_offerings(client, args.terms)
    write_json(args.out, {code: offering.to_json() for code, offering in offerings.items()})
    print(f"Aggregated {len(terms)} terms into {len(offerings)} courses -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
