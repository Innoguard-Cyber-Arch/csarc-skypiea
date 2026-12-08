"""Research islands: one research topic in ``islands/<code>/`` of a notes repo.

``islands/<code>/island.yaml`` describes the island: its question, kind
(``once`` or ``long``), status, and the source cards it uses (see the
research-islands-and-local-gui ADR). Source cards stay in ``sources/`` and
are shared by the whole workspace; an island lists only card IDs and an
optional topic path for each card. Notes of the island are the Markdown
files in its folder. Everything an island shows, such as its queue,
citations, and progress, is computed and never stored.

The functions here return data; the CLI prints it.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml

from csarc_skypiea.cards import (
    SourceCard,
    dump_quoted,
    is_short_code,
    write_atomic,
)
from csarc_skypiea.collect import blocked_versions
from csarc_skypiea.notes import NOTE_SUFFIX, Note
from csarc_skypiea.store import ContentStore

ISLANDS_DIR = "islands"
ISLAND_FILE = "island.yaml"
SCHEMA_FILE = "island.schema.json"
KINDS = ("once", "long")
ISLAND_STATUSES = ("active", "concluded", "archived")
DEFAULT_REVIEW_DAYS = 30
# Patterns shared with the JSON Schema; tests compare both.
CARD_ID = re.compile(r"w:[a-z0-9][a-z0-9._-]{0,119}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TOPIC_NAME = re.compile(r"[^/\s](?:[^/]*[^/\s])?")
TOPIC_PATH = re.compile(r"[^/\s](?:[^/]*[^/\s])?(?:/[^/\s](?:[^/]*[^/\s])?)*")
NOTE_PATH = re.compile(r"[^./][^/]*(?:/[^./][^/]*)*\.md")
UNSPECIFIED = "unspecified"
CODE_RULE = (
    "use lower-case letters, digits, '.', '_', and '-', start with a letter "
    "or a digit, and use at most 120 characters"
)


class IslandError(Exception):
    """An island is missing, not valid, or cannot make the change."""

    def __init__(self, message: str, problems: Sequence[str] = ()) -> None:
        """Store the message and every problem as ``<file>: <message>``."""
        super().__init__(message)
        self.problems = tuple(problems)


@dataclass
class IslandSource:
    """One source card on an island, and its topic path on that island."""

    id: str
    topic: str | None = None


@dataclass
class Island:
    """One research island, as ``island.yaml`` describes it."""

    code: str
    title: str
    question: str
    kind: str
    status: str
    created: str
    sources: list[IslandSource] = field(default_factory=list)
    topics: list[Any] | None = None
    review_every: int | None = None
    last_reviewed: str | None = None
    conclusion: str | None = None

    @property
    def folder(self) -> str:
        """Return the island folder, relative to the notes repository."""
        return f"{ISLANDS_DIR}/{self.code}"

    def source(self, card_id: str) -> IslandSource | None:
        """Return the entry of ``card_id``, or None."""
        return next((s for s in self.sources if s.id == card_id), None)

    def next_review(self) -> date | None:
        """Return the date by which a long island needs a review."""
        if self.kind != "long" or self.review_every is None:
            return None
        last = date.fromisoformat(self.last_reviewed or self.created)
        return last + timedelta(days=self.review_every)

    def review_due(self, today: date) -> bool:
        """Return whether a long island was not reviewed in its cycle."""
        due = self.next_review()
        return due is not None and today > due


def is_island_code(text: str) -> bool:
    """Return whether ``text`` follows the short-code rule of source cards."""
    return is_short_code(text)


def topic_paths(topics: Iterable[Any], prefix: str = "") -> list[str]:
    """Return every path of a valid topic tree, parents first."""
    paths: list[str] = []
    for item in topics:
        if isinstance(item, str):
            paths.append(prefix + item)
            continue
        for name, children in item.items():
            paths.append(prefix + name)
            paths += topic_paths(children, f"{prefix}{name}/")
    return paths


def schema_text() -> str:
    """Return the ``island.yaml`` JSON Schema that ships in this package."""
    return (
        files("csarc_skypiea")
        .joinpath("schemas", SCHEMA_FILE)
        .read_text(encoding="utf-8")
    )


# Reading and writing island.yaml.


def island_to_dict(island: Island) -> dict[str, Any]:
    """Return the island as plain data in file order."""
    data: dict[str, Any] = {
        "title": island.title,
        "question": island.question,
        "kind": island.kind,
        "status": island.status,
        "created": island.created,
        "sources": [
            s.id if s.topic is None else {"id": s.id, "topic": s.topic}
            for s in island.sources
        ],
    }
    optional = {
        "topics": island.topics,
        "review_every": island.review_every,
        "last_reviewed": island.last_reviewed,
        "conclusion": island.conclusion,
    }
    data |= {key: value for key, value in optional.items() if value is not None}
    return data


def dump_island(island: Island) -> str:
    """Return the island as YAML text."""
    return dump_quoted(island_to_dict(island))


def parse_island(text: str, code: str) -> Island:
    """Parse and validate the ``island.yaml`` of island ``code``.

    Raises:
        IslandError: The text is not YAML or not a valid island.
    """
    where = f"{ISLANDS_DIR}/{code}/{ISLAND_FILE}"
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise IslandError(
            _invalid(code), [f"{where}: not valid YAML: {error}"]
        ) from None
    reader = _IslandReader(where)
    island = reader.read(data, code)
    if reader.problems:
        raise IslandError(_invalid(code), reader.problems)
    return island


def _invalid(code: str) -> str:
    return (
        f"Island '{code}' is not valid: its '{ISLAND_FILE}' has problems. "
        "Fix each listed problem."
    )


class _IslandReader:
    """Validate island data and collect every problem."""

    def __init__(self, where: str) -> None:
        self.where = where
        self.problems: list[str] = []

    def add(self, at: str, message: str) -> None:
        self.problems.append(f"{self.where}: {at}: {message}")

    def text(self, data: Mapping[str, Any], key: str) -> str:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value
        self.add(key, "must be a non-empty string")
        return ""

    def choice(
        self, data: Mapping[str, Any], key: str, allowed: Sequence[str]
    ) -> str:
        value = self.text(data, key)
        if value and value not in allowed:
            self.add(key, f"'{value}' is not one of {', '.join(allowed)}")
        return value

    def day(self, data: Mapping[str, Any], key: str) -> str | None:
        value = data.get(key)
        if value is None:
            return None
        # A hand-written date without quotes reads as a date object.
        if isinstance(value, date):
            value = value.isoformat()
        if isinstance(value, str) and DATE.fullmatch(value):
            try:
                date.fromisoformat(value)
            except ValueError:
                pass
            else:
                return value
        self.add(key, "must be a date 'YYYY-MM-DD'")
        return None

    def read(self, data: object, code: str) -> Island:
        if not isinstance(data, dict):
            raise IslandError(
                _invalid(code), [f"{self.where}: must be a mapping"]
            )
        known = {
            "title",
            "question",
            "kind",
            "status",
            "created",
            "sources",
            "topics",
            "review_every",
            "last_reviewed",
            "conclusion",
        }
        for key in data:
            if key not in known:
                self.add(str(key), "unknown field")
        created = self.day(data, "created")
        if created is None and "created" not in data:
            self.add("created", "must be a date 'YYYY-MM-DD'")
        island = Island(
            code=code,
            title=self.text(data, "title"),
            question=self.text(data, "question"),
            kind=self.choice(data, "kind", KINDS),
            status=self.choice(data, "status", ISLAND_STATUSES),
            created=created or "",
            sources=self.sources(data.get("sources", [])),
            topics=self.topics(data.get("topics")),
            review_every=self.review_every(data.get("review_every")),
            last_reviewed=self.day(data, "last_reviewed"),
            conclusion=self.conclusion(data.get("conclusion")),
        )
        if island.kind == "long" and island.review_every is None:
            self.add("review_every", "is required when kind is 'long'")
        if island.status == "concluded" and island.conclusion is None:
            self.add("conclusion", "is required when status is 'concluded'")
        return island

    def sources(self, value: object) -> list[IslandSource]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.add("sources", "must be a list")
            return []
        result: list[IslandSource] = []
        seen: set[str] = set()
        for index, item in enumerate(value):
            at = f"sources[{index}]"
            source = self.source(item, at)
            if source is None:
                continue
            if source.id in seen:
                self.add(at, f"'{source.id}' is listed more than once")
                continue
            seen.add(source.id)
            result.append(source)
        return result

    def source(self, item: object, at: str) -> IslandSource | None:
        if isinstance(item, str):
            card_id, topic = item, None
        elif isinstance(item, dict):
            extra = set(item) - {"id", "topic"}
            if extra:
                self.add(at, f"unknown fields {', '.join(sorted(extra))}")
            card_id, topic = item.get("id"), item.get("topic")
            if topic is not None and not (
                isinstance(topic, str) and TOPIC_PATH.fullmatch(topic)
            ):
                self.add(f"{at}.topic", "must be a topic path such as 'a/b'")
                topic = None
        else:
            self.add(at, "must be a card ID or a mapping with 'id'")
            return None
        if not (isinstance(card_id, str) and CARD_ID.fullmatch(card_id)):
            self.add(at, "must be 'w:' and a lower-case short code")
            return None
        return IslandSource(card_id, topic)

    def topics(self, value: object, at: str = "topics") -> list[Any] | None:
        if value is None:
            return None
        if not isinstance(value, list):
            self.add(at, "must be a list of names or one-key mappings")
            return None
        for index, item in enumerate(value):
            where = f"{at}[{index}]"
            if isinstance(item, str):
                if not TOPIC_NAME.fullmatch(item):
                    self.add(where, "must be a topic name without '/'")
            elif isinstance(item, dict) and len(item) == 1:
                name, children = next(iter(item.items()))
                if not (isinstance(name, str) and TOPIC_NAME.fullmatch(name)):
                    self.add(where, "must be a topic name without '/'")
                self.topics(children, f"{where}.{name}")
                if children is None:
                    self.add(f"{where}.{name}", "must list its subtopics")
            else:
                self.add(where, "must be a topic name or a one-key mapping")
        return value

    def review_every(self, value: object) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            self.add("review_every", "must be a positive number of days")
            return None
        return value

    def conclusion(self, value: object) -> str | None:
        if value is None:
            return None
        if isinstance(value, str) and NOTE_PATH.fullmatch(value):
            return value
        self.add(
            "conclusion",
            "must be the path of a '.md' note inside the island folder",
        )
        return None


class IslandRepository:
    """The islands in ``<notes>/islands/``, one folder per island."""

    def __init__(self, notes: Path) -> None:
        """Use the notes repository checkout at ``notes``."""
        self.root = notes
        self.folder = notes / ISLANDS_DIR

    def path(self, code: str) -> Path:
        """Return the ``island.yaml`` path of island ``code``."""
        return self.folder / code / ISLAND_FILE

    def load(self, code: str) -> Island:
        """Return island ``code``.

        Raises:
            IslandError: The code is not valid, or the island is missing or
                not valid.
        """
        _require_code(code)
        path = self.path(code)
        if not path.is_file():
            raise IslandError(
                f"Island '{code}' was not found: '{ISLANDS_DIR}/{code}/"
                f"{ISLAND_FILE}' does not exist. Run 'csarc-skypiea island "
                "list --all' or check the code."
            )
        return parse_island(path.read_text(encoding="utf-8"), code)

    def load_valid(self) -> tuple[list[Island], list[str]]:
        """Return the valid islands, sorted by code, and every problem."""
        islands: list[Island] = []
        problems: list[str] = []
        if not self.folder.is_dir():
            return islands, problems
        for child in sorted(self.folder.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            where = f"{ISLANDS_DIR}/{child.name}"
            if not is_island_code(child.name):
                problems.append(f"{where}: folder name: must be a short code")
                continue
            path = child / ISLAND_FILE
            if not path.is_file():
                problems.append(f"{where}: '{ISLAND_FILE}' is missing")
                continue
            try:
                islands.append(
                    parse_island(path.read_text(encoding="utf-8"), child.name)
                )
            except IslandError as error:
                problems.extend(error.problems)
        return islands, problems

    def save(self, island: Island) -> Path:
        """Write ``island`` atomically and return its path."""
        return write_atomic(self.path(island.code), dump_island(island))


def _require_code(code: str) -> None:
    if not is_island_code(code):
        raise IslandError(
            f"Island code '{code}' is not valid: island codes follow the "
            f"short-code rule of source cards. Give a code that {CODE_RULE}."
        )


# Lifecycle.


def new_island(
    repository: IslandRepository,
    code: str,
    *,
    kind: str,
    title: str,
    question: str,
    today: date,
    review_every: int | None = None,
) -> Island:
    """Create island ``code`` with ``status: active`` and save it.

    Raises:
        IslandError: The code is not valid or the island already exists.
    """
    _require_code(code)
    if repository.path(code).exists():
        raise IslandError(
            f"Island '{code}' was not created: '{ISLANDS_DIR}/{code}/"
            f"{ISLAND_FILE}' already exists. Choose another code."
        )
    island = Island(
        code=code,
        title=title,
        question=question,
        kind=kind,
        status="active",
        created=today.isoformat(),
    )
    if kind == "long":
        island.review_every = review_every or DEFAULT_REVIEW_DAYS
        island.last_reviewed = island.created
    repository.save(island)
    return island


def resolve_cards(
    cards: Sequence[SourceCard], wanted: Sequence[str]
) -> list[SourceCard]:
    """Return the cards for work IDs or short codes in ``wanted``.

    Raises:
        IslandError: A wanted card does not exist.
    """
    by_id = {c.id: c for c in cards} | {c.short: c for c in cards}
    missing = [w for w in wanted if w not in by_id]
    if missing:
        names = ", ".join(f"'{m}'" for m in missing)
        raise IslandError(
            f"Cards {names} were not found: no card in 'sources/' has these "
            "IDs. Run 'csarc-skypiea inventory' or check the IDs."
        )
    return [by_id[w] for w in wanted]


def add_sources(
    island: Island, cards: Sequence[SourceCard], topic: str | None
) -> list[tuple[str, str]]:
    """Put ``cards`` on ``island`` and return ``(card ID, change)`` pairs.

    The change is ``added``, ``moved`` (the topic changed), or ``kept``.

    Raises:
        IslandError: The island is archived or the topic is not valid.
    """
    if island.status == "archived":
        raise IslandError(
            f"Island '{island.code}' was not changed: it is archived. Run "
            f"'csarc-skypiea island reopen {island.code}' first."
        )
    if topic is not None and not TOPIC_PATH.fullmatch(topic):
        raise IslandError(
            f"Topic '{topic}' is not valid: a topic path is names separated "
            "by '/', for example 'attacks/injection'. Give a topic path."
        )
    changes = []
    for card in cards:
        entry = island.source(card.id)
        if entry is None:
            island.sources.append(IslandSource(card.id, topic))
            changes.append((card.id, "added"))
        elif topic is not None and entry.topic != topic:
            entry.topic = topic
            changes.append((card.id, "moved"))
        else:
            changes.append((card.id, "kept"))
    return changes


def review(island: Island, today: date) -> date:
    """Record a review of a long island and return the next review date.

    Raises:
        IslandError: The island is not long or not active.
    """
    if island.kind != "long":
        raise IslandError(
            f"Island '{island.code}' was not reviewed: only 'long' islands "
            "have a review cycle. Use 'island conclude' for a 'once' island."
        )
    _require_status(island, ("active",), "reviewed")
    island.last_reviewed = today.isoformat()
    days = island.review_every or DEFAULT_REVIEW_DAYS
    return today + timedelta(days=days)


def conclude(island: Island, note: str, root: Path) -> None:
    """Mark ``island`` concluded with the conclusion note ``note``.

    Raises:
        IslandError: The island is not active, or the note path is not
            valid or does not exist.
    """
    _require_status(island, ("active",), "concluded")
    if not NOTE_PATH.fullmatch(note):
        raise IslandError(
            f"Conclusion '{note}' is not valid: it must be the path of a "
            f"'{NOTE_SUFFIX}' note inside '{island.folder}'. Give the path "
            "relative to the island folder."
        )
    if not (root / island.folder / note).is_file():
        raise IslandError(
            f"Island '{island.code}' was not concluded: note "
            f"'{island.folder}/{note}' does not exist. Write the note first."
        )
    island.status = "concluded"
    island.conclusion = note


def archive(island: Island) -> bool:
    """Mark ``island`` archived; return False if it already was."""
    if island.status == "archived":
        return False
    island.status = "archived"
    return True


def reopen(island: Island) -> None:
    """Return a concluded or archived island to ``active``.

    Raises:
        IslandError: The island is already active.
    """
    _require_status(island, ("concluded", "archived"), "reopened")
    island.status = "active"


def _require_status(
    island: Island, allowed: Sequence[str], action: str
) -> None:
    if island.status not in allowed:
        names = " or ".join(f"'{s}'" for s in allowed)
        raise IslandError(
            f"Island '{island.code}' was not {action}: its status is "
            f"'{island.status}', not {names}. Run 'csarc-skypiea island "
            f"show {island.code}' to see it."
        )


# Computed views.


@dataclass
class IslandSummary:
    """One row of the island list."""

    code: str
    title: str
    kind: str
    status: str
    cards: int
    review_due: bool


@dataclass
class IslandList:
    """What ``island list`` reports.

    Attributes:
        islands: One row per listed island, sorted by code.
        archived_hidden: The number of archived islands left out.
    """

    islands: list[IslandSummary]
    archived_hidden: int


def list_islands(
    islands: Sequence[Island], today: date, *, include_archived: bool = False
) -> IslandList:
    """Return the island rows and the number of hidden archived islands."""
    rows = []
    hidden = 0
    for island in sorted(islands, key=lambda i: i.code):
        if island.status == "archived" and not include_archived:
            hidden += 1
            continue
        rows.append(
            IslandSummary(
                code=island.code,
                title=island.title,
                kind=island.kind,
                status=island.status,
                cards=len(island.sources),
                review_due=island.status == "active"
                and island.review_due(today),
            )
        )
    return IslandList(rows, hidden)


@dataclass
class IslandCard:
    """One source card of an island, with what is known about it.

    ``stored`` and ``extracted`` are None when the stores were not read.
    A card that ``sources/`` does not have is ``missing``.
    """

    id: str
    topic: str | None
    missing: bool = False
    title: str | None = None
    status: str | None = None
    classification: str | None = None
    files: int = 0
    stored: int | None = None
    extracted: bool | None = None
    cited_by: list[str] = field(default_factory=list)


@dataclass
class QueueEntry:
    """A card or version of the island that waits for a manual download."""

    id: str
    reason: str
    title: str


@dataclass
class IslandCitation:
    """One citation in a note of the island."""

    note: str
    line: int
    id: str
    first_page: int | None
    last_page: int | None
    on_island: bool


@dataclass
class IslandProgress:
    """The progress numbers of an island.

    ``stored`` and ``extracted`` are None when the stores were not read.
    """

    cards: int
    stored: int | None
    extracted: int | None
    cited: int
    notes: int
    uncited_paragraphs: int
    review_due: bool | None
    next_review: str | None


@dataclass
class IslandHeader:
    """The fields of ``island.yaml`` that ``island show`` prints.

    ``conclusion`` is the note path relative to the notes repository.
    """

    code: str
    title: str
    question: str
    kind: str
    status: str
    created: str
    review_every: int | None
    last_reviewed: str | None
    conclusion: str | None


@dataclass
class IslandView:
    """Everything ``island show`` reports about one island."""

    island: IslandHeader
    cards: list[IslandCard]
    queue: list[QueueEntry]
    citations: list[IslandCitation]
    progress: IslandProgress
    topics: list[str]


def island_notes(island: Island, notes: Iterable[Note]) -> list[Note]:
    """Return the notes inside the island folder."""
    prefix = island.folder + "/"
    return [n for n in notes if n.path.startswith(prefix)]


def cited_work(cited: str) -> str:
    """Return the work ID of a cited work or version ID."""
    if cited.startswith("v:"):
        return "w:" + cited[2:].split("@", 1)[0]
    return cited


def show_island(
    island: Island,
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    stores: Sequence[ContentStore] | None,
    today: date,
) -> IslandView:
    """Compute the cards, queue, citations, and progress of ``island``.

    Args:
        island: The island to show.
        cards: The valid source cards of the workspace.
        notes: The notes of the notes repository.
        stores: The stores to look for files in, or None to skip them.
        today: The date to compare the review cycle with.
    """
    by_id = {c.id: c for c in cards}
    own = island_notes(island, notes)
    on_island = {s.id for s in island.sources}
    citations = [
        IslandCitation(
            note.path,
            citation.line,
            citation.id,
            citation.first_page,
            citation.last_page,
            cited_work(citation.id) in on_island,
        )
        for note in own
        for citation in note.citations
    ]
    rows = [
        _card_row(source, by_id.get(source.id), citations, stores)
        for source in island.sources
    ]
    queue = _queue(by_id.get(s.id) for s in island.sources)
    known = [r for r in rows if not r.missing]
    due = island.next_review()
    progress = IslandProgress(
        cards=len(rows),
        stored=None if stores is None else sum(1 for r in known if r.stored),
        extracted=None
        if stores is None
        else sum(1 for r in known if r.extracted),
        cited=sum(1 for r in rows if r.cited_by),
        notes=len(own),
        uncited_paragraphs=sum(len(n.uncited) for n in own),
        review_due=island.review_due(today) if due else None,
        next_review=due.isoformat() if due else None,
    )
    tree = (
        topic_paths(island.topics)
        if island.topics is not None
        else sorted(_grown_paths(s.topic for s in island.sources))
    )
    header = IslandHeader(
        code=island.code,
        title=island.title,
        question=island.question,
        kind=island.kind,
        status=island.status,
        created=island.created,
        review_every=island.review_every,
        last_reviewed=island.last_reviewed,
        conclusion=f"{island.folder}/{island.conclusion}"
        if island.conclusion is not None
        else None,
    )
    return IslandView(header, rows, queue, citations, progress, tree)


def _card_row(
    source: IslandSource,
    card: SourceCard | None,
    citations: Sequence[IslandCitation],
    stores: Sequence[ContentStore] | None,
) -> IslandCard:
    cited_by = sorted(
        {c.note for c in citations if cited_work(c.id) == source.id}
    )
    if card is None:
        return IslandCard(source.id, source.topic, True, cited_by=cited_by)
    digests = [f.sha256 for v in card.versions for f in v.files]
    row = IslandCard(
        id=card.id,
        topic=source.topic,
        title=card.title,
        status=card.status,
        classification=card.classification,
        files=len(digests),
        cited_by=cited_by,
    )
    if stores is not None:
        row.stored = sum(any(s.has(d) for s in stores) for d in digests)
        row.extracted = any(
            s.get_derived(d, "text") is not None
            for d in digests
            for s in stores
        )
    return row


def _queue(cards: Iterable[SourceCard | None]) -> list[QueueEntry]:
    entries = []
    for card in cards:
        if card is None:
            continue
        if card.status == "manual-download":
            reason = card.manual_reason or UNSPECIFIED
            entries.append(QueueEntry(card.id, reason, card.title))
        entries += [
            QueueEntry(v.id, f"blocked-version: {v.fetch_status}", card.title)
            for v in blocked_versions(card)
        ]
    return entries


def _grown_paths(topics: Iterable[str | None]) -> set[str]:
    """Return every path and parent path of the topics given on cards."""
    paths: set[str] = set()
    for topic in topics:
        if topic is None:
            continue
        parts = topic.split("/")
        paths |= {"/".join(parts[: n + 1]) for n in range(len(parts))}
    return paths


# Filters for other commands.


def visible_cards(
    cards: Sequence[SourceCard],
    islands: Sequence[Island],
    *,
    include_archived: bool = False,
) -> list[SourceCard]:
    """Return the cards that are not only on archived islands.

    A card on no island, or on at least one island that is not archived,
    stays. With ``include_archived``, every card stays.
    """
    if include_archived:
        return list(cards)
    archived = {
        s.id for i in islands if i.status == "archived" for s in i.sources
    }
    open_ids = {
        s.id for i in islands if i.status != "archived" for s in i.sources
    }
    hidden = archived - open_ids
    return [c for c in cards if c.id not in hidden]


def island_cards(
    cards: Sequence[SourceCard], island: Island
) -> list[SourceCard]:
    """Return the cards of ``cards`` that are on ``island``."""
    wanted = {s.id for s in island.sources}
    return [c for c in cards if c.id in wanted]
