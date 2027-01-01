"""Source cards: YAML files in the ``sources/`` folder of a notes repository.

A card describes one work, its versions, and the files of each version
(see the document-identity-and-versions ADR). Cards are read with
``yaml.safe_load`` and written with PyYAML's ``SafeDumper``, with every
string quoted so that YAML never converts a value implicitly.
"""

import dataclasses
import os
import re
import tempfile
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from csarc_skypiea.config import TLP_LABELS
from csarc_skypiea.content_read import read_content

SCHEMA = 1
SOURCES_DIR = "sources"
CARD_SUFFIX = ".yaml"
STATUSES = ("candidate", "manual-download", "downloaded", "noted", "rejected")
VERSION_TYPES = (
    "preprint",
    "conference",
    "accepted",
    "published",
    "corrected",
    "web-capture",
    "other",
)
# fetch and scan prefer the first version type in this order.
VERSION_PRIORITY = (
    "published",
    "corrected",
    "accepted",
    "conference",
    "preprint",
    "web-capture",
    "other",
)
# Why a card waits for a manual download. A person keeps this list.
MANUAL_REASONS = {
    "paywall": "the publisher charges for access",
    "login-required": "the file needs a login or an institution account",
    "not-found": "no version of the file was found",
    "fetch-blocked": "the site blocks automatic downloads; a person can get it",
}
# Why fetch could not get the PDF of one version. fetch writes it.
FETCH_STATUSES = {
    "login-required": "the PDF link needs a login (HTTP 401)",
    "fetch-blocked": "the site blocked the download (HTTP 403, 429, or no PDF)",
    "not-found": "the PDF link returned another HTTP error",
}
# What the public layer may show of one version. A person declares it and the
# tool never checks it; a missing value means the first one (default deny).
DISTRIBUTIONS = ("note-only", "capture-public", "open-license", "none")
DEFAULT_DISTRIBUTION = DISTRIBUTIONS[0]
# These values need a basis: who decided, when, and on what ground.
NEEDS_BASIS = ("capture-public", "open-license")
BASIS_KEYS = ("license", "url", "date", "decided_by")
IDENTIFIER_KEYS = ("doi", "arxiv", "openalex", "isbn", "url")
# These keys identify a work: equal values mean the same work.
IDENTITY_KEYS = ("doi", "arxiv", "openalex", "url")
_SHORT = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_LABEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION_SUFFIX = re.compile(r"v\d+$")
# Short codes drop the ASCII and the typographic apostrophe.
_APOSTROPHES = str.maketrans("", "", "'\u2019")


class CardError(Exception):
    """One or more source cards are not valid."""

    def __init__(self, problems: Sequence[str]) -> None:
        """Store every problem as ``<file>: <location>: <message>``."""
        self.problems = tuple(problems)
        count = len(self.problems)
        noun = "problem" if count == 1 else "problems"
        super().__init__(
            f"Source cards are not valid: {count} {noun} found. "
            "Fix each listed problem."
        )


@dataclass
class FileRecord:
    """One stored file of a version."""

    sha256: str
    size: int
    media_type: str
    source: str
    retrieved: str
    # One line that explains a change, for example an accepted new hash.
    note: str | None = None


@dataclass
class DistributionBasis:
    """The ground for a ``distribution`` value, as its owner declares it."""

    license: str | None = None
    url: str | None = None
    date: str | None = None
    decided_by: str | None = None

    def missing(self, distribution: str) -> list[str]:
        """Return the keys that ``distribution`` needs and this lacks."""
        needed = ["url", "date", "decided_by"]
        if distribution == "open-license":
            needed.insert(0, "license")
        return [key for key in needed if not getattr(self, key)]


@dataclass
class Version:
    """One version of a work."""

    id: str
    type: str
    label: str
    identifiers: dict[str, str] = field(default_factory=dict)
    pdf_url: str | None = None
    files: list[FileRecord] = field(default_factory=list)
    # Old cards have no fetch_status; None means fetch was not refused.
    fetch_status: str | None = None
    # Old cards have no distribution; None means ``note-only``.
    distribution: str | None = None
    distribution_basis: DistributionBasis | None = None

    @property
    def effective_distribution(self) -> str:
        """Return ``distribution``, or the default when the card has none."""
        return self.distribution or DEFAULT_DISTRIBUTION


@dataclass
class SourceCard:
    """One work and its versions."""

    id: str
    title: str
    status: str
    classification: str
    tlp: str
    added: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    identifiers: dict[str, str] = field(default_factory=dict)
    versions: list[Version] = field(default_factory=list)
    possible_duplicates: list[str] = field(default_factory=list)
    manual_reason: str | None = None
    manual_note: str | None = None

    @property
    def short(self) -> str:
        """Return the short code of the work ID, without ``w:``."""
        return self.id.removeprefix("w:")

    def version(self, label: str) -> Version | None:
        """Return the version with ``label``, or None."""
        return next((v for v in self.versions if v.label == label), None)

    def versions_by_priority(self) -> list[Version]:
        """Return the versions in the order that fetch tries them."""
        return sorted(
            self.versions, key=lambda v: VERSION_PRIORITY.index(v.type)
        )

    def identity(self) -> set[tuple[str, str]]:
        """Return the identifier pairs that identify this work."""
        pairs = identity_pairs(self.identifiers)
        for version in self.versions:
            pairs |= identity_pairs(version.identifiers)
        return pairs

    def landing_url(self) -> str | None:
        """Return a page where a person can find the work."""
        if doi := self.identifiers.get("doi"):
            return f"https://doi.org/{doi}"
        if arxiv := self.identifiers.get("arxiv"):
            return f"https://arxiv.org/abs/{arxiv}"
        return self.identifiers.get("url")


def identity_pairs(identifiers: Mapping[str, str]) -> set[tuple[str, str]]:
    """Return comparable identity pairs; arXiv IDs lose their version."""
    pairs = set()
    for key in IDENTITY_KEYS:
        if value := identifiers.get(key):
            if key == "arxiv":
                value = _VERSION_SUFFIX.sub("", value)
            pairs.add((key, value.lower() if key != "url" else value))
    return pairs


def normalize_title(title: str) -> str:
    """Return ``title`` as lower-case ASCII letters and digits only."""
    folded = unicodedata.normalize("NFKD", title)
    return re.sub(
        r"[^a-z0-9]", "", folded.encode("ascii", "ignore").decode().lower()
    )


def slug(text: str, words: int = 0) -> str:
    """Return ``text`` as a lower-case ASCII slug, optionally first words.

    Apostrophes are removed first, so ``you've`` becomes ``youve`` and not
    ``you-ve``.
    """
    text = text.translate(_APOSTROPHES)
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore")
    parts = re.findall(r"[a-z0-9]+", folded.decode().lower())
    return "-".join(parts[:words] if words else parts)


def make_short(title: str, authors: Sequence[str], year: int | None) -> str:
    """Return a readable short code from author, year, and title."""
    family = (
        slug(authors[0].split()[-1]) if authors and authors[0].split() else ""
    )
    stop = {"a", "an", "the", "of", "on", "for", "and", "in", "to", "with"}
    words = [w for w in slug(title).split("-") if w and w not in stop][:4]
    parts = [p for p in (family, str(year) if year else "", *words) if p]
    short = "-".join(parts)[:100].strip("-._") or "untitled"
    return short


# YAML.


class _QuotedDumper(yaml.SafeDumper):
    """A SafeDumper that quotes every string, so no value changes type."""


def _quoted(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style='"')


def _mapping(dumper: yaml.SafeDumper, data: dict[str, Any]) -> yaml.MappingNode:
    # Keys are fixed field names, so they stay plain; values are quoted.
    pairs = [
        (
            dumper.represent_scalar("tag:yaml.org,2002:str", key),
            dumper.represent_data(value),
        )
        for key, value in data.items()
    ]
    return yaml.MappingNode("tag:yaml.org,2002:map", pairs, flow_style=False)


_QuotedDumper.add_representer(str, _quoted)
_QuotedDumper.add_representer(dict, _mapping)


def dump_quoted(data: Mapping[str, Any]) -> str:
    """Return ``data`` as YAML text with every string value quoted."""
    return yaml.dump(
        dict(data),
        Dumper=_QuotedDumper,
        allow_unicode=True,
        width=1000,
    )


def dump_card(card: SourceCard) -> str:
    """Return the card as YAML text."""
    return dump_quoted(card_to_dict(card))


def card_to_dict(card: SourceCard) -> dict[str, Any]:
    """Return the card as plain data in file order."""
    data: dict[str, Any] = {
        "schema": SCHEMA,
        "id": card.id,
        "title": card.title,
        "authors": list(card.authors),
        "year": card.year,
        "status": card.status,
        "classification": card.classification,
        "tlp": card.tlp,
        "added": card.added,
        "identifiers": dict(card.identifiers),
        "versions": [
            {
                "id": v.id,
                "type": v.type,
                "label": v.label,
                "identifiers": dict(v.identifiers),
                "pdf_url": v.pdf_url,
                "files": [
                    {
                        "sha256": f.sha256,
                        "size": f.size,
                        "media_type": f.media_type,
                        "source": f.source,
                        "retrieved": f.retrieved,
                        **({"note": f.note} if f.note is not None else {}),
                    }
                    for f in v.files
                ],
                **(
                    {"fetch_status": v.fetch_status}
                    if v.fetch_status is not None
                    else {}
                ),
                **(
                    {"distribution": v.distribution}
                    if v.distribution is not None
                    else {}
                ),
                **(
                    {
                        "distribution_basis": {
                            key: getattr(v.distribution_basis, key)
                            for key in BASIS_KEYS
                            if getattr(v.distribution_basis, key) is not None
                        }
                    }
                    if v.distribution_basis is not None
                    else {}
                ),
            }
            for v in card.versions
        ],
    }
    if card.possible_duplicates:
        data["possible_duplicates"] = list(card.possible_duplicates)
    if card.manual_reason is not None:
        data["manual_reason"] = card.manual_reason
    if card.manual_note is not None:
        data["manual_note"] = card.manual_note
    return data


def parse_card(text: str, where: str = "card") -> SourceCard:
    """Parse and validate one card.

    Raises:
        CardError: The text is not YAML or not a valid card.
    """
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        raise CardError([f"{where}: not valid YAML: {error}"]) from None
    return _CardReader(where).read(data)


class _CardReader:
    """Validate card data and collect every problem."""

    def __init__(self, where: str) -> None:
        self.where = where
        self.problems: list[str] = []

    def add(self, at: str, message: str) -> None:
        self.problems.append(f"{self.where}: {at}: {message}")

    def text(self, data: Mapping[str, Any], key: str, at: str) -> str:
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
        self.add(f"{at}{key}", "must be a non-empty string")
        return ""

    def optional_text(
        self, data: Mapping[str, Any], key: str, at: str
    ) -> str | None:
        value = data.get(key)
        if value is None or (isinstance(value, str) and value):
            return value
        self.add(f"{at}{key}", "must be a non-empty string or null")
        return None

    def choice(
        self, data: Mapping[str, Any], key: str, at: str, allowed: Sequence[str]
    ) -> str:
        value = self.text(data, key, at)
        if value and value not in allowed:
            self.add(
                f"{at}{key}", f"'{value}' is not one of {', '.join(allowed)}"
            )
        return value

    def identifiers(self, data: Mapping[str, Any], at: str) -> dict[str, str]:
        value = data.get("identifiers", {})
        if not isinstance(value, dict):
            self.add(f"{at}identifiers", "must be a mapping")
            return {}
        result = {}
        for key, item in value.items():
            if key not in IDENTIFIER_KEYS:
                self.add(f"{at}identifiers.{key}", "unknown identifier kind")
            elif not isinstance(item, str) or not item:
                self.add(f"{at}identifiers.{key}", "must be a non-empty string")
            else:
                result[key] = item
        return result

    def mapping_list(
        self, data: Mapping[str, Any], key: str, at: str
    ) -> list[Any]:
        value = data.get(key, [])
        if isinstance(value, list) and all(isinstance(v, dict) for v in value):
            return value
        self.add(f"{at}{key}", "must be a list of mappings")
        return []

    def read(self, data: object) -> SourceCard:
        if not isinstance(data, dict):
            raise CardError([f"{self.where}: must be a mapping"])
        if data.get("schema") != SCHEMA:
            self.add("schema", f"must be {SCHEMA}")
        card_id = self.text(data, "id", "")
        if card_id and not (
            card_id.startswith("w:") and _SHORT.fullmatch(card_id[2:])
        ):
            self.add("id", "must be 'w:' and a lower-case short code")
        authors = data.get("authors", [])
        if not isinstance(authors, list) or not all(
            isinstance(a, str) for a in authors
        ):
            self.add("authors", "must be a list of strings")
            authors = []
        year = data.get("year")
        if year is not None and (
            isinstance(year, bool) or not isinstance(year, int)
        ):
            self.add("year", "must be an integer or null")
            year = None
        duplicates = data.get("possible_duplicates", [])
        if not isinstance(duplicates, list) or not all(
            isinstance(d, str) for d in duplicates
        ):
            self.add("possible_duplicates", "must be a list of work IDs")
            duplicates = []
        card = SourceCard(
            id=card_id,
            title=self.text(data, "title", ""),
            status=self.choice(data, "status", "", STATUSES),
            classification=self.text(data, "classification", ""),
            tlp=self.choice(data, "tlp", "", TLP_LABELS),
            added=self.text(data, "added", ""),
            authors=list(authors),
            year=year,
            identifiers=self.identifiers(data, ""),
            versions=[
                self.version(v, f"versions[{i}].", card_id)
                for i, v in enumerate(self.mapping_list(data, "versions", ""))
            ],
            possible_duplicates=list(duplicates),
            manual_reason=self.optional_text(data, "manual_reason", ""),
            manual_note=self.optional_text(data, "manual_note", ""),
        )
        if card.manual_reason and card.manual_reason not in MANUAL_REASONS:
            self.add(
                "manual_reason",
                f"'{card.manual_reason}' is not one of "
                f"{', '.join(MANUAL_REASONS)}",
            )
        if (card.manual_reason or card.manual_note) and (
            card.status != "manual-download"
        ):
            self.add(
                "manual_reason",
                "is allowed only when status is 'manual-download'",
            )
        if self.problems:
            raise CardError(self.problems)
        return card

    def version(
        self, data: Mapping[str, Any], at: str, card_id: str
    ) -> Version:
        label = self.text(data, "label", at)
        if label and not _LABEL.fullmatch(label):
            self.add(f"{at}label", "must be a lower-case label")
        version_id = self.text(data, "id", at)
        expected = f"v:{card_id.removeprefix('w:')}@{label}"
        if version_id and card_id and version_id != expected:
            self.add(f"{at}id", f"must be '{expected}'")
        files = []
        for i, item in enumerate(self.mapping_list(data, "files", at)):
            where = f"{at}files[{i}]."
            digest = self.text(item, "sha256", where)
            if digest and not _SHA256.fullmatch(digest):
                self.add(
                    f"{where}sha256", "must be 'sha256:' and 64 hex digits"
                )
            size = item.get("size")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                self.add(f"{where}size", "must be a non-negative integer")
                size = 0
            files.append(
                FileRecord(
                    digest,
                    size,
                    self.text(item, "media_type", where),
                    self.text(item, "source", where),
                    self.text(item, "retrieved", where),
                    self.optional_text(item, "note", where),
                )
            )
        fetch_status = self.optional_text(data, "fetch_status", at)
        if fetch_status and fetch_status not in FETCH_STATUSES:
            self.add(
                f"{at}fetch_status",
                f"'{fetch_status}' is not one of {', '.join(FETCH_STATUSES)}",
            )
        distribution = self.optional_text(data, "distribution", at)
        if distribution and distribution not in DISTRIBUTIONS:
            self.add(
                f"{at}distribution",
                f"'{distribution}' of version '{label}' is not one of "
                f"{', '.join(DISTRIBUTIONS)}",
            )
            distribution = None
        return Version(
            id=version_id,
            type=self.choice(data, "type", at, VERSION_TYPES),
            label=label,
            identifiers=self.identifiers(data, at),
            pdf_url=self.optional_text(data, "pdf_url", at),
            files=files,
            fetch_status=fetch_status,
            distribution=distribution,
            distribution_basis=self.basis(data, at),
        )

    def basis(
        self, data: Mapping[str, Any], at: str
    ) -> DistributionBasis | None:
        value = data.get("distribution_basis")
        if value is None:
            return None
        where = f"{at}distribution_basis"
        if not isinstance(value, dict):
            self.add(where, "must be a mapping")
            return None
        found: dict[str, str] = {}
        for key, item in value.items():
            if key not in BASIS_KEYS:
                self.add(f"{where}.{key}", "unknown key")
            elif not isinstance(item, str) or not item:
                self.add(f"{where}.{key}", "must be a non-empty string")
            elif key == "date" and not _DATE.fullmatch(item):
                self.add(f"{where}.date", "must be YYYY-MM-DD")
            else:
                found[key] = item
        return DistributionBasis(**found)


# The cards of one notes repository.


class CardRepository:
    """The cards in ``<notes>/sources/``, one file per work."""

    def __init__(self, notes: Path) -> None:
        """Use the notes repository checkout at ``notes``."""
        self.folder = notes / SOURCES_DIR
        # blocked imports this module, so import it only when it is used.
        from csarc_skypiea.blocked import BlockedState

        self.blocked = BlockedState.for_notes(notes)

    def path(self, card: SourceCard) -> Path:
        """Return the file path of ``card``."""
        return self.folder / f"{card.short}{CARD_SUFFIX}"

    def load_all(self) -> list[SourceCard]:
        """Return every card, sorted by ID.

        Raises:
            CardError: Any card is not valid. The error lists every problem.
        """
        cards, problems = self.load_valid()
        if problems:
            raise CardError(problems)
        return cards

    def load_valid(self) -> tuple[list[SourceCard], list[str]]:
        """Return the valid cards, sorted by ID, and every problem found."""
        cards: list[SourceCard] = []
        problems: list[str] = []
        for path in sorted(self.folder.glob(f"*{CARD_SUFFIX}")):
            where = f"{SOURCES_DIR}/{path.name}"
            try:
                card = parse_card(read_content(path), where)
            except CardError as error:
                problems.extend(error.problems)
                continue
            except ValueError as error:
                problems.append(f"{where}: cannot be read: {error}")
                continue
            if path.stem != card.short:
                problems.append(f"{where}: id: must match the file name")
                continue
            cards.append(card)
        self.blocked.apply(cards)
        return sorted(cards, key=lambda c: c.id), problems

    def save(self, card: SourceCard) -> Path:
        """Write ``card`` atomically and return its path.

        The ``fetch_status`` of each version goes to the local state file
        and not to the card, so a refused download never changes the card.
        """
        self.blocked.record(card)
        plain = dataclasses.replace(
            card,
            versions=[
                dataclasses.replace(v, fetch_status=None) for v in card.versions
            ],
        )
        return write_atomic(self.path(card), dump_card(plain))


def write_atomic(target: Path, text: str) -> Path:
    """Write ``text`` to ``target`` through a temporary file; return it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def is_short_code(text: str) -> bool:
    """Return whether ``text`` is a short code, as in ``w:<short code>``."""
    return bool(_SHORT.fullmatch(text))


def find_by_identity(
    cards: Iterable[SourceCard], pairs: set[tuple[str, str]]
) -> SourceCard | None:
    """Return the first card that shares an identity pair."""
    return next((c for c in cards if c.identity() & pairs), None)


def unique_short(base: str, taken: Iterable[str]) -> str:
    """Return ``base``, or ``base-2``, ``base-3``, and so on if taken."""
    used = set(taken)
    if base not in used:
        return base
    return next(f"{base}-{n}" for n in _count(2) if f"{base}-{n}" not in used)


def _count(start: int) -> Iterator[int]:
    n = start
    while True:
        yield n
        n += 1
