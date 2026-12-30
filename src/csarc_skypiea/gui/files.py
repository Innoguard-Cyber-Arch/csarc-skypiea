"""New files in the local store folder, and versions that wait for a sync.

A file dropped anywhere in the local store folder, outside ``blobs/`` and
``derived/``, is a new file. A blob in ``blobs/`` that no card lists is an
orphan. Both are shown with their name, size and hash, and the user takes
one in with a title, the authors and a year: the file goes into every
primary store (each write is checked by hash), and only then the card is
written. A failed write leaves no card.

A version whose file is in some primary stores and not in others is shown
as waiting for a sync; one click copies it to the stores that miss it.

Every take-in and sync is appended to ``audit/intake.jsonl``. The scan
never follows a symbolic link, never reads a hidden file, and names files
only relative to the store folder: the answer holds no absolute path. This
module never runs git and starts no other program.
"""

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import (
    CardRepository,
    FileRecord,
    SourceCard,
    Version,
    dump_card,
    make_short,
    parse_card,
    unique_short,
)
from csarc_skypiea.collect import put_everywhere, timestamp, utc_now
from csarc_skypiea.commands.base import JSON_SCHEMA, json_document
from csarc_skypiea.config import TLP_LABELS, LocalStoreConfig
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.locations import LevelLimit, level_limits
from csarc_skypiea.gui.write import WriteError, confined
from csarc_skypiea.pdf import MEDIA_TYPE
from csarc_skypiea.store import (
    ClassificationError,
    ContentStore,
    StoreError,
)
from csarc_skypiea.store.addressing import parse_digest
from csarc_skypiea.store.cache import local_copy

AUDIT_FILE = "audit/intake.jsonl"
SOURCES_DIR = "sources"
BLOBS_DIR = "blobs"
DERIVED_DIR = "derived"
# The most files one scan reads, so a huge folder cannot stall the page.
MAX_FILES = 5000
DEFAULT_TLP = "TLP:RED"
MIN_YEAR, MAX_YEAR = 1000, 2200

Body = Mapping[str, Any]


@dataclass(frozen=True)
class NewFile:
    """A file that has no card yet.

    Attributes:
        kind: ``new`` for a file dropped in the store folder, ``orphan`` for
            a blob that no card lists.
        sha256: The bare hash of the file.
        size: The size in bytes.
        names: The names below the store folder; several when the same
            content sits in more than one place. Empty for an orphan.
        pdf: Whether the file is a PDF. Only a PDF can be taken in.
        title: A title read from the PDF, or ``None``.
    """

    kind: str
    sha256: str
    size: int
    names: list[str]
    pdf: bool
    title: str | None


@dataclass(frozen=True)
class PendingSync:
    """A card file that is in some primary stores and not in others."""

    card: str
    version: str
    sha256: str
    size: int
    present: list[str]
    missing: list[str]


@dataclass(frozen=True)
class FilesView:
    """What the page shows: new files and files that wait for a sync.

    Attributes:
        has_local_store: Whether the workspace has a local store folder.
        levels: The classification levels of the workspace, lowest first.
        writable_levels: The levels that some primary store accepts; a
            file can be taken in only at one of these.
        level_limits: Each level that some primary store refuses, with the
            stores that refuse it, so the page can say why it is not
            offered. It is the same data as the locations panel.
        new_files: Files and orphan blobs without a card.
        pending_sync: Card files that miss some primary store.
        unreachable: Primary stores that could not be asked.
        skipped: Files the scan did not read, each with its reason.
    """

    has_local_store: bool
    levels: list[str]
    writable_levels: list[str]
    level_limits: list[LevelLimit]
    new_files: list[NewFile]
    pending_sync: list[PendingSync]
    unreachable: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _local_folder(target: GuiData) -> Path | None:
    for config in target.config.stores_for(target.workspace):
        if isinstance(config, LocalStoreConfig):
            return config.path.expanduser()
    return None


def _listed(cards: Sequence[SourceCard]) -> dict[str, SourceCard]:
    """Map each bare hash that a card lists to its card."""
    return {
        parse_digest(record.sha256): card
        for card in cards
        for version in card.versions
        for record in version.files
    }


def _hidden(name: str) -> bool:
    return name.startswith(".")


def _unreadable(full: Path) -> str | None:
    """Return why ``full`` is not read, or ``None`` if it can be."""
    if full.is_symlink():
        return "symbolic link"
    if not full.is_file():
        return "not a regular file"
    return None


def _walk(root: Path) -> tuple[list[tuple[Path, str]], list[str]]:
    """Return the files below ``root`` outside blobs and derived."""
    found: list[tuple[Path, str]] = []
    skipped: list[str] = []
    for folder, dirs, names in os.walk(root, followlinks=False):
        here = Path(folder)
        dirs[:] = [
            d
            for d in sorted(dirs)
            if not _hidden(d)
            and not (here == root and d in (BLOBS_DIR, DERIVED_DIR))
            and not (here / d).is_symlink()
        ]
        skipped += [
            f"{(here / d).relative_to(root).as_posix()}: symbolic link"
            for d in sorted(os.listdir(here))
            if (here / d).is_symlink() and (here / d).is_dir()
        ]
        for name in sorted(n for n in names if not _hidden(n)):
            full = here / name
            relative = full.relative_to(root).as_posix()
            reason = _unreadable(full)
            if reason is None and len(found) >= MAX_FILES:
                reason = f"more than {MAX_FILES} files"
            if reason is not None:
                skipped.append(f"{relative}: {reason}")
            else:
                found.append((full, relative))
    return found, skipped


def _orphans(
    root: Path, listed: Mapping[str, SourceCard]
) -> list[tuple[str, Path]]:
    blobs = root / BLOBS_DIR / "sha256"
    if not blobs.is_dir():
        return []
    result = []
    for path in sorted(blobs.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            digest = parse_digest(path.name)
        except ValueError:
            continue
        if digest not in listed:
            result.append((digest, path))
    return result


def new_files(
    target: GuiData, cards: Sequence[SourceCard]
) -> tuple[list[NewFile], list[str]]:
    """Return the files without a card, and the files that were skipped."""
    root = _local_folder(target)
    if root is None or not root.is_dir():
        return [], []
    listed = _listed(cards)
    cache = target.hashes
    grouped: dict[str, NewFile] = {}
    found, skipped = _walk(root)
    for path, relative in found:
        seen = cache.read(path, relative)
        if seen.sha256 in listed:
            continue
        old = grouped.get(seen.sha256)
        names = sorted([*(old.names if old else []), relative])
        grouped[seen.sha256] = NewFile(
            "new", seen.sha256, seen.size, names, seen.pdf, seen.title
        )
    for digest, path in _orphans(root, listed):
        if digest in grouped:
            continue
        seen = cache.read(path, f"{BLOBS_DIR}/{digest}")
        grouped[digest] = NewFile(
            "orphan", digest, seen.size, [], seen.pdf, seen.title
        )
    return list(grouped.values()), skipped


def primary_stores(target: GuiData) -> list[ContentStore]:
    names = {
        c.name for c in target.config.stores_for(target.workspace) if c.primary
    }
    return [s for s in target.stores if s.name in names]


def accepts(store: ContentStore, level: str) -> bool:
    try:
        store.check_level(level)
    except ClassificationError:
        return False
    return True


def pending_sync(
    target: GuiData, cards: Sequence[SourceCard]
) -> tuple[list[PendingSync], list[str]]:
    """Return the card files that miss a primary store, and stores not asked."""
    primary = primary_stores(target)
    unreachable: set[str] = set()
    result = []
    for card in cards:
        stores = [s for s in primary if accepts(s, card.classification)]
        for version in card.versions:
            for record in version.files:
                present, missing = [], []
                for store in stores:
                    try:
                        has = store.has(record.sha256)
                    except StoreError, OSError:
                        unreachable.add(store.name)
                        continue
                    (present if has else missing).append(store.name)
                if present and missing:
                    result.append(
                        PendingSync(
                            card.id,
                            version.id,
                            parse_digest(record.sha256),
                            record.size,
                            present,
                            missing,
                        )
                    )
    return result, sorted(unreachable)


def files_document(target: GuiData) -> dict[str, Any]:
    """Return the document that the files panel shows."""
    cards, _ = CardRepository(target.notes).load_valid()
    root = _local_folder(target)
    found, skipped = new_files(target, cards)
    pending, unreachable = pending_sync(target, cards)
    writable, limits = level_limits(target)
    view = FilesView(
        has_local_store=root is not None and root.is_dir(),
        levels=list(target.workspace.classification),
        writable_levels=writable,
        level_limits=limits,
        new_files=found,
        pending_sync=pending,
        unreachable=unreachable,
        skipped=skipped,
    )
    return json_document(target.workspace.name, view)


# Writes.


def _audit(target: GuiData, entry: Mapping[str, object]) -> str:
    path = confined(target.notes, *AUDIT_FILE.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(dict(entry), ensure_ascii=False, sort_keys=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(line + "\n")
    return AUDIT_FILE


def _check_keys(body: Body, allowed: Sequence[str]) -> None:
    extra = sorted(set(body) - {"workspace", *allowed})
    if extra:
        raise WriteError(f"Unknown field '{extra[0]}'.")


def _digest(body: Body) -> str:
    value = body.get("sha256")
    try:
        return parse_digest(value) if isinstance(value, str) else ""
    except ValueError:
        pass
    raise WriteError("Field 'sha256' must be the sha256 of a file.")


def _title(body: Body) -> str:
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise WriteError("Field 'title' is required: give the title.")
    return " ".join(title.split())


def _authors(body: Body) -> list[str]:
    authors = body.get("authors", [])
    if not isinstance(authors, list) or not all(
        isinstance(a, str) for a in authors
    ):
        raise WriteError("Field 'authors' must be a list of names.")
    return [" ".join(a.split()) for a in authors if a.strip()]


def _year(body: Body) -> int | None:
    year = body.get("year")
    if year is None:
        return None
    if (
        isinstance(year, bool)
        or not isinstance(year, int)
        or not MIN_YEAR <= year <= MAX_YEAR
    ):
        raise WriteError(f"Field 'year' must be a year from {MIN_YEAR}.")
    return year


def _level(target: GuiData, body: Body) -> str:
    levels = target.workspace.classification
    level = body.get("level")
    if level is None:
        raise WriteError(
            "Field 'level' is required: choose the classification of the "
            "file. None is guessed."
        )
    if level not in levels:
        known = ", ".join(f"'{lv}'" for lv in levels)
        raise WriteError(f"Level '{level}' is unknown: use one of {known}.")
    return str(level)


def _tlp(body: Body) -> str:
    tlp = body.get("tlp", DEFAULT_TLP)
    if tlp not in TLP_LABELS:
        known = ", ".join(f"'{label}'" for label in TLP_LABELS)
        raise WriteError(f"TLP label '{tlp}' is unknown: use one of {known}.")
    return str(tlp)


def _read(target: GuiData, entry: NewFile) -> bytes:
    """Return the bytes of ``entry``, read again and checked by hash."""
    root = _local_folder(target)
    if root is None:
        raise WriteError("The workspace has no local store folder.")
    if entry.kind == "new":
        path = confined(root, *entry.names[0].split("/"))
    else:
        digest = entry.sha256
        path = confined(root, BLOBS_DIR, "sha256", digest[:2], digest)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry.sha256:
        raise WriteError(
            "The file changed while it was read: scan again and retry.",
            HTTPStatus.CONFLICT,
        )
    return data


def take_in(target: GuiData, body: Body) -> dict[str, Any]:
    """Store a new file in every primary store, then write its card.

    The card is written only after every store holds the verified bytes, so
    a failure leaves at most a blob without a card, which the next scan
    lists as an orphan, and never a card without a file.

    Raises:
        WriteError: The request is refused; no card was written.
    """
    _check_keys(body, ("sha256", "title", "authors", "year", "level", "tlp"))
    digest = _digest(body)
    title, authors, year = _title(body), _authors(body), _year(body)
    level, tlp = _level(target, body), _tlp(body)
    repository = CardRepository(target.notes)
    cards, _ = repository.load_valid()
    owner = _listed(cards).get(digest)
    if owner is not None:
        raise WriteError(
            f"The file already has card '{owner.id}': it is not new.",
            HTTPStatus.CONFLICT,
        )
    found, _ = new_files(target, cards)
    entry = next((f for f in found if f.sha256 == digest), None)
    if entry is None:
        raise WriteError(
            "No new file has this hash: scan again.", HTTPStatus.NOT_FOUND
        )
    if not entry.pdf:
        raise WriteError("Only a PDF file can be taken in.")
    try:
        stores = target.router().for_level(level)
    except StoreError as error:
        raise WriteError(str(error)) from None
    data = _read(target, entry)
    results = put_everywhere(stores, data, level)
    now = utc_now()
    short = unique_short(
        make_short(title, authors, year), (c.short for c in cards)
    )
    version = Version(f"v:{short}@manual", "other", "manual")
    version.files.append(
        FileRecord(
            sha256=results[0].address,
            size=results[0].size,
            media_type=MEDIA_TYPE,
            source=f"gui:{entry.names[0] if entry.names else digest[:12]}",
            retrieved=timestamp(now),
        )
    )
    card = SourceCard(
        id=f"w:{short}",
        title=title,
        status="downloaded",
        classification=level,
        tlp=tlp,
        added=now.date().isoformat(),
        authors=authors,
        year=year,
        versions=[version],
    )
    parse_card(dump_card(card), f"{SOURCES_DIR}/{short}.yaml")
    path = repository.save(card)
    changed = [f"{SOURCES_DIR}/{path.name}"]
    changed.append(
        _audit(
            target,
            {
                "action": "take-in",
                "at": timestamp(now),
                "card": card.id,
                "from": entry.names[0] if entry.names else entry.kind,
                "level": level,
                "sha256": results[0].address,
                "size": results[0].size,
                "stores": [r.store for r in results],
            },
        )
    )
    return _answer(target, changed, {"card": card.id, "sha256": digest})


def sync(target: GuiData, body: Body) -> dict[str, Any]:
    """Copy a card file to the primary stores that miss it.

    Raises:
        WriteError: The request is refused, or no store has the file.
    """
    _check_keys(body, ("sha256",))
    digest = _digest(body)
    cards, _ = CardRepository(target.notes).load_valid()
    card = _listed(cards).get(digest)
    if card is None:
        raise WriteError("No card lists this file.", HTTPStatus.NOT_FOUND)
    try:
        stores = target.router().for_level(card.classification)
    except ClassificationError:
        stores = []
    except StoreError as error:
        raise WriteError(str(error)) from None
    missing = [s for s in stores if not s.has(digest)]
    if not missing:
        raise WriteError(
            "The file is already in every primary store.", HTTPStatus.CONFLICT
        )
    holders = [s for s in target.stores if s.has(digest)]
    if not holders:
        raise WriteError(
            "No store has the file, so there is nothing to copy.",
            HTTPStatus.NOT_FOUND,
        )
    path, _ = local_copy(holders, target.cache, digest)
    results = [
        store.put_file(path, level=card.classification, sha256=digest)
        for store in missing
    ]
    changed = [
        _audit(
            target,
            {
                "action": "sync",
                "at": timestamp(utc_now()),
                "card": card.id,
                "sha256": f"sha256:{digest}",
                "stores": [r.store for r in results],
            },
        )
    ]
    return _answer(
        target, changed, {"card": card.id, "stores": [r.store for r in results]}
    )


def _answer(
    target: GuiData, files: list[str], result: Mapping[str, object]
) -> dict[str, Any]:
    return {
        "schema": JSON_SCHEMA,
        "workspace": target.workspace.name,
        "files": files,
        "blocked": [],
        "result": dict(result),
    }


__all__ = [
    "AUDIT_FILE",
    "FilesView",
    "NewFile",
    "PendingSync",
    "files_document",
    "new_files",
    "pending_sync",
    "sync",
    "take_in",
]
