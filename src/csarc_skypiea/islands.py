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
from collections.abc import Container, Iterable, Mapping, Sequence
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
from csarc_skypiea.content_read import read_content
from csarc_skypiea.notes import NOTE_SUFFIX, Note
from csarc_skypiea.store import ContentStore

ISLANDS_DIR = "islands"
ISLAND_FILE = "island.yaml"
SCHEMA_FILE = "island.schema.json"
KINDS = ("once", "long")
ISLAND_STATUSES = ("active", "concluded", "archived")
CLAIM_STATUSES = ("supported", "contested", "open")
STANCES = ("for", "against")
CLAIM_CHANGES = ("added", "changed", "withdrawn")
DEFAULT_REVIEW_DAYS = 30
# Patterns shared with the JSON Schema; tests compare both.
CARD_ID = re.compile(r"w:[a-z0-9][a-z0-9._-]{0,119}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TOPIC_NAME = re.compile(r"[^/\s](?:[^/]*[^/\s])?")
TOPIC_PATH = re.compile(r"[^/\s](?:[^/]*[^/\s])?(?:/[^/\s](?:[^/]*[^/\s])?)*")
CLAIM_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
VERSION_ID = re.compile(
    r"v:[a-z0-9][a-z0-9._-]{0,119}@[a-z0-9][a-z0-9._-]{0,39}"
)
NOTE_PATH = re.compile(r"[^./][^/]*(?:/[^./][^/]*)*\.md")
CITED_NOTE_PREFIXES = ("notes/", "projects/")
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
class Evidence:
    """One cited card version, with an optional PDF page and a stance."""

    id: str
    page: int | None = None
    stance: str | None = None


@dataclass
class Claim:
    """One claim of an island report; the report text stays the position."""

    id: str
    text: str
    status: str
    evidence: list[Evidence] = field(default_factory=list)


@dataclass
class Revision:
    """One update of an island: evidence and claim changes on a date."""

    date: str
    added: list[Evidence] = field(default_factory=list)
    removed: list[Evidence] = field(default_factory=list)
    claims: dict[str, list[str]] = field(default_factory=dict)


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
    as_of: str | None = None
    builds_on: list[str] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    revisions: list[Revision] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # The owner's declaration that the island may go to the public tier; an
    # island without it is not public (default deny).
    public: bool = False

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
    if island.as_of is not None:
        data["as_of"] = island.as_of
    if island.notes:
        data["notes"] = list(island.notes)
    if island.public:
        data["public"] = True
    if island.builds_on:
        data["builds-on"] = list(island.builds_on)
    if island.claims:
        data["claims"] = [_claim_to_dict(c) for c in island.claims]
    if island.revisions:
        data["revisions"] = [_revision_to_dict(r) for r in island.revisions]
    return data


def _evidence_to_dict(item: Evidence) -> dict[str, Any]:
    data: dict[str, Any] = {"id": item.id}
    if item.page is not None:
        data["page"] = item.page
    if item.stance is not None:
        data["stance"] = item.stance
    return data


def _claim_to_dict(claim: Claim) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": claim.id,
        "text": claim.text,
        "status": claim.status,
    }
    if claim.evidence:
        data["evidence"] = [_evidence_to_dict(e) for e in claim.evidence]
    return data


def _revision_to_dict(revision: Revision) -> dict[str, Any]:
    data: dict[str, Any] = {"date": revision.date}
    if revision.added:
        data["added"] = [_evidence_to_dict(e) for e in revision.added]
    if revision.removed:
        data["removed"] = [_evidence_to_dict(e) for e in revision.removed]
    changes = {k: list(v) for k, v in revision.claims.items() if v}
    if changes:
        data["claims"] = changes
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
    except (yaml.YAMLError, ValueError, RecursionError) as error:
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

    def text(
        self, data: Mapping[str, Any], key: str, at: str | None = None
    ) -> str:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value
        self.add(at or key, "must be a non-empty string")
        return ""

    def choice(
        self,
        data: Mapping[str, Any],
        key: str,
        allowed: Sequence[str],
        at: str | None = None,
    ) -> str:
        value = self.text(data, key, at)
        if value and value not in allowed:
            self.add(at or key, f"'{value}' is not one of {', '.join(allowed)}")
        return value

    def day(
        self, data: Mapping[str, Any], key: str, at: str | None = None
    ) -> str | None:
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
        self.add(at or key, "must be a date 'YYYY-MM-DD'")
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
            "as_of",
            "builds-on",
            "claims",
            "revisions",
            "notes",
            "public",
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
            as_of=self.day(data, "as_of"),
            builds_on=self.builds_on(data.get("builds-on"), code),
            claims=self.claims(data.get("claims")),
            revisions=self.revisions(data.get("revisions")),
            notes=self.notes(data.get("notes")),
            public=self.flag(data, "public"),
        )
        if island.kind == "long" and island.review_every is None:
            self.add("review_every", "is required when kind is 'long'")
        if island.status == "concluded" and island.conclusion is None:
            self.add("conclusion", "is required when status is 'concluded'")
        return island

    def flag(self, data: Mapping[str, Any], key: str) -> bool:
        value = data.get(key, False)
        if isinstance(value, bool):
            return value
        self.add(key, "must be true or false")
        return False

    def notes(self, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.add("notes", "must be a list of note paths")
            return []
        found: list[str] = []
        for index, item in enumerate(value):
            at = f"notes[{index}]"
            if not (
                isinstance(item, str)
                and NOTE_PATH.fullmatch(item)
                and item.startswith(CITED_NOTE_PREFIXES)
            ):
                self.add(
                    at,
                    "must be the path of a '.md' note under 'notes/' or "
                    "'projects/', relative to the notes repository",
                )
            elif item in found:
                self.add(at, f"'{item}' is listed twice")
            else:
                found.append(item)
        return found

    def builds_on(self, value: object, code: str) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.add("builds-on", "must be a list of island codes")
            return []
        result: list[str] = []
        for index, item in enumerate(value):
            at = f"builds-on[{index}]"
            if not (isinstance(item, str) and is_island_code(item)):
                self.add(at, "must be a short code of an island")
            elif item == code:
                self.add(at, "an island cannot build on itself")
            elif item in result:
                self.add(at, f"'{item}' is listed more than once")
            else:
                result.append(item)
        return result

    def evidence(
        self, item: object, at: str, *, stance_required: bool
    ) -> Evidence | None:
        if not isinstance(item, dict):
            self.add(at, "must be a mapping with 'id'")
            return None
        extra = set(item) - {"id", "page", "stance"}
        if extra:
            self.add(at, f"unknown fields {', '.join(sorted(extra))}")
        cited = item.get("id")
        if not (isinstance(cited, str) and VERSION_ID.fullmatch(cited)):
            self.add(f"{at}.id", "must be a version ID such as 'v:code@label'")
            return None
        page = item.get("page")
        if page is not None and (
            isinstance(page, bool) or not isinstance(page, int) or page < 1
        ):
            self.add(f"{at}.page", "must be a page number from 1")
            page = None
        stance = item.get("stance")
        if stance is None and not stance_required:
            pass
        elif stance not in STANCES:
            shown = (
                "must be one of for, against"
                if stance is None
                else (f"'{stance}' is not one of {', '.join(STANCES)}")
            )
            self.add(f"{at}.stance", shown)
            stance = None
        return Evidence(cited, page, stance)

    def claim_id(self, value: object, at: str) -> str | None:
        if isinstance(value, str) and CLAIM_ID.fullmatch(value):
            return value
        self.add(at, "must be a lower-case claim ID such as 'c1'")
        return None

    def evidence_list(
        self, value: object, at: str, *, stance_required: bool
    ) -> list[Evidence]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.add(at, "must be a list")
            return []
        found = (
            self.evidence(
                item, f"{at}[{index}]", stance_required=stance_required
            )
            for index, item in enumerate(value)
        )
        return [e for e in found if e is not None]

    def claims(self, value: object) -> list[Claim]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.add("claims", "must be a list")
            return []
        result: list[Claim] = []
        seen: set[str] = set()
        for index, item in enumerate(value):
            at = f"claims[{index}]"
            if not isinstance(item, dict):
                self.add(at, "must be a mapping")
                continue
            extra = set(item) - {"id", "text", "status", "evidence"}
            if extra:
                self.add(at, f"unknown fields {', '.join(sorted(extra))}")
            claim_id = self.claim_id(item.get("id"), f"{at}.id")
            if claim_id is not None:
                if claim_id in seen:
                    self.add(f"{at}.id", f"'{claim_id}' is used more than once")
                seen.add(claim_id)
            status = self.choice(item, "status", CLAIM_STATUSES, f"{at}.status")
            text = self.text(item, "text", f"{at}.text")
            evidence = self.evidence_list(
                item.get("evidence"), f"{at}.evidence", stance_required=True
            )
            if claim_id is not None:
                result.append(Claim(claim_id, text, status, evidence))
        return result

    def revisions(self, value: object) -> list[Revision]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.add("revisions", "must be a list")
            return []
        result: list[Revision] = []
        for index, item in enumerate(value):
            at = f"revisions[{index}]"
            if not isinstance(item, dict):
                self.add(at, "must be a mapping")
                continue
            extra = set(item) - {"date", "added", "removed", "claims"}
            if extra:
                self.add(at, f"unknown fields {', '.join(sorted(extra))}")
            when = self.day(item, "date", f"{at}.date")
            if when is None and "date" not in item:
                self.add(f"{at}.date", "must be a date 'YYYY-MM-DD'")
            revision = Revision(
                date=when or "",
                added=self.evidence_list(
                    item.get("added"), f"{at}.added", stance_required=False
                ),
                removed=self.evidence_list(
                    item.get("removed"), f"{at}.removed", stance_required=False
                ),
                claims=self.claim_changes(item.get("claims"), f"{at}.claims"),
            )
            result.append(revision)
        return result

    def claim_changes(self, value: object, at: str) -> dict[str, list[str]]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.add(at, "must be a mapping of added, changed, withdrawn")
            return {}
        extra = set(value) - set(CLAIM_CHANGES)
        if extra:
            self.add(at, f"unknown fields {', '.join(sorted(extra))}")
        result: dict[str, list[str]] = {}
        for key in CLAIM_CHANGES:
            ids = value.get(key)
            if ids is None:
                continue
            if not isinstance(ids, list):
                self.add(f"{at}.{key}", "must be a list of claim IDs")
                continue
            checked = (
                self.claim_id(i, f"{at}.{key}[{n}]") for n, i in enumerate(ids)
            )
            result[key] = [i for i in checked if i is not None]
        return result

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
            "must be the path of a '.md' note, relative to the notes "
            "repository",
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
        try:
            text = read_content(path)
        except ValueError as error:
            problem = f"{ISLANDS_DIR}/{code}/{ISLAND_FILE}: {error}"
            raise IslandError(_invalid(code), [problem]) from None
        return parse_island(text, code)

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
                islands.append(parse_island(read_content(path), child.name))
            except IslandError as error:
                problems.extend(error.problems)
            except ValueError as error:
                problems.append(f"{where}/{ISLAND_FILE}: {error}")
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
    builds_on: Sequence[str] = (),
) -> Island:
    """Create island ``code`` with ``status: active`` and save it.

    Raises:
        IslandError: The code is not valid, the island already exists, or
            ``builds_on`` is not valid.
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
    for older in builds_on:
        _require_code(older)
        if older not in island.builds_on:
            island.builds_on.append(older)
    save_valid(repository, island, ())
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

    ``note`` is relative to the notes repository. A path relative to the
    island folder is still accepted and stored in the repository-relative form.

    Raises:
        IslandError: The island is not active, or the note path is not
            valid or does not exist.
    """
    _require_status(island, ("active",), "concluded")
    if not NOTE_PATH.fullmatch(note):
        raise IslandError(
            f"Conclusion '{note}' is not valid: it must be the path of a "
            f"'{NOTE_SUFFIX}' note, relative to the notes repository."
        )
    if (root / note).is_file():
        path = note
    elif (root / island.folder / note).is_file():
        path = f"{island.folder}/{note}"
    else:
        raise IslandError(
            f"Island '{island.code}' was not concluded: note '{note}' does "
            "not exist. Write the note first."
        )
    island.status = "concluded"
    island.conclusion = path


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


# Report commands: revisions, claims, builds-on, and cited notes. Each one
# changes an island in memory; ``save_valid`` checks it before it writes.


@dataclass
class IslandUpdate:
    """What one report command did; the ``--json`` result of the command."""

    code: str
    action: str
    changed: bool
    subject: str | None
    as_of: str | None
    revisions: int


def parse_evidence(text: str, stance: str | None = None) -> Evidence:
    """Return the evidence of ``text``: ``v:<code>@<label>[#<page>]``.

    Raises:
        IslandError: The text is not a version ID with an optional page.
    """
    version, _, page_text = text.partition("#")
    page: int | None = None
    if page_text:
        page = int(page_text) if page_text.isdigit() else 0
    if not VERSION_ID.fullmatch(version) or (page is not None and page < 1):
        raise IslandError(
            f"Evidence '{text}' is not valid: write a version ID such as "
            "'v:alpha-2024@published', and '#2' after it for page 2."
        )
    return Evidence(version, page, stance)


def _require_open(island: Island, action: str) -> None:
    if island.status == "archived":
        raise IslandError(
            f"Island '{island.code}' was not {action}: it is archived. Run "
            f"'csarc-skypiea island reopen {island.code}' first."
        )


def _log(island: Island, today: date) -> Revision:
    """Return today's revision of ``island``, new if there is none."""
    stamp = today.isoformat()
    if island.revisions and island.revisions[-1].date == stamp:
        revision = island.revisions[-1]
    else:
        revision = Revision(stamp)
        island.revisions.append(revision)
    if island.as_of is None or island.as_of < stamp:
        island.as_of = stamp
    return revision


def _log_claim(island: Island, today: date, change: str, claim_id: str) -> None:
    ids = _log(island, today).claims.setdefault(change, [])
    if claim_id not in ids:
        ids.append(claim_id)


def _update(
    island: Island, action: str, subject: str | None, changed: bool = True
) -> IslandUpdate:
    return IslandUpdate(
        island.code,
        action,
        changed,
        subject,
        island.as_of,
        len(island.revisions),
    )


def revise(
    island: Island,
    today: date,
    added: Sequence[Evidence],
    removed: Sequence[Evidence],
) -> IslandUpdate:
    """Record evidence added and removed in today's revision.

    Raises:
        IslandError: The island is archived or no evidence is given.
    """
    _require_open(island, "revised")
    if not added and not removed:
        raise IslandError(
            f"Island '{island.code}' was not revised: no evidence was "
            "given. Give '--add' or '--remove' with a version ID."
        )
    revision = _log(island, today)
    revision.added.extend(added)
    revision.removed.extend(removed)
    return _update(island, "revise", revision.date)


def add_claim(
    island: Island,
    today: date,
    claim_id: str,
    text: str,
    status: str,
    evidence: Sequence[Evidence],
) -> IslandUpdate:
    """Add claim ``claim_id`` and log it as ``added``.

    Raises:
        IslandError: The island is archived, or the ID is in use or was
            withdrawn.
    """
    _require_open(island, "changed")
    if any(c.id == claim_id for c in island.claims):
        raise IslandError(
            f"Claim '{claim_id}' was not added: island '{island.code}' "
            "already has it. Use 'island claim set' or choose another ID."
        )
    if any(claim_id in r.claims.get("withdrawn", []) for r in island.revisions):
        raise IslandError(
            f"Claim '{claim_id}' was not added: island '{island.code}' "
            "withdrew it earlier, and its revision log keeps that ID. "
            "Choose another ID."
        )
    island.claims.append(Claim(claim_id, text, status, list(evidence)))
    _log_claim(island, today, "added", claim_id)
    return _update(island, "claim-add", claim_id)


def set_claim(
    island: Island,
    today: date,
    claim_id: str,
    *,
    text: str | None,
    status: str | None,
    evidence: Sequence[Evidence],
) -> IslandUpdate:
    """Change a claim and log it as ``changed``.

    ``evidence`` is added to the claim; a version already on the claim gets
    the new page and stance.

    Raises:
        IslandError: The island is archived, the claim does not exist, or
            nothing changes.
    """
    _require_open(island, "changed")
    claim = _find_claim(island, claim_id)
    if text is None and status is None and not evidence:
        raise IslandError(
            f"Claim '{claim_id}' was not changed: nothing to set. Give "
            "'--text', '--status', '--for' or '--against'."
        )
    if text is not None:
        claim.text = text
    if status is not None:
        claim.status = status
    for item in evidence:
        claim.evidence = [e for e in claim.evidence if e.id != item.id]
        claim.evidence.append(item)
    _log_claim(island, today, "changed", claim_id)
    return _update(island, "claim-set", claim_id)


def retract_claim(island: Island, today: date, claim_id: str) -> IslandUpdate:
    """Remove a claim from ``claims`` and log it as ``withdrawn``.

    Raises:
        IslandError: The island is archived or the claim does not exist.
    """
    _require_open(island, "changed")
    claim = _find_claim(island, claim_id)
    island.claims.remove(claim)
    _log_claim(island, today, "withdrawn", claim_id)
    return _update(island, "claim-retract", claim_id)


def _find_claim(island: Island, claim_id: str) -> Claim:
    for claim in island.claims:
        if claim.id == claim_id:
            return claim
    raise IslandError(
        f"Claim '{claim_id}' was not found on island '{island.code}'. Run "
        f"'csarc-skypiea island show {island.code}' to see its claims."
    )


def build_on(island: Island, older: str) -> IslandUpdate:
    """Make ``island`` build on island ``older``.

    Raises:
        IslandError: The island is archived or ``older`` is not a code.
    """
    _require_open(island, "changed")
    _require_code(older)
    if older in island.builds_on:
        return _update(island, "build-on", older, changed=False)
    island.builds_on.append(older)
    return _update(island, "build-on", older)


def cite_note(island: Island, note: str) -> IslandUpdate:
    """List note ``note`` in the ``notes:`` of ``island``.

    Raises:
        IslandError: The island is archived.
    """
    _require_open(island, "changed")
    if note in island.notes:
        return _update(island, "cite", note, changed=False)
    island.notes.append(note)
    return _update(island, "cite", note)


def validate_island(
    island: Island,
    others: Sequence[Island],
    cards: Sequence[SourceCard],
    root: Path,
) -> None:
    """Check one island and its own rules, in memory.

    This is the island file and the rules of this island only, not the
    whole-repository ``check``: the file parses, its evidence names card
    versions, its listed notes exist, and ``builds-on`` names islands that
    exist and does not come back to this island.

    Raises:
        IslandError: The island would not pass; ``problems`` lists each.
    """
    # Parse the text the file would hold: the file format rules.
    parse_island(dump_island(island), island.code)
    where = f"{island.folder}/{ISLAND_FILE}"
    problems: list[str] = []
    versions = {v.id for c in cards for v in c.versions}
    cited = [
        (f"claims[{i}].evidence[{n}]", e)
        for i, claim in enumerate(island.claims)
        for n, e in enumerate(claim.evidence)
    ] + [
        (f"revisions[{i}].added[{n}]", e)
        for i, revision in enumerate(island.revisions)
        for n, e in enumerate(revision.added)
    ]
    problems += [
        f"{where}: {at}: '{e.id}' has no source card version; add the "
        "version or remove the evidence."
        for at, e in cited
        if e.id not in versions
    ]
    problems += [
        f"{where}: notes[{i}]: note '{note}' does not exist"
        for i, note in enumerate(island.notes)
        if not (root / note).is_file()
    ]
    by_code = {o.code: o for o in others if o.code != island.code}
    by_code[island.code] = island
    problems += [
        f"{where}: builds-on[{i}]: island '{target}' does not exist; build "
        "on an existing island or remove it."
        for i, target in enumerate(island.builds_on)
        if target not in by_code
    ]
    loop = _builds_on_cycle(island.code, by_code)
    if loop:
        problems.append(
            f"{where}: builds-on: islands build on each other in a cycle: "
            f"{' -> '.join(loop)}; remove one builds-on entry."
        )
    if problems:
        raise IslandError(
            f"Island '{island.code}' was not written: the change would make "
            f"its '{ISLAND_FILE}' not valid. Fix each listed problem.",
            problems,
        )


def _builds_on_cycle(code: str, by_code: Mapping[str, Island]) -> list[str]:
    """Return a ``builds-on`` path from ``code`` back to itself, or []."""
    seen: set[str] = set()

    def walk(current: str, path: list[str]) -> list[str]:
        for target in by_code[current].builds_on if current in by_code else []:
            if target == code:
                return [*path, target]
            if target not in seen:
                seen.add(target)
                found = walk(target, [*path, target])
                if found:
                    return found
        return []

    return walk(code, [code])


def save_valid(
    repository: IslandRepository,
    island: Island,
    cards: Sequence[SourceCard],
) -> None:
    """Validate ``island`` in memory, then write it; write nothing on error.

    Raises:
        IslandError: The island would not be valid.
    """
    others, _ = repository.load_valid()
    validate_island(island, others, cards, repository.root)
    repository.save(island)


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
    as_of: str | None = None
    builds_on: list[str] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    revisions: list[Revision] = field(default_factory=list)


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
    """Return the notes the island lists in ``notes:``.

    For one more version, notes inside the island folder still count; ``check``
    warns about them.
    """
    prefix = island.folder + "/"
    listed = set(island.notes)
    return [n for n in notes if n.path in listed or n.path.startswith(prefix)]


def resolve_conclusion(
    island: Island, note_paths: Container[str]
) -> tuple[str, bool] | None:
    """Return the repository-relative conclusion path and a legacy flag.

    The new form is relative to the notes repository. The old form, relative
    to the island folder, is still read during the transition and the flag is
    True. Return None when no note matches or the island has no conclusion.
    """
    if island.conclusion is None:
        return None
    if island.conclusion in note_paths:
        return island.conclusion, False
    old = f"{island.folder}/{island.conclusion}"
    if old in note_paths:
        return old, True
    return None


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
        conclusion=_conclusion_path(island, notes),
        as_of=island.as_of,
        builds_on=list(island.builds_on),
        claims=list(island.claims),
        revisions=list(island.revisions),
    )
    return IslandView(header, rows, queue, citations, progress, tree)


def _conclusion_path(island: Island, notes: Iterable[Note]) -> str | None:
    if island.conclusion is None:
        return None
    found = resolve_conclusion(island, {n.path for n in notes})
    if found is not None:
        return found[0]
    return f"{island.folder}/{island.conclusion}"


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
