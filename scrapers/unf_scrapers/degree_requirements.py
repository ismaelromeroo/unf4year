"""Parse UNF catalog program pages into requirement sections for ``programs.json``.

Only ``all`` and ``select`` rules are emitted. Anything the checklist cannot express
(empty selects, OPTION blocks, credit selects, ranges, free-text rules) goes into the
program ``notes`` as ``"<Section>: <catalog text>"``.
"""

import argparse
import re
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NamedTuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag

from unf_scrapers import course_code
from unf_scrapers.http_client import FetchError, HttpClient, HttpResponse
from unf_scrapers.json_output import DATA_DIR, write_json

PROGRAMS_INDEX_URL = "https://www.unf.edu/catalog/programs/"
MIN_INDEX_LINKS = 100
MINOR_REQUIRED_NOTE = "A minor is required."

HEADING_RE = re.compile(r"^(.*?)\s*\(\s*(\d+)(?:\s*-\s*\d+)?\s*(?:credits?|hours?|hrs?)\s*\)\s*$", re.IGNORECASE)
MINOR_REQUIRED_RE = re.compile(r"^minor required$", re.IGNORECASE)
DEGREE_ABBREVIATION_RE = re.compile(r"\(([^()]+)\)\s*$")
SKIP_LINE_RE = re.compile(r"^(?:Prerequisite|Co-?requisite)s?:", re.IGNORECASE)
OPTION_RE = re.compile(r"^OPTION\s+\w+")
COURSE_RE = re.compile(r"^([A-Z]{3})\s?(\d{4}[A-Z]?)\b(?!\s*-\s*\d)")
COURSE_SPLIT_RE = re.compile(r"\s+OR\s+(?=[A-Z]{3}\s?\d{4})")
COURSE_CREDITS_RE = re.compile(r"\((\d+)(?:\s*credits?)?\)", re.IGNORECASE)
RANGE_RE = re.compile(r"^[A-Z]{3}\s?\d{4}\s*-\s*\d{4}")
NUMBER_WORDS = {
    word: value
    for value, word in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1)
}
SELECT_RE = re.compile(r"\b(select|choose)\s+(any\s+)?(\d{1,2}|" + "|".join(NUMBER_WORDS) + r")\b", re.IGNORECASE)
SELECT_WORD_RE = re.compile(r"\b(select|choose)\b", re.IGNORECASE)
CREDIT_UNIT_RE = re.compile(r"\s*(?:credit|hours?\b|hrs?\b)", re.IGNORECASE)
EXCLUDE_TRIGGER_RE = re.compile(
    r"cannot be used|may not be used|do(?:es)? not count|include:\s*$|such as|recommended", re.IGNORECASE
)
UPPERCASE_PROSE_RATIO = 0.8


@dataclass(frozen=True)
class AllRule:
    """Every listed course is required."""

    courses: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        """Return the ``RequirementRule`` JSON form."""
        return {"type": "all", "courses": list(self.courses)}


@dataclass(frozen=True)
class SelectRule:
    """``count`` courses must be taken from ``courses``."""

    count: int
    courses: tuple[str, ...]
    label: str

    def to_json(self) -> dict[str, Any]:
        """Return the ``RequirementRule`` JSON form."""
        return {"type": "select", "count": self.count, "courses": list(self.courses), "label": self.label}


Rule = AllRule | SelectRule


@dataclass(frozen=True)
class Section:
    """A catalog heading with its credit total (None when unstated) and parsed rules."""

    name: str
    credits: int | None
    rules: tuple[Rule, ...]

    def to_json(self) -> dict[str, Any]:
        """Return the ``RequirementSection`` JSON form."""
        return {"name": self.name, "credits": self.credits, "rules": [rule.to_json() for rule in self.rules]}


@dataclass(frozen=True)
class Program:
    """One major or minor with its requirement sections and free-text notes."""

    id: str
    name: str
    type: str
    url: str
    notes: tuple[str, ...]
    sections: tuple[Section, ...]

    def to_json(self) -> dict[str, Any]:
        """Return the ``Program`` JSON form."""
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "url": self.url,
            "notes": list(self.notes),
            "sections": [section.to_json() for section in self.sections],
        }


@dataclass(frozen=True)
class ProgramLink:
    """An undergraduate entry of the program index."""

    id: str
    url: str
    type: str


@dataclass(frozen=True)
class FailedProgram:
    """A program page that could not be fetched or parsed."""

    url: str
    reason: str


@dataclass(frozen=True)
class ProgramsResult:
    """Outcome of a full run: parsed programs, failures, and non-major/minor entries skipped."""

    programs: tuple[Program, ...]
    failed: tuple[FailedProgram, ...]
    skipped: int


class CourseRef(NamedTuple):
    """A course code with the credits printed on its catalog line (None when absent)."""

    code: str
    credits: int | None


class SelectDirective(NamedTuple):
    """A parsed ``SELECT n ...`` line: how many, whether n counts credits, and the label."""

    count: int
    by_credits: bool
    label: str


@dataclass(frozen=True)
class Line:
    """One logical line of a requirements section."""

    kind: Literal["heading", "text", "break"]
    text: str = ""
    indented: bool = False


def parse_heading(text: str) -> tuple[str, int | None]:
    """Split ``"Major Requirements (19 credits)"`` into name and credits (range minimum, or None)."""
    match = HEADING_RE.match(text)
    if match is None:
        return text, None
    return match.group(1), int(match.group(2))


def parse_course_line(text: str) -> list[CourseRef] | None:
    """Return the courses on a line starting with a course code (``A OR B`` gives both), else None."""
    segments = COURSE_SPLIT_RE.split(text)
    if COURSE_RE.match(segments[0]) is None:
        return None
    refs: list[CourseRef] = []
    for segment in segments:
        match = COURSE_RE.match(segment)
        if match is None:
            continue
        credit_matches = COURSE_CREDITS_RE.findall(segment)
        credits = int(credit_matches[-1]) if credit_matches else None
        refs.append(CourseRef(course_code.normalize(f"{match.group(1)} {match.group(2)}"), credits))
    return refs


def parse_select_directive(text: str) -> SelectDirective | None:
    """Parse ``SELECT 5 COURSES ...`` or ``Choose two ...``; None when there is no count."""
    match = SELECT_RE.search(text)
    if match is None:
        return None
    number = match.group(3).lower()
    count = int(number) if number.isdigit() else NUMBER_WORDS[number]
    by_credits = CREDIT_UNIT_RE.match(text, match.end()) is not None
    return SelectDirective(count, by_credits, text.rstrip().rstrip(":").rstrip())


def _collapse(text: str) -> str:
    """Collapse all whitespace (including non-breaking spaces) to single spaces."""
    return " ".join(text.split())


class _LineFlattener:
    """Walks a ``section.description`` element and emits ``Line`` objects."""

    def __init__(self) -> None:
        self.lines: list[Line] = []
        self._parts: list[str] = []
        self._indented = False
        self._after_br = False

    def walk(self, node: PageElement) -> None:
        """Process ``node`` and its descendants."""
        if isinstance(node, NavigableString):
            self._parts.append(str(node))
            if node.strip():
                self._after_br = False
        elif isinstance(node, Tag):
            self._walk_tag(node)

    def _walk_tag(self, tag: Tag) -> None:
        """Handle line breaks, headings and block elements; inline tags just recurse."""
        if tag.name == "br":
            self._line_break()
        elif tag.name == "h3":
            self._flush()
            self.lines.append(Line("heading", _collapse(tag.get_text())))
        elif tag.name in ("p", "div", "li", "ul", "ol"):
            self._block(tag)
        else:
            for child in tag.children:
                self.walk(child)

    def _block(self, tag: Tag) -> None:
        """A block element starts and ends a line; ``</p>`` also ends a paragraph."""
        self._flush()
        outer_indent = self._indented
        self._indented = outer_indent or "padding-left" in tag.get("style", "")
        for child in tag.children:
            self.walk(child)
        self._flush()
        self._indented = outer_indent
        if tag.name == "p":
            self._add_break()

    def _line_break(self) -> None:
        """``<br>`` ends a line; two in a row make a paragraph break."""
        if not _collapse("".join(self._parts)) and self._after_br:
            self._add_break()
        self._flush()
        self._after_br = True

    def finish(self) -> None:
        """Emit any text still buffered at the end of the section."""
        self._flush()

    def _flush(self) -> None:
        """Emit the buffered text as a line, if any."""
        text = _collapse("".join(self._parts))
        self._parts.clear()
        if text:
            self.lines.append(Line("text", text, self._indented))
        self._after_br = False

    def _add_break(self) -> None:
        """Append a paragraph break unless one is already last."""
        if self.lines and self.lines[-1].kind != "break":
            self.lines.append(Line("break"))


def flatten_lines(section: Tag) -> list[Line]:
    """Turn a ``section.description`` element into headings, text lines and paragraph breaks."""
    flattener = _LineFlattener()
    for child in section.children:
        flattener.walk(child)
    flattener.finish()
    return flattener.lines


def _is_uppercase_prose(text: str) -> bool:
    """Return whether a multi-word line is (almost) all capitals, like ``ELECTIVES 8 HRS``."""
    letters = [char for char in text if char.isalpha()]
    if " " not in text or not letters:
        return False
    return sum(char.isupper() for char in letters) / len(letters) >= UPPERCASE_PROSE_RATIO


@dataclass
class _OpenSelect:
    """A select directive collecting its course lines (or, with none, explanatory lines)."""

    directive: SelectDirective
    courses: list[CourseRef] = field(default_factory=list)
    details: list[str] = field(default_factory=list)


class _SectionBuilder:
    """Turns the lines of one section into rules and notes."""

    def __init__(self, name: str, credits: int | None) -> None:
        self.name = name
        self.credits = credits
        self.rules: list[Rule] = []
        self.notes: list[str] = []
        self._all_courses: list[str] = []
        self._select: _OpenSelect | None = None
        self._excluding = False
        self._option_parts: list[str] = []
        self._option_ended = False
        self._tail_note: int | None = None

    def build(self) -> Section:
        """Finish any open group and return the section."""
        self._flush_option()
        self._close_group()
        return Section(self.name, self.credits, tuple(self.rules))

    def feed(self, line: Line) -> None:
        """Process one text or break line."""
        if line.kind == "break":
            self._on_break()
        else:
            self._on_text(line)

    def _on_break(self) -> None:
        """A paragraph break ends the exclusion list, and any group that has content."""
        self._excluding = False
        self._tail_note = None
        if self._option_parts:
            self._option_ended = True
        elif self._all_courses or (self._select and (self._select.courses or self._select.details)):
            self._close_group()

    def _on_text(self, line: Line) -> None:
        """Classify a text line and update the section state."""
        text = line.text
        if SKIP_LINE_RE.match(text):
            return
        if self._option_parts and not (self._option_ended and not OPTION_RE.match(text)):
            self._option_ended = False
            self._option_parts.append(text)
            return
        self._flush_option()
        if not line.indented:
            self._tail_note = None
        if OPTION_RE.match(text) or (SELECT_WORD_RE.search(text) and "option" in text.lower()):
            self._close_group()
            self._option_parts.append(text)
            self._option_ended = False
        elif (directive := parse_select_directive(text)) is not None:
            self._open_select(directive)
        elif SELECT_WORD_RE.match(text):
            self._close_group()
            self._add_note(text)
        elif (refs := parse_course_line(text)) is not None:
            self._on_course_line(refs, line.indented)
        elif RANGE_RE.match(text):
            self._add_note(text)
        else:
            self._on_prose(line)

    def _on_course_line(self, refs: list[CourseRef], indented: bool) -> None:
        """Route a course line to the open select, the ``all`` group, or nowhere."""
        if self._excluding:
            return
        if self._select is not None:
            self._select.courses.extend(refs)
        elif indented:
            return
        elif len(refs) > 1:
            self._close_group()
            self.rules.append(SelectRule(1, _dedupe(ref.code for ref in refs), " or ".join(ref.code for ref in refs)))
        else:
            self._all_courses.append(refs[0].code)

    def _on_prose(self, line: Line) -> None:
        """Handle text that is neither a directive nor a course."""
        text = line.text
        if not line.indented and EXCLUDE_TRIGGER_RE.search(text):
            self._close_group()
            self._excluding = True
        elif not line.indented and _is_uppercase_prose(text):
            self._close_group()
            self._excluding = False
            self._add_note(text)
        elif self._select is not None and not self._select.courses:
            self._select.details.append(text)
        elif line.indented:
            self._append_to_tail_note(text)
        else:
            self._close_group()
            self._excluding = False

    def _open_select(self, directive: SelectDirective) -> None:
        """Start collecting the courses of a select directive."""
        self._close_group()
        self._excluding = False
        self._select = _OpenSelect(directive)

    def _close_group(self) -> None:
        """Emit the ``all`` group and the open select (or a note for what cannot be a rule)."""
        if self._all_courses:
            self.rules.append(AllRule(_dedupe(self._all_courses)))
            self._all_courses = []
        if self._select is not None:
            self._emit_select(self._select)
            self._select = None

    def _emit_select(self, select: _OpenSelect) -> None:
        """Turn a finished select into a rule, or a note when it has no usable courses."""
        directive = select.directive
        if not select.courses:
            self._add_note(" ".join([directive.label, *select.details]), tail=False)
            return
        codes = _dedupe(ref.code for ref in select.courses)
        count = directive.count
        if not directive.by_credits and count > len(codes):
            self._add_note(f"{directive.label} {', '.join(codes)}", tail=False)
            return
        if directive.by_credits:
            per_course = {ref.credits for ref in select.courses}
            credits = per_course.pop() if len(per_course) == 1 else None
            if not credits or count % credits:
                self._add_note(f"{directive.label} {', '.join(codes)}", tail=False)
                return
            count //= credits
        self.rules.append(SelectRule(count, codes, directive.label))

    def _flush_option(self) -> None:
        """Emit the collected OPTION block as one note."""
        if self._option_parts:
            self._add_note(" ".join(self._option_parts), tail=False)
        self._option_parts = []
        self._option_ended = False

    def _add_note(self, text: str, tail: bool = True) -> None:
        """Record a note; indented lines that follow may be appended to it."""
        self.notes.append(f"{self.name}: {text}")
        self._tail_note = len(self.notes) - 1 if tail else None

    def _append_to_tail_note(self, text: str) -> None:
        """Append an indented explanation to the note just before it, if there is one."""
        if self._tail_note is not None:
            self.notes[self._tail_note] += f" {text}"


def _dedupe(codes: Any) -> tuple[str, ...]:
    """Remove duplicate codes, keeping first-seen order."""
    return tuple(dict.fromkeys(codes))


def parse_sections(lines: Sequence[Line]) -> tuple[list[Section], list[str]]:
    """Group lines under their headings into sections and notes.

    Sections without rules and without credits are dropped; a "Minor Required"
    heading becomes a note instead of a section.
    """
    sections: list[Section] = []
    notes: list[str] = []
    builder: _SectionBuilder | None = None

    def finish() -> None:
        if builder is None:
            return
        section = builder.build()
        notes.extend(builder.notes)
        if section.rules or section.credits is not None:
            sections.append(section)

    for line in lines:
        if line.kind == "heading":
            finish()
            if MINOR_REQUIRED_RE.match(line.text):
                notes.append(MINOR_REQUIRED_NOTE)
                builder = None
            else:
                builder = _SectionBuilder(*parse_heading(line.text))
        elif builder is not None:
            builder.feed(line)
    finish()
    return sections, notes


def _program_name(soup: BeautifulSoup, link: ProgramLink) -> str:
    """Build ``"Statistics - Actuarial Science, BS"`` style names from the page header."""
    heading = soup.find("h1")
    title = _collapse(heading.get_text()).partition(": ")[2]
    if not title:
        raise ValueError("program title not found")
    concentration = soup.select_one("span.conc")
    if concentration is not None:
        title += " - " + _collapse(concentration.get_text()).partition(": ")[2]
    if link.type == "minor":
        return f"{title}, Minor"
    degree = soup.select_one("span.degree")
    abbreviation = DEGREE_ABBREVIATION_RE.search(_collapse(degree.get_text())) if degree else None
    return f"{title}, {abbreviation.group(1)}" if abbreviation else title


def parse_program_page(html: str, link: ProgramLink) -> Program:
    """Parse one program page; raises ValueError when it has no sections or no rules."""
    soup = BeautifulSoup(html, "html.parser")
    description = soup.select_one("section.description")
    if description is None or description.find("h3") is None:
        raise ValueError("page has no requirement sections")
    sections, notes = parse_sections(flatten_lines(description))
    if not any(section.rules for section in sections):
        raise ValueError("no requirement rules found")
    return Program(link.id, _program_name(soup, link), link.type, link.url, tuple(notes), tuple(sections))


def parse_program_index(html: str) -> list[ProgramLink]:
    """List the undergraduate entries of the program index; duplicate ids raise ValueError."""
    soup = BeautifulSoup(html, "html.parser")
    links: dict[str, ProgramLink] = {}
    for item in soup.select('li.item[data-level="ug"]'):
        anchor = item.find("a", href=True)
        if anchor is None:
            continue
        url = urljoin(PROGRAMS_INDEX_URL, anchor["href"])
        program_id = Path(url).stem
        if program_id in links:
            raise ValueError(f"Duplicate program id: {program_id}")
        links[program_id] = ProgramLink(program_id, url, item.get("data-type", ""))
    return list(links.values())


def require_program_index(response: HttpResponse) -> None:
    """Reject an index page with too few undergraduate entries (so it is never cached)."""
    if len(parse_program_index(response.text)) < MIN_INDEX_LINKS:
        raise ValueError("Program index has too few undergraduate entries")


def require_program_page(response: HttpResponse) -> None:
    """Reject a page without ``section.description`` (so it is never cached)."""
    if BeautifulSoup(response.text, "html.parser").select_one("section.description") is None:
        raise ValueError("page has no section.description")


def fetch_program_links(client: HttpClient) -> list[ProgramLink]:
    """Download the program index and list its undergraduate entries."""
    response = client.get(PROGRAMS_INDEX_URL, validate=require_program_index)
    return parse_program_index(response.text)


def fetch_programs(client: HttpClient, links: Sequence[ProgramLink] | None = None) -> ProgramsResult:
    """Fetch and parse every major and minor; failures are collected, never silently dropped."""
    if links is None:
        links = fetch_program_links(client)
    programs: list[Program] = []
    failed: list[FailedProgram] = []
    wanted = [link for link in links if link.type in ("major", "minor")]
    for link in wanted:
        try:
            response = client.get(link.url, validate=require_program_page)
            programs.append(parse_program_page(response.text, link))
        except FetchError as error:
            failed.append(FailedProgram(link.url, error.message))
        except ValueError as error:
            failed.append(FailedProgram(link.url, str(error)))
    programs.sort(key=lambda program: program.id)
    return ProgramsResult(tuple(programs), tuple(failed), len(links) - len(wanted))


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``programs.json`` and print counts and every failure."""
    parser = argparse.ArgumentParser(description="Parse UNF undergraduate degree requirements.")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "programs.json")
    parser.add_argument("--only", nargs="+", metavar="ID", help="parse only these program ids")
    args = parser.parse_args(argv)
    with closing(HttpClient()) as client:
        links = fetch_program_links(client)
        if args.only:
            links = [link for link in links if link.id in args.only]
        result = fetch_programs(client, links)
    write_json(args.out, [program.to_json() for program in result.programs])
    print(
        f"Parsed {len(result.programs)} programs, {len(result.failed)} failed, "
        f"{result.skipped} certificates skipped -> {args.out}"
    )
    for failure in result.failed:
        print(f"FAILED {failure.url}: {failure.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
