"""Notes: Markdown files in ``notes/``, ``projects/``, and ``islands/``.

The folders are in a notes repository; ``islands/<code>/`` holds the notes
of one research island.

A note may start with YAML front matter that sets its labels::

    ---
    classification: "personal"
    tlp: "TLP:GREEN"
    ---

A note cites a work or a version in Pandoc style, for example
``[@w:short, p.12]``, ``[@v:short@published, p. 3-5]``, or several
citations in one bracket separated by ``;``.

A paragraph is a block of text lines between blank lines. Headings, list
items, code blocks, block quotes, tables, HTML blocks, link reference
definitions, thematic breaks, and the front matter are not paragraphs.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from csarc_skypiea.content_read import read_content

NOTE_DIRS = ("notes", "projects", "islands")
NOTE_SUFFIX = ".md"
_BRACKET = re.compile(r"\[([^\[\]]*@[wv]:[^\[\]]*)\]")
# An optional prefix such as "see", the ID, then an optional page locator.
_CITATION = re.compile(
    r"^[^@]*?-?@(?P<id>[wv]:[^\s,;\]]+)"
    r"(?:\s*,\s*(?:p|pp)\.\s*(?P<first>\d+)"
    r"(?:\s*[-\u2013]\s*(?P<last>\d+))?)?\s*$"
)
# Text that looks like a citation.
_CITE_MARK = re.compile(r"@[wv]:")
_FRONT_LABEL = re.compile(r"^classification[ \t]*:", re.MULTILINE)
_FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
# Markdown block starts that are not paragraphs; leading spaces are removed.
_FENCE = re.compile(r"(`{3,}|~{3,})")
_HEADING = re.compile(r"#{1,6}(?:\s|$)")
_BREAK = re.compile(r"([-*_])(?:\s*\1){2,}\s*$")
_LIST_ITEM = re.compile(r"(?:[-+*]|\d{1,9}[.)])(?:\s|$)")
_LINK_DEFINITION = re.compile(r"\[[^\]^][^\]]*\]:\s*\S")
_SETEXT = re.compile(r"(?:=+|-+)\s*$")
_TABLE_DELIMITER = re.compile(r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
# Leading spaces from this width make an indented code block.
CODE_INDENT = 4


@dataclass(frozen=True)
class Citation:
    """One citation in a note.

    Attributes:
        id: The cited work ID (``w:``) or version ID (``v:``).
        line: The line number in the note.
        first_page: The first cited page, if any.
        last_page: The last cited page, if any.
    """

    id: str
    line: int
    first_page: int | None = None
    last_page: int | None = None


@dataclass
class Note:
    """One note and the labels and citations it has."""

    path: str
    classification: str | None = None
    tlp: str | None = None
    citations: list[Citation] = field(default_factory=list)
    uncited: list[int] = field(default_factory=list)
    """The first line of each paragraph that has no citation."""
    damaged: bool = False
    """Some of the note was not understood, so its labels are unknown."""


def parse_note(path: str, text: str) -> tuple[Note, list[str]]:
    """Return a note and the problems in its front matter and citations."""
    note = Note(path)
    problems: list[str] = []
    body_start = 0
    if match := _FRONT.match(text):
        body_start = match.group(0).count("\n")
        _read_front(note, match.group(1), problems)
    elif text.lstrip("\ufeff").startswith("---"):
        # Front matter that is not closed or does not start the file.
        note.damaged = bool(_FRONT_LABEL.search(text))
    lines = text.splitlines()
    cited: set[int] = set()
    for number, line in enumerate(lines[body_start:], body_start + 1):
        for bracket in _BRACKET.finditer(line):
            cited.add(number)
            for part in bracket.group(1).split(";"):
                if "@" in part:
                    _read_citation(note, part, number, problems)
        if _CITE_MARK.search(_BRACKET.sub("", line)):
            note.damaged = True
    note.uncited = [
        first
        for first, last in paragraphs(lines, body_start)
        if not any(number in cited for number in range(first, last + 1))
    ]
    note.damaged = note.damaged or bool(problems)
    return note, problems


def paragraphs(lines: list[str], start: int = 0) -> list[tuple[int, int]]:
    """Return the first and last line number of each paragraph.

    The scan starts at index ``start`` of ``lines``, for example after the
    front matter. Line numbers start at 1. The rules follow CommonMark
    loosely: when a line is not clearly a paragraph line, it is not one.
    """
    scan = _BlockScan()
    for number, raw in enumerate(lines[start:], start + 1):
        scan.feed(number, raw)
    scan.close()
    return scan.found


@dataclass
class _BlockScan:
    """The state of a paragraph scan, one line at a time."""

    found: list[tuple[int, int]] = field(default_factory=list)
    # Line numbers and first line of the open paragraph.
    block: list[int] = field(default_factory=list)
    first: str = ""
    # An open block that is not a paragraph, for example a block quote.
    other: bool = False
    # The opening fence of an open code block.
    fence: str = ""
    comment: bool = False
    in_list: bool = False
    after_blank: bool = True

    def close(self) -> None:
        """Record the open paragraph, if any."""
        if self.block:
            self.found.append((self.block[0], self.block[-1]))
            self.block.clear()

    def feed(self, number: int, raw: str) -> None:
        """Read one line."""
        line = raw.expandtabs(CODE_INDENT)
        text = line.strip()
        indent = len(line) - len(line.lstrip())
        if self._skip_code_or_comment(text):
            return
        if not text:
            self.close()
            self.other = False
            self.after_blank = True
            return
        blank_before, self.after_blank = self.after_blank, False
        if self.block and self._continue_paragraph(number, text, indent):
            return
        self.close()
        if not self.other:
            self._start(number, text, indent, blank_before)

    def _skip_code_or_comment(self, text: str) -> bool:
        if self.fence:
            if set(text) == {self.fence[0]} and len(text) >= len(self.fence):
                self.fence = ""
            return True
        if self.comment:
            self.comment = "-->" not in text
            return True
        return False

    def _continue_paragraph(self, number: int, text: str, indent: int) -> bool:
        """Add a line to the open paragraph; return False if it ends it."""
        if indent < CODE_INDENT:
            if _SETEXT.match(text):
                self.block.clear()  # the paragraph is a setext heading
                return True
            if _starts_block(text):
                return False
        if _is_table(self.first, text, len(self.block)):
            self.block.clear()
            self.other = True
        else:
            self.block.append(number)
        return True

    def _start(
        self, number: int, text: str, indent: int, blank_before: bool
    ) -> None:
        """Read a line that is not in an open block."""
        if opened := _FENCE.match(text):
            self.fence = opened.group(1)
            self.in_list = self.in_list and indent > 0
            return
        lazy = not blank_before and not _starts_block(text)
        if self.in_list and (indent > 0 or lazy):
            return  # a continuation line of a list item
        self.in_list = False
        if indent >= CODE_INDENT or _HEADING.match(text) or _BREAK.match(text):
            return
        if _LIST_ITEM.match(text):
            self.in_list = True
        elif text.startswith("<!--"):
            self.comment = "-->" not in text
        elif text.startswith(("<", ">", "|")) or _LINK_DEFINITION.match(text):
            self.other = True
        else:
            self.block.append(number)
            self.first = text


def _starts_block(text: str) -> bool:
    """Return whether a line ends an open paragraph and starts a block."""
    return bool(
        _FENCE.match(text)
        or _HEADING.match(text)
        or _BREAK.match(text)
        or _LIST_ITEM.match(text)
        or text.startswith(">")
    )


def _is_table(first: str, text: str, size: int) -> bool:
    """Return whether a line under one paragraph line makes a table."""
    return (
        size == 1
        and "|" in first
        and "|" in text
        and bool(_TABLE_DELIMITER.match(text))
    )


def _read_front(note: Note, text: str, problems: list[str]) -> None:
    try:
        front = yaml.safe_load(text) or {}
    except yaml.YAMLError, ValueError, RecursionError:
        front = None
    if not isinstance(front, dict):
        problems.append(f"{note.path}: front matter: must be a YAML mapping")
        return
    for key in ("classification", "tlp"):
        value = front.get(key)
        if value is None:
            continue
        if isinstance(value, str) and value:
            setattr(note, key, value)
        else:
            problems.append(f"{note.path}: {key}: must be a non-empty string")


def _read_citation(
    note: Note, part: str, number: int, problems: list[str]
) -> None:
    cited = _CITATION.match(part)
    if cited is None:
        problems.append(
            f"{note.path}:{number}: citation '{part.strip()}' is not valid; "
            "allowed: '@<id>', '@<id>, p.<page>' or "
            "'@<id>, pp.<first>-<last>'; separate several citations with "
            "';' inside one bracket, for example [@w:a, p.1; @w:b, pp.2-3]"
        )
        return
    first = cited.group("first")
    last = cited.group("last") or first
    note.citations.append(
        Citation(
            cited.group("id"),
            number,
            int(first) if first else None,
            int(last) if last else None,
        )
    )


def load_notes(root: Path) -> tuple[list[Note], list[str]]:
    """Return every note under the folders of ``NOTE_DIRS``, and problems."""
    notes: list[Note] = []
    problems: list[str] = []
    for folder in NOTE_DIRS:
        for path in sorted((root / folder).rglob(f"*{NOTE_SUFFIX}")):
            relative = path.relative_to(root).as_posix()
            try:
                text = read_content(path)
            except (OSError, ValueError) as error:
                # An OSError text holds the local path, so only its reason.
                reason = getattr(error, "strerror", None) or error
                notes.append(Note(relative, damaged=True))
                problems.append(f"{relative}: cannot be read: {reason}")
                continue
            note, found = parse_note(relative, text)
            notes.append(note)
            problems.extend(found)
    return notes, problems
