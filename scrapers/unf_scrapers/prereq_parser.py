"""Turn prerequisite sentences into the planner's ``PrereqNode`` and/or trees.

Sources: the Banner prerequisite HTML (preferred) and the ``Prerequisite:`` /
``Co-requisite:`` lines of the catalog description (fallback). Text that cannot be
interpreted safely is kept as ``{"raw": text}``; a course code is never dropped silently.
Operator precedence follows the catalog convention: ``or`` binds tighter than ``and``.
Known limitation: a Title Case name or a parenthesized text group right after a course code
(``MAC 2311 Calculus I``, ``MUO 3503 (Opera Ensemble)``) is treated as a course title and dropped.
"""

import argparse
import html
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from bs4 import BeautifulSoup

from unf_scrapers import course_code
from unf_scrapers.json_output import DATA_DIR, write_json

PrereqNode = dict[str, Any]

_CODE = r"[A-Z]{3}\s?-?[0-9]{4}[A-Z]?"
_CODE_RE = re.compile(rf"\b{_CODE}\b")
_SLASH_CODES_RE = re.compile(r"\b([A-Z]{3})\s?([0-9]{4}[A-Z]?)/([0-9]{4}[A-Z]?)\b")
_LABEL_RE = re.compile(
    r"(?i)(?P<recommended>recommended\s+)?"
    r"(?P<label>pre-?requisites?/co-?requisites?|pre-?requisites?|co-?requisites?)(?:\s*:|(?=\s+" + _CODE + "))"
)
_LEADING_FILLER_RE = re.compile(
    r"(?i)^(?:students\s+must\s+(?:have\s+)?complete[d]?\s+)+"
)
_ONE_OF_RE = re.compile(r"(?i)^one\s+of\s+")
_FILLER_RE = re.compile(r"(?i)\b(?:(?:(?:successful|satisfactory)\s+)?completion\s+of|either|both)\s+")
_BANNER_OPENING_RE = re.compile(rf"^Prior to taking {_CODE},\s*students must (?:have )?complete(?:d)?\s*")
_COURSE_NAME_RE = re.compile(r"(?:[A-Z][\w&'/-]*|[0-9]+)(?:\s+(?:[A-Z][\w&'/-]*|[0-9]+|of|to|in|for|the))*")
_ABBREVIATIONS = ("Sr", "Jr", "Dr", "Mr", "Ms", "Mrs", "Prof", "Dept", "No", "St", "Mt", "U\\.S", "Ph\\.D", "e\\.g", "i\\.e")
# A period ends a sentence when a capital follows, unless it closes an abbreviation. "etc." is the
# exception: it ends the sentence only when a course code follows.
_SENTENCE_END_RE = re.compile(
    "(?:" + "".join(rf"(?<!\b{a})" for a in _ABBREVIATIONS) + r"(?<!\betc)\.(?=\s+[A-Z])"
    rf"|(?<=\betc)\.(?=\s+{_CODE}))"
)
_MAX_PAREN_DEPTH = 50
_PERMISSION_RE = re.compile(r"(?i)permission|consent|approval")

_BETTER = r"(?:\s+(?i:or)\s+(?i:better|higher|above))"
_GRADE_LETTER = r'"?(?P<{name}>[A-D][+-]?)"?(?![A-Za-z])'
_IN_COURSE = r"(?P<{name}>\s+(?i:in)(?=\s+" + _CODE.replace("{", "{{").replace("}", "}}") + r"))?"
_TOKEN_RE = re.compile(
    "|".join(
        [
            r"(?P<conc>\(\s*(?i:may\s+be\s+taken\s+concurrently|concurrent(?:ly)?(?:\s+enrollment)?)\.?\s*\)"
            r"|(?i:\bor\s+concurrent(?:ly|\s+enrollment)?\b|\bmay\s+be\s+taken\s+concurrently\b))",
            r"(?P<grade_a>(?:(?i:with)\s+(?:(?i:an?)\s+)?)?(?:(?i:minimum)\s+)?(?i:grade\s+of)\s+"
            + _GRADE_LETTER.format(name="a")
            + f"{_BETTER}?"
            + _IN_COURSE.format(name="in_a")
            + ")",
            r"(?P<grade_c>\(\s*" + _GRADE_LETTER.format(name="c") + _BETTER + r"\s*\))",
            r"(?P<grade_b>(?:(?i:with)\s+(?:(?i:an?)\s+)?)?(?<![A-Za-z0-9])"
            + _GRADE_LETTER.format(name="b")
            + r"(?:\s+(?i:grade))?"
            + _BETTER
            + _IN_COURSE.format(name="in_b")
            + ")",
            rf"(?P<code>\b{_CODE}\b)",
            r"(?P<or_>(?i:\band/or\b|\bor\b))",
            r"(?P<and_>(?i:\band\b|\bplus\b)|&)",
            r"(?P<comma>,)",
            r"(?P<semi>;)",
            r"(?P<lp>\()",
            r"(?P<rp>\))",
        ]
    )
)


class _ParseError(Exception):
    """Raised when text cannot be turned into a trustworthy tree."""


class _Token(NamedTuple):
    """One lexical item; ``before`` marks a grade that applies to the course that follows."""

    kind: str
    value: str = ""
    before: bool = False


class _Term(NamedTuple):
    """An operand of a conjunction, flagged when it is itself a top-level ``or`` chain."""

    node: PrereqNode
    is_or: bool


class _Segment(NamedTuple):
    """A comma-separated piece; ``kind`` is its own top-level conjunction (``and``/``or``) if any."""

    node: PrereqNode
    kind: str | None


@dataclass(frozen=True)
class PrereqText:
    """Prerequisite and corequisite sentences found in a catalog description."""

    prerequisite: str | None
    corequisite: str | None


def clean_text(text: str) -> str:
    """Normalize entities, quotes, whitespace, slash code pairs, filler words and the final period."""
    cleaned = html.unescape(text)
    cleaned = re.sub("[\u201c\u201d\u201e\ufffd]", '"', cleaned)
    cleaned = " ".join(cleaned.split())
    cleaned = _SLASH_CODES_RE.sub(r"(\1 \2 and \1 \3)", cleaned)
    cleaned = cleaned.rstrip(". ")
    return _LEADING_FILLER_RE.sub("", _FILLER_RE.sub("", cleaned)).strip()


def _first_sentence(text: str) -> str:
    """Return ``text`` up to the first sentence end outside parentheses.

    Only the first sentence is kept on purpose: later sentences in a catalog line are description
    prose (on the 2026-2027 catalog none continues the prerequisite). Common abbreviations
    (``Sr.``, ``Dr.``, ``Dept.``, ``U.S.``, ``Ph.D.``, ``e.g.`` ...) do not end a sentence and ``etc.``
    does only before a course code. Unbalanced parentheses are ignored rather than swallowing the line.
    """
    balanced = text.count("(") == text.count(")")
    depth, scanned = 0, 0
    for match in _SENTENCE_END_RE.finditer(text):
        if not balanced:
            return text[: match.start()]
        depth += text.count("(", scanned, match.start()) - text.count(")", scanned, match.start())
        scanned = match.start()
        if depth <= 0:
            return text[: match.start()]
    return text


def _opens_sentence(line: str, start: int) -> bool:
    """Return True when only whitespace, or whitespace after ``.``/``!``/``?``, precedes ``start``."""
    end = start
    while end > 0 and line[end - 1].isspace():
        end -= 1
    return end == 0 or (end < start and line[end - 1] in ".!?")


def _line_labels(line: str) -> list[re.Match[str]]:
    """Find the labels of a line: all of them when it starts with one, else those opening a sentence."""
    labels = list(_LABEL_RE.finditer(line))
    if labels and not line[: labels[0].start()].strip():
        return labels
    return [m for m in labels if _opens_sentence(line, m.start())]


def extract_catalog_text(description: str) -> PrereqText:
    """Find the prerequisite and corequisite sentences of a catalog description.

    Repeated lines of the same kind are joined with ``; `` (a conjunction).
    """
    found: dict[str, list[str]] = {"prerequisite": [], "corequisite": []}
    for line in description.splitlines():
        labels = _line_labels(line)
        if not labels:
            continue
        for match, following in zip(labels, [*labels[1:], None], strict=True):
            end = following.start() if following else len(line)
            content = _first_sentence(line[match.end() : end].strip()).strip(" .")
            label = match.group("label").lower()
            field = "corequisite" if label.startswith("co") or "/" in label else "prerequisite"
            if content and not match.group("recommended") and content not in found[field]:
                found[field].append(content)
    return PrereqText("; ".join(found["prerequisite"]) or None, "; ".join(found["corequisite"]) or None)


def extract_banner_text(banner_html: str) -> str | None:
    """Return the prerequisite sentence from Banner HTML, or None when there is none."""
    text = " ".join(BeautifulSoup(banner_html, "html.parser").get_text(" ").split())
    text = _BANNER_OPENING_RE.sub("", text)
    if not text or "no prerequisite information" in text.lower():
        return None
    return text


def _push_text(tokens: list[_Token], raw: str) -> None:
    """Append a text token for ``raw`` unless it is only punctuation and whitespace."""
    text = raw.strip(" .")
    if text:
        tokens.append(_Token("text", text))


def _token_from_match(match: re.Match[str]) -> _Token:
    """Convert one tokenizer match into a token."""
    kind = match.lastgroup or ""
    if kind == "code":
        return _Token("code", course_code.normalize(match.group()))
    if kind.startswith("grade"):
        suffix = kind[-1]
        return _Token("grade", match.group(suffix), before=bool(match.groupdict().get(f"in_{suffix}")))
    return _Token(kind.rstrip("_"))


def _tokenize(text: str) -> list[_Token]:
    """Split cleaned text into tokens; grade phrases win over the ``or`` inside ``or better``."""
    tokens: list[_Token] = []
    position = 0
    for match in _TOKEN_RE.finditer(text):
        _push_text(tokens, text[position : match.start()])
        tokens.append(_token_from_match(match))
        position = match.end()
    _push_text(tokens, text[position:])
    return tokens


def _drop_course_names(tokens: list[_Token]) -> list[_Token]:
    """Remove Title Case names and parenthesized text groups that directly follow a course code."""
    kept: list[_Token] = []
    index = 0
    while index < len(tokens):
        previous_is_code = bool(kept) and kept[-1].kind == "code"
        token = tokens[index]
        if previous_is_code and token.kind == "text" and _COURSE_NAME_RE.fullmatch(token.value):
            index += 1
        elif previous_is_code and [t.kind for t in tokens[index : index + 3]] == ["lp", "text", "rp"]:
            index += 3
        else:
            kept.append(token)
            index += 1
    return kept


def _fold_text(tokens: list[_Token]) -> list[_Token]:
    """Merge parenthesized text and adjacent text pieces (including ones joined by and/or) into one."""
    folded: list[_Token] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if [t.kind for t in tokens[index : index + 3]] == ["lp", "text", "rp"]:
            token = _Token("text", f"({tokens[index + 1].value})")
            index += 2
        if token.kind == "text" and folded and folded[-1].kind == "text":
            folded[-1] = _Token("text", f"{folded[-1].value} {token.value}")
        elif token.kind in ("and", "or") and _joins_text(folded, tokens, index):
            folded[-1] = _Token("text", f"{folded[-1].value} {token.kind} {tokens[index + 1].value}")
            index += 1
        else:
            folded.append(token)
        index += 1
    return folded


def _joins_text(folded: list[_Token], tokens: list[_Token], index: int) -> bool:
    """Return True when the operator at ``index`` sits between two text pieces."""
    return (
        bool(folded)
        and folded[-1].kind == "text"
        and index + 1 < len(tokens)
        and tokens[index + 1].kind == "text"
    )


def _take_trailing(tokens: list[_Token], kind: str) -> tuple[list[_Token], str | None]:
    """Pop a lone trailing grade or concurrent marker, which then applies to every course."""
    singles = [t for t in tokens if t.kind == kind and not t.before]
    if len(singles) == 1 and tokens and tokens[-1] == singles[0]:
        return tokens[:-1], singles[0].value or "concurrent"
    return tokens, None


def _course_node(code: str, min_grade: str | None = None, coreq: bool = False) -> PrereqNode:
    """Build a course node with the key order course, minGrade, coreq."""
    node: PrereqNode = {"course": code}
    if min_grade:
        node["minGrade"] = min_grade
    if coreq:
        node["coreq"] = True
    return node


def _annotate(node: PrereqNode, min_grade: str | None = None, coreq: bool = False) -> PrereqNode:
    """Return a copy of ``node`` whose ungraded courses get ``min_grade`` and, if set, ``coreq``."""
    if "course" in node:
        return _course_node(node["course"], node.get("minGrade") or min_grade, bool(node.get("coreq")) or coreq)
    for kind in ("and", "or"):
        if kind in node:
            return {kind: [_annotate(child, min_grade, coreq) for child in node[kind]]}
    return node


class _Parser:
    """Recursive-descent parser over tokens: expr, part, segment, or-term, atom."""

    def __init__(self, tokens: list[_Token], bare_list_kind: str = "and") -> None:
        self.tokens = tokens
        self.bare_list_kind = bare_list_kind
        self.position = 0
        self.depth = 0

    def parse(self) -> PrereqNode:
        """Parse the whole token list or raise ``_ParseError``."""
        node = self._expr(self.bare_list_kind)
        if self._peek() is not None:
            raise _ParseError("unexpected trailing token")
        return node

    def _peek(self) -> _Token | None:
        """Return the next token without consuming it."""
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def _next(self) -> _Token:
        """Consume and return the next token."""
        token = self._peek()
        if token is None:
            raise _ParseError("unexpected end")
        self.position += 1
        return token

    def _accept(self, *kinds: str) -> _Token | None:
        """Consume the next token if its kind is one of ``kinds``."""
        token = self._peek()
        if token is not None and token.kind in kinds:
            self.position += 1
            return token
        return None

    def _expr(self, first_bare_kind: str = "and") -> PrereqNode:
        """Semicolon-separated parts are conjunctions; ``first_bare_kind`` applies to the first part only."""
        parts = [self._part(first_bare_kind)]
        while self._accept("semi"):
            parts.append(self._part())
        return parts[0] if len(parts) == 1 else {"and": parts}

    def _part(self, bare_kind: str = "and") -> PrereqNode:
        """Comma-separated segments joined by the word that starts the last segment.

        Without a joiner word the list is an ``and`` (an ``or`` for the first part after "one of"). Pinned behavior:
        "A, or B and C" is ``or[A, and[B, C]]`` and "A, B, or C and D" is ``or[A, B, and[C, D]]``.
        """
        segments = [self._segment()]
        operators: list[str | None] = []
        while self._accept("comma"):
            operator = self._accept("and", "or")
            operators.append(operator.kind if operator else None)
            segments.append(self._segment())
        if len(segments) == 1:
            return segments[0].node
        joiner = operators[-1]
        if not all(op is None for op in operators[:-1]) and any(op != joiner for op in operators[:-1]):
            raise _ParseError("mixed list operators")
        kind = joiner or bare_kind
        checked = segments if joiner is None else segments[:-1] if len(segments) >= 3 else []
        if any(s.kind not in (None, kind) for s in checked):
            raise _ParseError("ambiguous comma list")
        return {kind: [s.node for s in segments]}

    def _segment(self) -> _Segment:
        """Conjunction of or-terms; a trailing ``or permission`` is hoisted over the conjunction."""
        terms = [self._or_term()]
        while self._accept("and"):
            terms.append(self._or_term())
        if len(terms) == 1:
            return _Segment(terms[0].node, "or" if terms[0].is_or else None)
        last = terms[-1]
        if last.is_or and _is_permission(last.node["or"][-1]):
            rest = last.node["or"][:-1]
            conjunction = [t.node for t in terms[:-1]] + [rest[0] if len(rest) == 1 else {"or": rest}]
            return _Segment({"or": [{"and": conjunction}, last.node["or"][-1]]}, "or")
        return _Segment({"and": [t.node for t in terms]}, "and")

    def _or_term(self) -> _Term:
        """Atoms joined by ``or``; ``or`` binds tighter than ``and``."""
        atoms = [self._atom()]
        while self._accept("or"):
            atoms.append(self._atom())
        return _Term(atoms[0] if len(atoms) == 1 else {"or": atoms}, len(atoms) > 1)

    def _atom(self) -> PrereqNode:
        """A parenthesized group, a course with its grade and concurrency, or a text piece."""
        token = self._next()
        if token.kind == "lp":
            self.depth += 1
            if self.depth > _MAX_PAREN_DEPTH:
                raise _ParseError("parentheses nested too deeply")
            node = self._expr()
            if not self._accept("rp"):
                raise _ParseError("unbalanced parenthesis")
            self.depth -= 1
            return self._suffixes(node)
        if token.kind == "text":
            if ":" in token.value:
                raise _ParseError("colon in text")
            return {"raw": token.value}
        if token.kind == "grade" and token.before:
            code = self._next()
            if code.kind != "code":
                raise _ParseError("grade not followed by a course")
            return self._suffixes(_course_node(code.value, token.value))
        if token.kind == "code":
            return self._suffixes(_course_node(token.value))
        raise _ParseError(f"unexpected {token.kind}")

    def _suffixes(self, node: PrereqNode) -> PrereqNode:
        """Apply the grade and concurrent marker that follow ``node``; a repeated kind is an error."""
        markers: dict[str, _Token] = {}
        while (marker := self._accept("grade", "conc")) is not None:
            if "raw" in node or marker.kind in markers:
                raise _ParseError("grade or concurrency misplaced")
            markers[marker.kind] = marker
        if not markers:
            return node
        grade = markers.get("grade")
        return _annotate(node, grade.value if grade else None, "conc" in markers)


def _is_permission(node: PrereqNode) -> bool:
    """Return True for a text node that asks for permission, consent or approval."""
    return "raw" in node and _PERMISSION_RE.search(node["raw"]) is not None


def _normalize(node: PrereqNode) -> PrereqNode:
    """Merge nested same-kind groups, collapse single-child groups, dedupe and tidy raw text."""
    for kind in ("and", "or"):
        if kind in node:
            children: list[PrereqNode] = []
            seen: set[str] = set()
            for child in map(_normalize, node[kind]):
                for item in child[kind] if kind in child else [child]:
                    key = json.dumps(item, sort_keys=True)
                    if key not in seen:
                        seen.add(key)
                        children.append(item)
            return children[0] if len(children) == 1 else {kind: children}
    if "raw" in node:
        return {"raw": re.sub(r"(?i)^the\s+", "", node["raw"])}
    return node


def _leaves(node: PrereqNode) -> Iterator[PrereqNode]:
    """Yield every course and raw leaf of a tree."""
    for kind in ("and", "or"):
        if kind in node:
            for child in node[kind]:
                yield from _leaves(child)
            return
    yield node


def _is_complete(tree: PrereqNode, cleaned: str) -> bool:
    """Return True when the tree has a course and accounts for every code in ``cleaned``."""
    leaves = list(_leaves(tree))
    present = {leaf["course"] for leaf in leaves if "course" in leaf}
    mentioned = {course_code.normalize(m.group()) for m in _CODE_RE.finditer(cleaned)}
    for leaf in leaves:
        if "raw" in leaf:
            present |= {course_code.normalize(m.group()) for m in _CODE_RE.finditer(leaf["raw"])}
    return any("course" in leaf for leaf in leaves) and mentioned <= present


def parse_prereq(text: str, *, coreq: bool = False) -> PrereqNode:
    """Parse one prerequisite sentence into a ``PrereqNode``; ``{"raw": text}`` when unsure.

    Never raises. Only empty or whitespace-only input yields an empty ``raw`` (callers skip those).
    """
    cleaned = clean_text(text) or text.strip()
    one_of = _ONE_OF_RE.match(cleaned) is not None
    tokens = _fold_text(_drop_course_names(_tokenize(_ONE_OF_RE.sub("", cleaned))))
    tokens, concurrent = _take_trailing(tokens, "conc")
    tokens, grade = _take_trailing(tokens, "grade")
    try:
        tree = _Parser(tokens, "or" if one_of else "and").parse()
    except (_ParseError, RecursionError):
        return {"raw": cleaned}
    tree = _normalize(_annotate(tree, grade, coreq or concurrent is not None))
    return tree if _is_complete(tree, cleaned) else {"raw": cleaned}


def build_prereqs(
    descriptions: Mapping[str, str | None], banner_html: Mapping[str, str | None] | None = None
) -> dict[str, PrereqNode]:
    """Build ``prereqs.json`` content: Banner text wins, corequisites come from the catalog line."""
    prereqs: dict[str, PrereqNode] = {}
    for code in sorted(descriptions):
        catalog = extract_catalog_text(descriptions[code] or "")
        banner = extract_banner_text(banner_html.get(code) or "") if banner_html else None
        trees = []
        if banner or catalog.prerequisite:
            trees.append(parse_prereq(banner or catalog.prerequisite or ""))
        if catalog.corequisite:
            trees.append(parse_prereq(catalog.corequisite, coreq=True))
        if trees:
            prereqs[code] = _normalize({"and": trees})
    return prereqs


def has_raw(node: PrereqNode) -> bool:
    """Return True when the tree contains at least one ``raw`` node."""
    return any("raw" in leaf for leaf in _leaves(node))


def parse_report(prereqs: Mapping[str, PrereqNode]) -> dict[str, float | int]:
    """Count fully parsed and raw-containing trees, keyed like ``meta.parseReport``."""
    raw = sum(has_raw(node) for node in prereqs.values())
    parsed = len(prereqs) - raw
    return {
        "prereqsParsed": parsed,
        "prereqsRaw": raw,
        "prereqParseRate": parsed / len(prereqs) if prereqs else 0.0,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Write ``prereqs.json`` from ``courses.json`` (and optional Banner HTML) and print the report."""
    parser = argparse.ArgumentParser(description="Parse course prerequisites into and/or trees.")
    parser.add_argument("--courses", type=Path, default=DATA_DIR / "courses.json")
    parser.add_argument("--banner", type=Path, help="JSON file mapping course code to Banner prerequisite HTML")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "prereqs.json")
    args = parser.parse_args(argv)
    courses = json.loads(args.courses.read_text(encoding="utf-8"))
    banner = json.loads(args.banner.read_text(encoding="utf-8")) if args.banner else None
    prereqs = build_prereqs({code: (course or {}).get("description") for code, course in courses.items()}, banner)
    write_json(args.out, prereqs)
    report = parse_report(prereqs)
    print(
        f"Parsed {report['prereqsParsed']}/{len(prereqs)} ({report['prereqParseRate']:.1%}) fully, "
        f"{report['prereqsRaw']} with raw -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
