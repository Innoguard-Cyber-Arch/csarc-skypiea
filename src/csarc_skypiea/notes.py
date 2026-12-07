"""Notes: Markdown files in ``notes/`` and ``projects/`` of a notes repository.

A note may start with YAML front matter that sets its labels::

    ---
    classification: "personal"
    tlp: "TLP:GREEN"
    ---

A note cites a work or a version in Pandoc style, for example
``[@w:short, p.12]``, ``[@v:short@published, p. 3-5]``, or several
citations in one bracket separated by ``;``.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

NOTE_DIRS = ("notes", "projects")
NOTE_SUFFIX = ".md"
_BRACKET = re.compile(r"\[([^\[\]]*@[wv]:[^\[\]]*)\]")
# An optional prefix such as "see", the ID, then an optional page locator.
_CITATION = re.compile(
    r"^[^@]*?-?@(?P<id>[wv]:[^\s,;\]]+)"
    r"(?:\s*,\s*(?:p|pp)\.\s*(?P<first>\d+)"
    r"(?:\s*[-\u2013]\s*(?P<last>\d+))?)?\s*$"
)
_FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)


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


def parse_note(path: str, text: str) -> tuple[Note, list[str]]:
    """Return a note and the problems in its front matter and citations."""
    note = Note(path)
    problems: list[str] = []
    body_start = 0
    if match := _FRONT.match(text):
        body_start = match.group(0).count("\n")
        _read_front(note, match.group(1), problems)
    lines = text.splitlines()
    for number, line in enumerate(lines[body_start:], body_start + 1):
        for bracket in _BRACKET.finditer(line):
            for part in bracket.group(1).split(";"):
                if "@" in part:
                    _read_citation(note, part, number, problems)
    return note, problems


def _read_front(note: Note, text: str, problems: list[str]) -> None:
    try:
        front = yaml.safe_load(text) or {}
    except yaml.YAMLError:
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
            f"{note.path}:{number}: citation '{part.strip()}' is not "
            "'@<id>' or '@<id>, p.<page>'"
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
    """Return every note under ``notes/`` and ``projects/``, and problems."""
    notes: list[Note] = []
    problems: list[str] = []
    for folder in NOTE_DIRS:
        for path in sorted((root / folder).rglob(f"*{NOTE_SUFFIX}")):
            relative = path.relative_to(root).as_posix()
            note, found = parse_note(relative, path.read_text(encoding="utf-8"))
            notes.append(note)
            problems.extend(found)
    return notes, problems
