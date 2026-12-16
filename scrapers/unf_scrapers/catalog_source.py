"""Fetch the UNF course catalog and map it to the planner's ``Course`` shape."""

import argparse
import html
import logging
import re
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from unf_scrapers import course_code
from unf_scrapers.http_client import HttpClient, HttpResponse
from unf_scrapers.json_output import DATA_DIR, write_json

CATALOG_COURSES_URL = "https://webappsapi.unf.edu/cascade/api/v1/catalog/GetCourses/course"
CATALOG_YEAR = "2026-2027"
LEVELS = {"UG": "undergraduate", "GR": "graduate"}

CREDITS_RE = re.compile(r"^\s*(?:v\.\s*)?(\d+)\s*(?:-\s*(\d+))?\s*$")
ATTRIBUTE_PREFIX_RE = re.compile(r"^((?:\([A-Z]{1,3}\)\s*)+)(?:[-–:]\s*)?")
CATALOG_YEAR_RE = re.compile(r"^(\d{4})-(\d{4})$")
ATTRIBUTE_RE = re.compile(r"\(([A-Z]{1,3})\)")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Course:
    """One catalog course; ``credits`` is the minimum, ``credits_max`` set for variable credit."""

    code: str
    subject: str
    number: str
    title: str
    credits: int
    credits_max: int | None
    description: str
    department: str
    college: str
    level: str
    attributes: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        """Return the camelCase JSON form, omitting ``creditsMax`` when there is none."""
        data: dict[str, Any] = {
            "code": self.code,
            "subject": self.subject,
            "number": self.number,
            "title": self.title,
            "credits": self.credits,
        }
        if self.credits_max is not None:
            data["creditsMax"] = self.credits_max
        data.update(
            description=self.description,
            department=self.department,
            college=self.college,
            level=self.level,
            attributes=list(self.attributes),
        )
        return data


def is_catalog_year(text: Any) -> bool:
    """True for ``YYYY-YYYY`` where the second year is the first plus one."""
    match = CATALOG_YEAR_RE.match(text) if isinstance(text, str) else None
    return match is not None and int(match.group(2)) == int(match.group(1)) + 1


def parse_credits(text: str) -> tuple[int, int | None]:
    """Parse ``"3"`` or ``"v. 1-3"`` into ``(minimum, maximum)``; maximum is None unless above minimum."""
    match = CREDITS_RE.match(text)
    if match is None:
        raise ValueError(f"Unrecognized credit hours: {text!r}")
    minimum = int(match.group(1))
    maximum = int(match.group(2)) if match.group(2) else None
    if maximum is not None and maximum < minimum:
        raise ValueError(f"Credit range is reversed: {text!r}")
    return minimum, (maximum if maximum != minimum else None)


def split_title(raw: str) -> tuple[str, tuple[str, ...]]:
    """Split a raw title into ``(clean title, general-education attributes)``."""
    title = " ".join(html.unescape(raw).split())
    match = ATTRIBUTE_PREFIX_RE.match(title)
    if match is None:
        return title, ()
    attributes = tuple(dict.fromkeys(ATTRIBUTE_RE.findall(match.group(1))))
    stripped = title[match.end():].strip()
    if not stripped:
        raise ValueError(f"Title is empty after removing attributes: {raw!r}")
    return stripped, attributes


def clean_description(raw_html: str) -> str:
    """Convert catalog HTML to plain text with one paragraph per line."""
    soup = BeautifulSoup(raw_html, "html.parser")
    for line_break in soup.find_all("br"):
        line_break.replace_with("\n")
    lines = (" ".join(line.split()) for line in soup.get_text().split("\n"))
    return "\n".join(line for line in lines if line)


def map_course(raw: dict[str, Any]) -> Course:
    """Map one raw catalog record to a ``Course``; raises when the record is invalid."""
    code = course_code.normalize(f"{raw['subjectCode']} {raw['number']}")
    subject, number = course_code.parse(code)
    level = LEVELS.get(raw["levelCode"])
    if level is None:
        raise ValueError(f"Unknown level code: {raw['levelCode']!r}")
    credits, credits_max = parse_credits(raw["creditHours"])
    title, attributes = split_title(raw["title"])
    return Course(
        code=code,
        subject=subject,
        number=number,
        title=title,
        credits=credits,
        credits_max=credits_max,
        description=clean_description(raw.get("description") or ""),
        department=" ".join(raw["departmentName"].split()),
        college=" ".join(raw["collegeName"].split()),
        level=level,
        attributes=attributes,
    )


def require_record_list(response: HttpResponse) -> None:
    """Reject a catalog response that is not a non-empty JSON list (so it is never cached)."""
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise ValueError("Catalog response is not a non-empty list")


def fetch_raw_courses(client: HttpClient, year: str = CATALOG_YEAR) -> list[Any]:
    """Download the raw catalog records for ``year``; raises if the payload is empty or malformed."""
    response = client.get(CATALOG_COURSES_URL, params={"year": year}, validate=require_record_list)
    return response.json()


def map_courses(raw_records: list[Any]) -> list[Course]:
    """Map raw records, skipping bad or duplicate ones with a warning, sorted by code."""
    courses: dict[str, Course] = {}
    for raw in raw_records:
        label = raw.get("catalogImportId") if isinstance(raw, dict) else repr(raw)
        try:
            if not isinstance(raw, dict):
                raise ValueError("record is not an object")
            course = map_course(raw)
        except (KeyError, ValueError, TypeError, AttributeError) as error:
            logger.warning("Skipping %s: %s", label, error)
            continue
        if course.code in courses:
            logger.warning("Duplicate %s (%s): keeping the first", course.code, label)
            continue
        courses[course.code] = course
    return sorted(courses.values(), key=lambda course: (course.subject, course.number))


def fetch_courses(client: HttpClient, year: str = CATALOG_YEAR) -> list[Course]:
    """Fetch and map the catalog for ``year``."""
    return map_courses(fetch_raw_courses(client, year))


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``courses.json`` (an object keyed by course code) and print counts."""
    parser = argparse.ArgumentParser(description="Download the UNF course catalog.")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "courses.json")
    args = parser.parse_args(argv)
    with closing(HttpClient()) as client:
        raw_records = fetch_raw_courses(client)
    courses = map_courses(raw_records)
    write_json(args.out, {course.code: course.to_json() for course in courses})
    print(f"Mapped {len(courses)} courses, skipped {len(raw_records) - len(courses)} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
