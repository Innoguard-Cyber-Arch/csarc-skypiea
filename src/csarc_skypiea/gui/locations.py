"""Where the data of a workspace lives: the "位置" panel.

The panel answers where the notes repository, each store and the cache
are, and which stores hold the file of each card version. It reads the
configuration and the stores; it never runs git (the remote URL is read
from ``.git/config``) and never changes a file.

Only whitelisted fields leave this module. A credential reference is
reduced to its kind, ``keychain`` or ``env``, and never its item or
variable name; the user name and password of a remote URL are removed.
Paths and URLs are shown only in the local GUI: this module is not used by
``export-public``, and the answer is not written to any file.

It also says which levels a take-in can use: a primary store whose limit
is below a level refuses that level, and the panel names the store.
"""

import configparser
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.commands.base import json_document
from csarc_skypiea.config import LocalStoreConfig, S3StoreConfig
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.net import NetworkError
from csarc_skypiea.store import StoreError
from csarc_skypiea.store.addressing import parse_digest

_USERINFO = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@")


@dataclass(frozen=True)
class NotesLocation:
    """The notes repository: its folder and the URL of its remote."""

    path: str
    remote: str | None
    remote_name: str | None


@dataclass(frozen=True)
class StoreLocation:
    """One store of the workspace, without any credential."""

    name: str
    kind: str
    max_level: str
    primary: bool
    opened: bool
    path: str | None = None
    endpoint: str | None = None
    bucket: str | None = None
    credentials: str | None = None


@dataclass(frozen=True)
class CacheLocation:
    """The cache of remote files: folder, bytes used and the limit."""

    path: str
    used_bytes: int
    limit_bytes: int


@dataclass(frozen=True)
class VersionLocation:
    """Where the file of one card version is.

    Attributes:
        where: ``local`` (only in local stores), ``remote`` (only in remote
            stores), ``both``, or ``none``.
        stores: The stores that hold the file.
        unreachable: The stores that could not be asked.
    """

    card: str
    version: str
    sha256: str
    size: int
    where: str
    stores: list[str]
    unreachable: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LevelLimit:
    """A level that some primary store refuses, and which stores.

    The file still goes to the other primary stores.
    """

    level: str
    refused_by: list[str]


@dataclass(frozen=True)
class LocationsView:
    """The document of the panel."""

    notes: NotesLocation
    stores: list[StoreLocation]
    cache: CacheLocation
    versions: list[VersionLocation]
    writable_levels: list[str]
    level_limits: list[LevelLimit]


def redact_url(url: str) -> str:
    """Return ``url`` without a user name or password."""
    return _USERINFO.sub(r"\1", url)


def _git_config(notes: Path) -> Path | None:
    """Return the ``config`` file of the repository at ``notes``."""
    dot = notes / ".git"
    if dot.is_dir():
        return dot / "config"
    if dot.is_file():
        text = dot.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            gitdir = (notes / text.removeprefix("gitdir:").strip()).resolve()
            common = gitdir / "commondir"
            if common.is_file():
                return (
                    gitdir / common.read_text().strip()
                ).resolve() / "config"
            return gitdir / "config"
    return None


def notes_location(notes: Path) -> NotesLocation:
    """Return the folder and the remote of a notes repository."""
    remote, name = None, None
    config = _git_config(notes)
    if config is not None and config.is_file():
        parser = configparser.ConfigParser(
            strict=False, interpolation=None, allow_no_value=True
        )
        try:
            parser.read(config, encoding="utf-8")
        except configparser.Error, OSError, UnicodeDecodeError:
            parser = configparser.ConfigParser()
        sections = [s for s in parser.sections() if s.startswith('remote "')]
        chosen = 'remote "origin"' if 'remote "origin"' in sections else None
        chosen = chosen or (sections[0] if sections else None)
        if chosen is not None and parser.has_option(chosen, "url"):
            remote = redact_url(parser.get(chosen, "url") or "")
            name = chosen.removeprefix('remote "').removesuffix('"')
    return NotesLocation(str(notes.resolve()), remote or None, name)


def _credential_kind(reference: str) -> str | None:
    kind = reference.partition(":")[0]
    return kind if kind in ("keychain", "env") else None


def store_locations(target: GuiData) -> list[StoreLocation]:
    """Return every store of the workspace, whitelisted fields only."""
    opened = {s.name for s in target.stores}
    result = []
    for config in target.config.stores_for(target.workspace):
        common: dict[str, Any] = {
            "name": config.name,
            "kind": config.kind,
            "max_level": config.max_level,
            "primary": config.primary,
            "opened": config.name in opened,
        }
        if isinstance(config, LocalStoreConfig):
            result.append(StoreLocation(path=str(config.path), **common))
        elif isinstance(config, S3StoreConfig):
            result.append(
                StoreLocation(
                    endpoint=redact_url(config.endpoint),
                    bucket=config.bucket,
                    credentials=_credential_kind(config.credentials),
                    **common,
                )
            )
    return result


def version_locations(target: GuiData) -> list[VersionLocation]:
    """Return, for every card file, the stores that hold it."""
    configured = target.config.stores_for(target.workspace)
    kinds = {c.name: c.kind for c in configured}
    opened = {s.name for s in target.stores}
    closed = [c.name for c in configured if c.name not in opened]
    cards, _ = CardRepository(target.notes).load_valid()
    result = []
    for card in cards:
        for version in card.versions:
            for record in version.files:
                holders, unreachable = [], list(closed)
                for store in target.stores:
                    try:
                        has = store.has(record.sha256)
                    except StoreError, NetworkError, OSError:
                        unreachable.append(store.name)
                        continue
                    if has:
                        holders.append(store.name)
                found = {kinds.get(name) for name in holders}
                where = "none"
                if found == {"local"}:
                    where = "local"
                elif "local" in found:
                    where = "both"
                elif found:
                    where = "remote"
                result.append(
                    VersionLocation(
                        card.id,
                        version.id,
                        parse_digest(record.sha256),
                        record.size,
                        where,
                        holders,
                        unreachable,
                    )
                )
    return result


def level_limits(target: GuiData) -> tuple[list[str], list[LevelLimit]]:
    """Return the levels some primary store accepts, and the refusals.

    A level is writable when at least one primary store accepts it; the
    file goes to every primary store that does. ``level_limits`` lists, for
    each level that some primary store refuses, which stores do not take it.

    This reads the configured limits, not the opened stores, so a primary
    store that could not be opened still counts: a take-in that needs it
    fails and names it.
    """
    levels = list(target.workspace.classification)
    primary = [
        c for c in target.config.stores_for(target.workspace) if c.primary
    ]
    writable, limits = [], []
    for level in levels:
        refused = [
            c.name
            for c in primary
            if levels.index(level) > levels.index(c.max_level)
        ]
        if refused:
            limits.append(LevelLimit(level, refused))
        if len(refused) < len(primary):
            writable.append(level)
    return writable, limits


def locations_document(target: GuiData) -> dict[str, Any]:
    """Return the document of the locations panel."""
    cache = target.cache
    writable, limits = level_limits(target)
    view = LocationsView(
        notes=notes_location(target.notes),
        stores=store_locations(target),
        cache=CacheLocation(str(cache.root), cache.usage(), cache.max_bytes),
        versions=version_locations(target),
        writable_levels=writable,
        level_limits=limits,
    )
    return json_document(target.workspace.name, view)
