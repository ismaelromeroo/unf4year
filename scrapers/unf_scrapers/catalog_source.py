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
from unf_scrapers.http_client import HttpClient
from unf_scrapers.json_output import DATA_DIR, write_json

CATALOG_COURSES_URL = "https://webappsapi.unf.edu/cascade/api/v1/catalog/GetCourses/course"
CATALOG_YEAR = "2026-2027"
LEVELS = {"UG": "undergraduate", "GR": "graduate"}

CREDITS_RE = re.compile(r"^\s*(?:v\.\s*)?(\d+)\s*(?:-\s*(\d+))?\s*$")
ATTRIBUTE_PREFIX_RE = re.compile(r"^((?:\([A-Z]{1,3}\)\s*)+)(?:[-–:]\s*)?")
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


def parse_credits(text: str) -> tuple[int, int | None]:
    """Parse ``"3"`` or ``"v. 1-3"`` into ``(minimum, maximum or None)``."""
    match = CREDITS_RE.match(text)
    if match is None:
        raise ValueError(f"Unrecognized credit hours: {text!r}")
    minimum = int(match.group(1))
    maximum = int(match.group(2)) if match.group(2) else None
    return minimum, maximum


def split_title(raw: str) -> tuple[str, tuple[str, ...]]:
    """Split a raw title into ``(clean title, general-education attributes)``."""
    title = " ".join(html.unescape(raw).split())
    match = ATTRIBUTE_PREFIX_RE.match(title)
    if match is None:
        return title, ()
    attributes = tuple(dict.fromkeys(ATTRIBUTE_RE.findall(match.group(1))))
    return title[match.end():].strip(), attributes


def clean_description(raw_html: str) -> str:
    """Convert catalog HTML to plain text with one paragraph per line."""
    soup = BeautifulSoup(raw_html, "html.parser")
    for line_break in soup.find_all("br"):
        line_break.replace_with("\n")
    text = soup.get_text().replace("\r\n", "\n").replace("\xa0", " ").replace("\u202f", " ")
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def map_course(raw: dict[str, Any]) -> Course:
    """Map one raw catalog record to a ``Course``; raises ValueError when it is invalid."""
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


def fetch_raw_courses(client: HttpClient, year: str = CATALOG_YEAR) -> list[dict[str, Any]]:
    """Download the raw catalog records for ``year``; raises if the payload is empty or malformed."""
    payload = client.get(CATALOG_COURSES_URL, params={"year": year}).json()
    if not isinstance(payload, list) or not payload:
        raise ValueError(f"Catalog response for {year} is not a non-empty list")
    return payload


def fetch_courses(client: HttpClient, year: str = CATALOG_YEAR) -> list[Course]:
    """Fetch and map the catalog, skipping bad or duplicate records, sorted by code."""
    courses: dict[str, Course] = {}
    for raw in fetch_raw_courses(client, year):
        try:
            course = map_course(raw)
        except (KeyError, ValueError) as error:
            logger.warning("Skipping %s: %s", raw.get("catalogImportId"), error)
            continue
        if course.code in courses:
            logger.warning("Duplicate %s (%s): keeping the first", course.code, raw.get("catalogImportId"))
            continue
        courses[course.code] = course
    return sorted(courses.values(), key=lambda course: (course.subject, course.number))


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``courses.json`` (an object keyed by course code) and print counts."""
    parser = argparse.ArgumentParser(description="Download the UNF course catalog.")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "courses.json")
    args = parser.parse_args(argv)
    with closing(HttpClient()) as client:
        raw_count = len(fetch_raw_courses(client))
        courses = fetch_courses(client)
    write_json(args.out, {course.code: course.to_json() for course in courses})
    print(f"Mapped {len(courses)} courses, skipped {raw_count - len(courses)} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
