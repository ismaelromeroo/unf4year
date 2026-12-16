"""Normalize UNF course codes such as ``mac2311`` into ``MAC 2311``."""

import re

COURSE_CODE_RE = re.compile(r"^([A-Z]{3})\s*-?\s*([0-9]{4}[A-Z]?)$")


def normalize(code: str) -> str:
    """Return the canonical ``SUB 1234`` (or ``SUB 1234L``) form of a course code.

    Raises ValueError when the code is not three letters plus four digits and an
    optional suffix letter.
    """
    cleaned = " ".join(code.upper().split())
    match = COURSE_CODE_RE.match(cleaned)
    if match is None:
        raise ValueError(f"Invalid course code: {code!r}")
    return f"{match.group(1)} {match.group(2)}"


def parse(code: str) -> tuple[str, str]:
    """Split a course code into ``(subject, number)``, e.g. ``("CHM", "2045L")``."""
    subject, number = normalize(code).split(" ")
    return subject, number
