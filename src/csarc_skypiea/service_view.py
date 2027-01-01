"""What the login service tells a signed-in user about the content.

This is the fourth step of the second milestone of the
``hosted-service-and-public-demo`` ADR (Issue #243); the threat model is
``docs/threat-models/hosted-service.md`` (T5, T6, T7). Every answer is made
from a :class:`Scope`, and a scope only holds what ``visible`` allowed:

- :class:`Catalog` reads the cards, notes and islands of each served
  workspace and computes the level of every item (``service_policy.items``).
  It keeps the result for a short time so that one request does not read
  every file.
- :meth:`Catalog.scope` filters the items of one user through
  :func:`csarc_skypiea.service_policy.visible`, once, in one place. A route
  receives the scope and nothing else, so no route can reach an item that
  the filter dropped.
- An item that is hidden, an item that does not exist and a workspace the
  user holds no grant on all give ``None``; the caller answers all three
  with the same 404.
- An original is asked for by the digest of a file that a visible card
  holds; a digest that no visible card holds is as unknown as one that does
  not exist (:class:`Original`; the delivery is in ``service_original``).
- The views are written out field by field. Nothing is copied from the
  documents of the local GUI, which carry store names, file locations and
  citing notes of any level.
- The layout is computed again from what the user may see, never cut out of
  the layout of everything: the places of the visible islands then depend
  only on visible islands, so a gap or a crowded corner says nothing about
  what is hidden.
"""

import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from csarc_skypiea.cards import CardRepository, SourceCard, Version
from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import Island, IslandRepository
from csarc_skypiea.layout import build_layout
from csarc_skypiea.notes import Note, load_notes
from csarc_skypiea.service_policy import (
    KIND_CARD,
    KIND_ISLAND,
    KIND_NOTE,
    PERSONAL,
    Content,
    Item,
    User,
    items,
    visible,
)

# How long a read of the content is reused. Content changes by a fast
# forward every few minutes at most, so a short wait costs nothing.
CACHE_SECONDS = 30.0
MAX_NOTE_BYTES = 1024 * 1024
# The keys of a house that tell about files and stores; the service holds no
# store, so they would say nothing true.
_HOUSE_STORE_KEYS = ("state", "files", "stored", "queue", "warnings", "rooms")


class CatalogError(Exception):
    """The content cannot be read and there is no earlier read to use."""


@dataclass(frozen=True)
class Loaded:
    """Everything one workspace holds, with the level of each item.

    Attributes:
        workspace: The workspace.
        root: The notes folder of the workspace.
        cards: The valid cards by ID.
        notes: The notes by path.
        islands: The islands by code.
        levels: The level of each ``(kind, id)``.
    """

    workspace: Workspace
    root: Path
    cards: Mapping[str, SourceCard]
    notes: Mapping[str, Note]
    islands: Mapping[str, Island]
    items: Sequence[Item]


def load(workspace: Workspace, root: Path) -> Loaded:
    """Read one workspace and compute the level of every item.

    Raises:
        OSError: A file cannot be read.
    """
    cards, _ = CardRepository(root).load_valid()
    notes, _ = load_notes(root)
    islands, _ = IslandRepository(root).load_valid()
    computed = items(
        workspace.name,
        tuple(workspace.classification),
        Content(cards, notes, islands),
    )
    return Loaded(
        workspace,
        root,
        {card.id: card for card in cards},
        {note.path: note for note in notes},
        {island.code: island for island in islands},
        computed,
    )


class Catalog:
    """The served workspaces, read now and then."""

    def __init__(
        self,
        mounts: Sequence[tuple[Workspace, Path]],
        *,
        loader: Callable[[Workspace, Path], Loaded] = load,
        cache_seconds: float = CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Remember the workspaces; nothing is read yet."""
        self._mounts = tuple(mounts)
        self._loader = loader
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._loaded: dict[str, Loaded] = {}
        self._read_at: dict[str, float] = {}

    def snapshot(self) -> dict[str, Loaded]:
        """Return every workspace, read again when the last read is old.

        A workspace that cannot be read keeps its last good read. One that
        was never read well is left out.

        Raises:
            CatalogError: No workspace could be read at all.
        """
        with self._lock:
            now = self._clock()
            for workspace, root in self._mounts:
                name = workspace.name
                fresh = (
                    name in self._read_at
                    and now - self._read_at[name] < self._cache_seconds
                )
                if fresh:
                    continue
                try:
                    self._loaded[name] = self._loader(workspace, root)
                except OSError, ValueError, RecursionError:
                    # Try again on the next request; do not wait a whole
                    # interval before the next attempt and do not drop the
                    # last good read.
                    continue
                self._read_at[name] = now
            if not self._loaded:
                raise CatalogError("The content cannot be read.")
            return dict(self._loaded)

    def scope(self, user: User) -> Scope:
        """Return what ``user`` may see of every workspace.

        Raises:
            CatalogError: The content cannot be read.
        """
        return Scope(user, self.snapshot())


@dataclass(frozen=True)
class Original:
    """A file the user may ask for, found through a card the user may see.

    Attributes:
        workspace: The workspace of the card.
        digest: The bare hex sha256 of the file.
        card: The ID of the visible card that holds the file.
        level: The level of that card.
        size: The size the card says; the store's own size decides later.
        media_type: The media type the card says; never sent to the member.
    """

    workspace: str
    digest: str
    card: str
    level: str
    size: int
    media_type: str


@dataclass(frozen=True)
class Opened:
    """What one user may see of one workspace.

    Attributes:
        loaded: The workspace as read; used only to read its levels.
        ceiling: The highest level the user holds here.
        cards: The visible cards by ID.
        notes: The visible notes by path.
        islands: The visible islands by code.
        files: The files of the visible cards, by bare hex digest.
    """

    loaded: Loaded
    ceiling: str
    cards: Mapping[str, SourceCard]
    notes: Mapping[str, Note]
    islands: Mapping[str, Island]
    files: Mapping[str, Original]


class Scope:
    """What one user may see; the only way a route reaches the content."""

    def __init__(self, user: User, loaded: Mapping[str, Loaded]) -> None:
        """Filter every workspace through ``visible`` for ``user``."""
        self.user = user
        self._opened: dict[str, Opened] = {}
        for name, content in loaded.items():
            grant = user.grants.get(name)
            if grant is None:
                continue
            shown = [i for i in content.items if visible(user, i)]
            cards = {
                i.id: content.cards[i.id]
                for i in shown
                if i.kind == KIND_CARD and i.id in content.cards
            }
            self._opened[name] = Opened(
                content,
                grant.level,
                cards,
                {
                    i.id: content.notes[i.id]
                    for i in shown
                    if i.kind == KIND_NOTE and i.id in content.notes
                },
                {
                    i.id: content.islands[i.id]
                    for i in shown
                    if i.kind == KIND_ISLAND and i.id in content.islands
                },
                _files(name, cards, _personal_digests(content)),
            )

    def workspace(self, name: str) -> Opened | None:
        """Return what the user may see of ``name``, or None.

        None means there is no such workspace or the user holds no grant on
        it; the two cannot be told apart.
        """
        return self._opened.get(name)

    def grants(self) -> list[tuple[str, str]]:
        """Return each workspace the user holds a grant on and its ceiling."""
        return [(n, self._opened[n].ceiling) for n in sorted(self._opened)]


def _personal_digests(content: Loaded) -> set[str]:
    """Return the digests of the files that a ``personal`` card holds."""
    personal = {
        i.id
        for i in content.items
        if i.kind == KIND_CARD and i.level == PERSONAL
    }
    return {
        record.sha256.removeprefix("sha256:")
        for card_id in personal & content.cards.keys()
        for version in content.cards[card_id].versions
        for record in version.files
    }


def _files(
    workspace: str, cards: Mapping[str, SourceCard], personal: set[str]
) -> dict[str, Original]:
    """Return the files of the visible cards by bare digest.

    A digest that a visible card holds is askable, even when a hidden card
    holds the same bytes: the bytes are the same and a visible card says
    which level they have. The first card by ID names the file. A file that
    a ``personal`` card also holds is not askable.
    """
    found: dict[str, Original] = {}
    for card_id in sorted(cards):
        card = cards[card_id]
        for version in card.versions:
            for record in version.files:
                digest = record.sha256.removeprefix("sha256:")
                if digest in personal:
                    continue
                found.setdefault(
                    digest,
                    Original(
                        workspace,
                        digest,
                        card.id,
                        card.classification,
                        record.size,
                        record.media_type,
                    ),
                )
    return found


# The views.


def _card_list(card: SourceCard) -> dict[str, Any]:
    return {
        "id": card.id,
        "title": card.title,
        "authors": list(card.authors),
        "year": card.year,
        "classification": card.classification,
    }


def _note_list(note: Note) -> dict[str, Any]:
    return {
        "path": note.path,
        "classification": note.classification,
        "citations": len(note.citations),
    }


def _island_list(island: Island) -> dict[str, Any]:
    return {
        "code": island.code,
        "title": island.title,
        "kind": island.kind,
        "status": island.status,
    }


def _version(version: Version) -> dict[str, Any]:
    return {
        "id": version.id,
        "type": version.type,
        "label": version.label,
        "fetch_status": version.fetch_status,
        "files": [
            {
                "sha256": record.sha256,
                "size": record.size,
                "media_type": record.media_type,
            }
            for record in version.files
        ],
    }


def card_view(opened: Opened, card_id: str) -> dict[str, Any] | None:
    """Return one card, with only the notes that cite it and are visible."""
    card = opened.cards.get(card_id)
    if card is None:
        return None
    cited_by = [
        {"path": path, "line": c.line, "id": c.id, "first_page": c.first_page}
        for path, note in sorted(opened.notes.items())
        for c in note.citations
        if c.id.partition("@")[0] == card.id
    ]
    return {
        **_card_list(card),
        "status": card.status,
        "tlp": card.tlp,
        "added": card.added,
        "identifiers": dict(card.identifiers),
        "versions": [_version(v) for v in card.versions],
        "cited_by": cited_by,
    }


def note_view(opened: Opened, path: str) -> dict[str, Any] | None:
    """Return one note with its text, or None."""
    note = opened.notes.get(path)
    if note is None:
        return None
    return {
        **_note_list(note),
        "tlp": note.tlp,
        "cites": sorted({c.id for c in note.citations}),
        "text": _read_note(opened.loaded.root, note.path),
    }


def _read_note(root: Path, path: str) -> str | None:
    """Read the text of a note that the catalog already knows.

    The path comes from the loaded note, never from the request. A path that
    leaves the folder, a link and a file that is too large give None.
    """
    target = root / path
    try:
        if target.is_symlink() or not target.is_file():
            return None
        if root.resolve() not in target.resolve().parents:
            return None
        if target.stat().st_size > MAX_NOTE_BYTES:
            return None
        return target.read_text(encoding="utf-8")
    except OSError, UnicodeError:
        return None


def island_view(opened: Opened, code: str) -> dict[str, Any] | None:
    """Return one island, or None."""
    island = opened.islands.get(code)
    if island is None:
        return None
    return {
        **_island_list(island),
        "question": island.question,
        "created": island.created,
        "as_of": island.as_of,
        "last_reviewed": island.last_reviewed,
        "conclusion": island.conclusion,
        "builds_on": list(island.builds_on),
        "sources": [{"id": s.id, "topic": s.topic} for s in island.sources],
        "notes": list(island.notes),
        "claims": [
            {
                "id": c.id,
                "text": c.text,
                "status": c.status,
                "evidence": [
                    {"id": e.id, "page": e.page, "stance": e.stance}
                    for e in c.evidence
                ],
            }
            for c in island.claims
        ],
    }


def layout_view(opened: Opened) -> dict[str, Any]:
    """Return the layout of the islands the user may see.

    It is laid out from the visible islands, cards and notes only. A visible
    island cites only visible cards, so no house is dropped.
    """
    workspace = opened.loaded.workspace
    document = build_layout(
        sorted(opened.islands.values(), key=lambda i: i.code),
        list(opened.cards.values()),
        list(opened.notes.values()),
        workspace=workspace.name,
        levels=tuple(workspace.classification),
        stored=lambda _digest: False,
        marks={},
        max_level=opened.ceiling,
    )
    for island in document["islands"]:
        for house in island["houses"]:
            for key in _HOUSE_STORE_KEYS:
                house.pop(key, None)
    return document


# The routes. Every route is a function of a scope and the captured parts of
# the path; the service has no other way to answer with content.


@dataclass(frozen=True)
class Route:
    """One path pattern and what answers it.

    Attributes:
        name: A short name, for tests and docs.
        pattern: Matches the whole path; its groups are passed on.
        answer: Takes the scope and the groups; returns the document, an
            :class:`Original` to deliver, or None for the one 404 answer.
    """

    name: str
    pattern: re.Pattern[str]
    answer: Callable[..., dict[str, Any] | Original | None]


def _in(
    scope: Scope,
    workspace: str,
    make: Callable[[Opened], dict[str, Any] | None],
) -> dict[str, Any] | None:
    opened = scope.workspace(unquote(workspace))
    return None if opened is None else make(opened)


def _me(scope: Scope) -> dict[str, Any]:
    """Return who the user is and the roles the roster gives them."""
    return {"user": scope.user.name, "roles": list(scope.user.roles)}


def _workspaces(scope: Scope) -> dict[str, Any]:
    return {
        "workspaces": [
            {"name": name, "ceiling": ceiling}
            for name, ceiling in scope.grants()
        ]
    }


def _list(
    scope: Scope, workspace: str, key: str, rows: Callable[[Opened], list[Any]]
) -> dict[str, Any] | None:
    return _in(scope, workspace, lambda o: {key: rows(o)})


def _cards(scope: Scope, workspace: str) -> dict[str, Any] | None:
    return _list(
        scope,
        workspace,
        "cards",
        lambda o: [_card_list(c) for _, c in sorted(o.cards.items())],
    )


def _notes(scope: Scope, workspace: str) -> dict[str, Any] | None:
    return _list(
        scope,
        workspace,
        "notes",
        lambda o: [_note_list(n) for _, n in sorted(o.notes.items())],
    )


def _islands(scope: Scope, workspace: str) -> dict[str, Any] | None:
    return _list(
        scope,
        workspace,
        "islands",
        lambda o: [_island_list(i) for _, i in sorted(o.islands.items())],
    )


def _layout(scope: Scope, workspace: str) -> dict[str, Any] | None:
    return _in(scope, workspace, layout_view)


def _card(scope: Scope, workspace: str, card_id: str) -> dict[str, Any] | None:
    return _in(scope, workspace, lambda o: card_view(o, unquote(card_id)))


def _note(scope: Scope, workspace: str, path: str) -> dict[str, Any] | None:
    return _in(scope, workspace, lambda o: note_view(o, unquote(path)))


def _island(scope: Scope, workspace: str, code: str) -> dict[str, Any] | None:
    return _in(scope, workspace, lambda o: island_view(o, unquote(code)))


def _original(scope: Scope, workspace: str, digest: str) -> Original | None:
    opened = scope.workspace(unquote(workspace))
    return None if opened is None else opened.files.get(digest)


_W = r"/api/w/([^/]+)"
ROUTES: tuple[Route, ...] = (
    Route("me", re.compile(r"/api/me"), _me),
    Route("workspaces", re.compile(r"/api/workspaces"), _workspaces),
    Route("layout", re.compile(_W + r"/layout"), _layout),
    Route("cards", re.compile(_W + r"/cards"), _cards),
    Route("card", re.compile(_W + r"/card/([^/]+)"), _card),
    Route("notes", re.compile(_W + r"/notes"), _notes),
    Route("note", re.compile(_W + r"/note/(.+)"), _note),
    Route("islands", re.compile(_W + r"/islands"), _islands),
    Route("island", re.compile(_W + r"/island/([^/]+)"), _island),
    Route(
        "original",
        re.compile(_W + r"/original/([0-9a-f]{64})"),
        _original,
    ),
)


def find(path: str) -> tuple[Route, tuple[str, ...]] | None:
    """Return the route that answers ``path`` and its captured parts."""
    for route in ROUTES:
        found = route.pattern.fullmatch(path)
        if found is not None:
            return route, found.groups()
    return None
