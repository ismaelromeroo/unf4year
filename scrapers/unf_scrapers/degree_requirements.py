"""Parse UNF catalog program pages into requirement sections for ``programs.json``.

Only ``all`` and ``select`` rules are emitted. Anything the checklist cannot express
(empty selects, OPTION blocks, credit selects, ranges, all-caps requirement lines, example
course lists after "...include:") goes into the program ``notes`` as
``"<Section>: <catalog text>"``. So do prose lines that state a condition (they contain a
word such as grade, GPA, required, must, minimum, maximum, hours, residency, repeat,
approval or "no more than"; see ``CONDITION_RE``). Short heading-like lines ("Required
Courses:") are not conditions. A "Minor Required" section becomes one note holding its
whole paragraph. Notes are display-only and de-duplicated. Content beyond the length cap
is lost: condition prose is cut at ``MAX_NOTE_LENGTH`` characters, OPTION blocks, select
details, example lists and the minor paragraph at ``MAX_DETAIL_NOTE_LENGTH``; a cut note
ends with an ellipsis.

Still ignored on purpose: ``Prerequisite:`` / ``Co-requisite:`` lines; the course list
after a "cannot / may not be used" sentence (the sentence itself is kept as a note);
indented course lines outside a select (annotations such as "SPC4064 ... is
recommended" or an alternative lab); indented prose that follows nothing; short
heading-like lines; and prose without a condition word (for example "Proficiency in a
high-level programming language."). Course ``OR`` alternatives inside a select are
flattened into its course list, so a count can be over-counted.
"""

import argparse
import re
from collections.abc import Iterable, Sequence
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
MISSING_DEGREE_NOTE = "Degree type not found on the catalog page."

HEADING_RE = re.compile(r"^(.*?)\s*\(\s*([0-9]+)(?:\s*-\s*[0-9]+)?\s*(?:credits?(?:\s+hours?)?|hours?|hrs?)\s*\)\s*$", re.IGNORECASE)
MINOR_REQUIRED_RE = re.compile(r"^minor required$", re.IGNORECASE)
DEGREE_ABBREVIATION_RE = re.compile(r"\(([^()]+)\)\s*$")
SKIP_LINE_RE = re.compile(r"^(?:Prerequisite|Co-?requisite)s?:", re.IGNORECASE)
OPTION_RE = re.compile(r"^OPTION\s+\w+")
COURSE_RE = re.compile(r"^([A-Z]{3})\s?([0-9]{4}[A-Z]?)\b(?!\s*-\s*[0-9])")
COURSE_SPLIT_RE = re.compile(r"\s+OR\s+(?=[A-Z]{3}\s?[0-9]{4})")
COURSE_CREDITS_RE = re.compile(r"\(([0-9]+)(?:\s*credits?)?\)", re.IGNORECASE)
RANGE_RE = re.compile(r"^[A-Z]{3}\s?[0-9]{4}\s*-\s*[0-9]{4}")
NUMBER_WORDS = {
    word: value
    for value, word in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"), 1)
}
SELECT_RE = re.compile(r"\b(select|choose)\s+(any\s+)?([0-9]{1,2}|" + "|".join(NUMBER_WORDS) + r")\b", re.IGNORECASE)
SELECT_WORD_RE = re.compile(r"\b(select|choose)\b", re.IGNORECASE)
CREDIT_UNIT_RE = re.compile(r"\s*(?:credit|hours?\b|hrs?\b)", re.IGNORECASE)
EXCLUDE_RE = re.compile(r"\b(?:cannot|can not|may not|will not|do(?:es)? not) (?:be )?(?:used|count|counted)", re.IGNORECASE)
EXAMPLES_RE = re.compile(r"include:\s*$", re.IGNORECASE)
CONDITION_RE = re.compile(
    r"grade|gpa|required?\b|requires|not available|residen|repeat|must|minimum|maximum|at least|no more than"
    r"|approval|permission|admission|only\b",
    re.IGNORECASE,
)
MAX_NOTE_LENGTH = 500
PARTIAL_FAILURE_EXIT_CODE = 3
MAX_DETAIL_NOTE_LENGTH = 2000
HEADING_LIKE_LENGTH = 60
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
        self._limits: list[int] = []
        self._all_courses: list[str] = []
        self._select: _OpenSelect | None = None
        self._mode: Literal["exclude", "examples"] | None = None
        self._examples_note = 0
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
        self._mode = None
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
        if OPTION_RE.match(text):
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
        if self._mode == "exclude":
            return
        if self._mode == "examples":
            separator = " " if self.notes[self._examples_note].endswith(":") else ", "
            self.notes[self._examples_note] += separator + ", ".join(ref.code for ref in refs)
        elif self._select is not None:
            self._select.courses.extend(refs)
        elif indented:
            return
        elif len(refs) > 1:
            # "A OR B" outside a select: one of the two; inside a select they are flattened into its list.
            self._close_group()
            self.rules.append(SelectRule(1, _dedupe(ref.code for ref in refs), " or ".join(ref.code for ref in refs)))
        else:
            self._all_courses.append(refs[0].code)

    def _on_prose(self, line: Line) -> None:
        """Handle text that is neither a directive nor a course."""
        text = line.text
        if not line.indented and EXCLUDE_RE.search(text):
            self._close_group()
            self._mode = "exclude"
            self._add_note(text)
        elif not line.indented and EXAMPLES_RE.search(text):
            self._close_group()
            self._add_note(text, limit=MAX_DETAIL_NOTE_LENGTH)
            self._mode = "examples"
            self._examples_note = len(self.notes) - 1
        elif not line.indented and _is_uppercase_prose(text):
            self._close_group()
            self._mode = None
            self._add_note(text)
        elif self._select is not None and not self._select.courses:
            self._select.details.append(text)
        elif line.indented:
            self._append_to_tail_note(text)
        else:
            self._close_group()
            self._mode = None
            if CONDITION_RE.search(text) and not _is_heading_like(text):
                self._add_note(text)

    def _open_select(self, directive: SelectDirective) -> None:
        """Start collecting the courses of a select directive."""
        self._close_group()
        self._mode = None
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
            self._add_note(" ".join([directive.label, *select.details]), tail=False, limit=MAX_DETAIL_NOTE_LENGTH)
            return
        codes = _dedupe(ref.code for ref in select.courses)
        count = directive.count
        if not directive.by_credits and count > len(codes):
            self._add_note(f"{directive.label} {', '.join(codes)}", tail=False, limit=MAX_DETAIL_NOTE_LENGTH)
            return
        if directive.by_credits:
            per_course = {ref.credits for ref in select.courses}
            credits = per_course.pop() if len(per_course) == 1 else None
            if not credits or count % credits:
                self._add_note(f"{directive.label} {', '.join(codes)}", tail=False, limit=MAX_DETAIL_NOTE_LENGTH)
                return
            count //= credits
        self.rules.append(SelectRule(count, codes, directive.label))

    def _flush_option(self) -> None:
        """Emit the collected OPTION block as one note."""
        if self._option_parts:
            self._add_note(" ".join(self._option_parts), tail=False, limit=MAX_DETAIL_NOTE_LENGTH)
        self._option_parts = []
        self._option_ended = False

    def final_notes(self) -> list[str]:
        """Return the notes, each cut to its length cap."""
        return [_cap_note(note, limit) for note, limit in zip(self.notes, self._limits)]

    def _add_note(self, text: str, tail: bool = True, limit: int = MAX_NOTE_LENGTH) -> None:
        """Record a note; indented lines that follow may be appended to it."""
        self.notes.append(f"{self.name}: {text}")
        self._limits.append(limit)
        self._tail_note = len(self.notes) - 1 if tail else None

    def _append_to_tail_note(self, text: str) -> None:
        """Append an indented explanation to the note just before it, if there is one."""
        if self._tail_note is not None:
            self.notes[self._tail_note] += f" {text}"


def _dedupe(codes: Iterable[str]) -> tuple[str, ...]:
    """Remove duplicate codes, keeping first-seen order."""
    return tuple(dict.fromkeys(codes))


def _cap_note(note: str, limit: int) -> str:
    """Cut a note longer than ``limit`` characters, ending with an ellipsis."""
    if len(note) <= limit:
        return note
    return note[: limit - 3].rstrip() + "..."


def _is_heading_like(text: str) -> bool:
    """Return whether a line is a short label such as ``Required Courses:`` rather than a sentence."""
    return len(text) <= HEADING_LIKE_LENGTH and not text.endswith(".")


def parse_sections(lines: Sequence[Line]) -> tuple[list[Section], list[str]]:
    """Group lines under their headings into sections and notes.

    Sections without rules and without credits are dropped; a "Minor Required"
    heading becomes a note instead of a section.
    """
    sections: list[Section] = []
    notes: list[str] = []
    builder: _SectionBuilder | None = None
    minor_paragraph: list[str] | None = None

    def finish() -> None:
        nonlocal minor_paragraph
        if minor_paragraph is not None:
            note = _cap_note(" ".join([MINOR_REQUIRED_NOTE, *minor_paragraph]), MAX_DETAIL_NOTE_LENGTH)
            notes.append(note)
            minor_paragraph = None
        if builder is None:
            return
        section = builder.build()
        notes.extend(note for note in builder.final_notes() if note not in notes)
        if section.rules or section.credits is not None:
            sections.append(section)

    for line in lines:
        if line.kind == "heading":
            finish()
            builder = None
            if MINOR_REQUIRED_RE.match(line.text):
                builder = None
                minor_paragraph = []
            else:
                builder = _SectionBuilder(*parse_heading(line.text))
        elif builder is not None:
            builder.feed(line)
        elif minor_paragraph is not None and line.kind == "text":
            minor_paragraph.append(line.text)
    finish()
    return sections, notes


def _require_page_parts(soup: BeautifulSoup) -> Tag:
    """Return ``section.description``; raise ValueError when the page lacks a part we need."""
    description = soup.select_one("section.description")
    if description is None:
        raise ValueError("page has no section.description")
    if soup.find("h1") is None:
        raise ValueError("program title not found")
    if description.find("h3") is None:
        raise ValueError("page has no requirement sections")
    return description


def _degree_abbreviation(soup: BeautifulSoup) -> str | None:
    """Return the degree abbreviation such as ``BS``, or None when the page has none."""
    degree = soup.select_one("span.degree")
    match = DEGREE_ABBREVIATION_RE.search(_collapse(degree.get_text())) if degree else None
    return match.group(1) if match else None


def _program_name(soup: BeautifulSoup, link: ProgramLink, degree: str | None) -> str:
    """Build ``"Statistics - Actuarial Science, BS"`` style names from the page header."""
    title = _collapse(soup.find("h1").get_text()).partition(": ")[2]
    if not title:
        raise ValueError("program title not found")
    concentration = soup.select_one("span.conc")
    if concentration is not None:
        title += " - " + _collapse(concentration.get_text()).partition(": ")[2]
    if link.type == "minor":
        return f"{title}, Minor"
    return f"{title}, {degree}" if degree else title


def parse_program_page(html: str, link: ProgramLink) -> Program:
    """Parse one program page; raises ValueError when it has no title, sections or rules."""
    soup = BeautifulSoup(html, "html.parser")
    description = _require_page_parts(soup)
    sections, notes = parse_sections(flatten_lines(description))
    if not any(section.rules for section in sections):
        raise ValueError("no requirement rules found")
    degree = _degree_abbreviation(soup)
    if link.type == "major" and degree is None:
        notes.append(MISSING_DEGREE_NOTE)
    return Program(link.id, _program_name(soup, link, degree), link.type, link.url, tuple(notes), tuple(sections))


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
    """Reject a page without a title, ``section.description`` or headings (so it is never cached)."""
    _require_page_parts(BeautifulSoup(response.text, "html.parser"))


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
        except (ValueError, RecursionError) as error:
            failed.append(FailedProgram(link.url, str(error)))
    programs.sort(key=lambda program: program.id)
    return ProgramsResult(tuple(programs), tuple(failed), len(links) - len(wanted))


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``programs.json`` and print counts and every failure.

    Exit codes: 0 all pages parsed; 1 an ``--only`` id is unknown or nothing parsed (nothing
    is written); 3 some pages failed (the parsed programs are still written).
    """
    parser = argparse.ArgumentParser(description="Parse UNF undergraduate degree requirements.")
    parser.add_argument("--out", type=Path, help=f"output file (default {DATA_DIR / 'programs.json'})")
    parser.add_argument("--only", nargs="+", metavar="ID", help="parse only these program ids (needs --out)")
    args = parser.parse_args(argv)
    if args.only and args.out is None:
        parser.error("--only writes a partial file, so --out is required")
    out = args.out or DATA_DIR / "programs.json"
    with closing(HttpClient()) as client:
        links = fetch_program_links(client)
        if args.only:
            unknown = sorted(set(args.only) - {link.id for link in links})
            if unknown:
                print(f"Unknown program ids: {', '.join(unknown)}")
                return 1
            links = [link for link in links if link.id in args.only]
        result = fetch_programs(client, links)
    print(
        f"Parsed {len(result.programs)} programs, {len(result.failed)} failed, "
        f"{result.skipped} skipped (certificates/other)"
    )
    for failure in result.failed:
        print(f"FAILED {failure.url}: {failure.reason}")
    if not result.programs:
        print("No programs parsed; nothing written")
        return 1
    write_json(out, [program.to_json() for program in result.programs])
    print(f"Wrote {out}")
    return PARTIAL_FAILURE_EXIT_CODE if result.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
