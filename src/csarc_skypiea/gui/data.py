"""What the GUI API serves.

Each method returns the document that a CLI command prints with
``--json``, built by the same library functions from the same inputs:

=====================  ==================================================
Method                 Same document as
=====================  ==================================================
``workspace()``        ``workspace --json``
``topics()``           ``topics --json``
``islands()``          ``island list --all --json``
``stale()``            ``island stale --json``
``island(code)``       ``island show CODE --json``
``inventory(code)``    ``inventory [--island CODE] --json``
``queue(code)``        ``queue [--island CODE] --json``
``check()``            ``check --json``
``layout()``           ``layout --all``
``land()``             ``layout --land``
``sky(as_of)``         ``layout --sky [--as-of ISLAND@REVISION]``
=====================  ==================================================

So the GUI shows what the CLI shows, with the same level rules. Only
``card(id)`` has no CLI command: it adds the versions, files, and citing
notes of one card for the detail pane. Nothing here writes a file or runs
git.
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import CardRepository, FileRecord
from csarc_skypiea.collect import utc_now
from csarc_skypiea.commands.base import DataclassInstance, json_document
from csarc_skypiea.commands.islands import stale_document
from csarc_skypiea.commands.notes import check_result, inventory
from csarc_skypiea.commands.sources import manual_queue
from csarc_skypiea.commands.workspace import workspace_info
from csarc_skypiea.config import Config, StoreConfig, Workspace
from csarc_skypiea.gui.hashes import HashCache
from csarc_skypiea.islands import (
    IslandRepository,
    cited_work,
    is_island_code,
    island_cards,
    list_islands,
    show_island,
    visible_cards,
)
from csarc_skypiea.land import workspace_land
from csarc_skypiea.layout import workspace_layout
from csarc_skypiea.notes import load_notes
from csarc_skypiea.sky import workspace_sky
from csarc_skypiea.store import (
    ContentStore,
    StoreRouter,
    StoreUnavailableError,
    open_store,
)
from csarc_skypiea.store.addressing import parse_digest
from csarc_skypiea.store.cache import BlobCache, local_copy
from csarc_skypiea.topics import load_topics, resolve_topics, topics_view

PDF = "application/pdf"


class NotFoundError(LookupError):
    """The request names something that is not there or is not valid."""


def _require_code(code: str) -> str:
    """Return ``code`` if it is an island code; check before any path.

    Raises:
        NotFoundError: ``code`` is not a short code, for example it holds
            ``/`` or ``..``.
    """
    if not is_island_code(code):
        raise NotFoundError(code)
    return code


@dataclass(frozen=True)
class FileRef:
    """One stored file of a card, as the GUI serves it.

    Attributes:
        digest: The bare sha256 of the file.
        path: A local copy whose sha256 was checked, as ``store get`` gives.
        size: The size of that copy in bytes.
        media_type: The media type that the card records.
        card: The work ID of the card that lists the file.
    """

    digest: str
    path: Path
    size: int
    media_type: str
    card: str


@dataclass(frozen=True)
class CardFile:
    """One file of a version in the detail pane."""

    sha256: str
    size: int
    media_type: str
    stored: bool


@dataclass(frozen=True)
class CardVersion:
    """One version (a room of the house) in the detail pane."""

    id: str
    type: str
    label: str
    fetch_status: str | None
    files: list[CardFile]


@dataclass(frozen=True)
class CardCitation:
    """One place in a note that cites the card."""

    note: str
    line: int
    id: str
    first_page: int | None
    last_page: int | None


@dataclass(frozen=True)
class CardDetail:
    """The detail pane of one card: no CLI command prints this."""

    id: str
    title: str
    authors: list[str]
    year: int | None
    status: str
    classification: str
    tlp: str
    manual_reason: str | None
    versions: list[CardVersion]
    cited_by: list[CardCitation]


class GuiData:
    """Read the notes repository and stores of one workspace."""

    def __init__(
        self,
        config: Config,
        workspace: Workspace,
        notes: Path,
        warn: Callable[[str], None],
    ) -> None:
        """Open the readable stores of the workspace once, like the CLI.

        A store that cannot be opened is left out with a warning, as each
        CLI command does.
        """
        self.config = config
        self.workspace = workspace
        self.notes = notes
        self.stores: list[ContentStore] = []
        # Stores that could not be opened, by name, with the reason.
        self.unopened: dict[str, str] = {}
        self.cache = BlobCache(config.cache.path, config.cache.max_bytes)
        # Local copies already checked in this run, by digest. Handler
        # threads share it, so the lock guards each lookup and fetch.
        self._copies: dict[str, Path] = {}
        self._copies_lock = threading.Lock()
        # Hashes of scanned store-folder files, so a refresh is cheap.
        self.hashes = HashCache()
        for store_config in config.stores_for(workspace):
            try:
                self.stores.append(open_store(store_config, workspace))
            except StoreUnavailableError as error:
                self.unopened[store_config.name] = str(error)
                warn(f"WARNING: {error}")

    def router(self) -> StoreRouter:
        """Return the router over the primary stores, for the write paths.

        A store that accepts the level but could not be opened at start
        fails the write with the reason, instead of being left out.
        """
        by_name = {s.name: s for s in self.stores}

        def opener(config: StoreConfig) -> ContentStore:
            if config.name in by_name:
                return by_name[config.name]
            reason = self.unopened.get(
                config.name, f"Store '{config.name}' is not available."
            )
            raise StoreUnavailableError(reason)

        return StoreRouter(
            self.workspace, self.config.stores_for(self.workspace), opener
        )

    def _document(self, data: DataclassInstance) -> dict[str, Any]:
        return json_document(self.workspace.name, data)

    def workspace_doc(self) -> dict[str, Any]:
        """Return the document of ``workspace --json``."""
        return self._document(workspace_info(self.config, self.workspace))

    def topics(self) -> dict[str, Any]:
        """Return the document of ``topics --json``."""
        tree = load_topics(self.notes)
        cards = CardRepository(self.notes).load_valid()[0]
        view = topics_view(
            None if tree is None else resolve_topics(tree, None),
            [card.id for card in cards],
        )
        return self._document(view)

    def islands(self) -> dict[str, Any]:
        """Return the document of ``island list --all --json``."""
        islands, _ = IslandRepository(self.notes).load_valid()
        result = list_islands(islands, utc_now().date(), include_archived=True)
        return self._document(result)

    def stale(self) -> dict[str, Any]:
        """Return the document of ``island stale --json``."""
        result = stale_document(IslandRepository(self.notes), self.notes, None)
        return self._document(result)

    def island(self, code: str) -> dict[str, Any]:
        """Return the document of ``island show CODE --json``.

        Raises:
            NotFoundError: ``code`` is not an island code.
            IslandError: The island is missing or not valid.
        """
        island = IslandRepository(self.notes).load(_require_code(code))
        cards, _ = CardRepository(self.notes).load_valid()
        notes, _ = load_notes(self.notes)
        view = show_island(island, cards, notes, self.stores, utc_now().date())
        return self._document(view)

    def inventory(self, code: str | None) -> dict[str, Any]:
        """Return the document of ``inventory [--island CODE] --json``."""
        cards = CardRepository(self.notes).load_all()
        if code is not None:
            island = IslandRepository(self.notes).load(_require_code(code))
            cards = island_cards(cards, island)
        return self._document(inventory(cards, self.stores))

    def queue(self, code: str | None) -> dict[str, Any]:
        """Return the document of ``queue [--island CODE] --json``."""
        cards = CardRepository(self.notes).load_all()
        islands = IslandRepository(self.notes)
        if code is not None:
            cards = island_cards(cards, islands.load(_require_code(code)))
        else:
            valid, _ = islands.load_valid()
            cards = visible_cards(cards, valid)
        return self._document(manual_queue(cards))

    def check(self) -> dict[str, Any]:
        """Return the document of ``check --json``."""
        cards, card_problems = CardRepository(self.notes).load_valid()
        notes, note_problems = load_notes(self.notes)
        islands, island_problems = IslandRepository(self.notes).load_valid()
        result = check_result(
            cards,
            notes,
            self.workspace.classification,
            self.stores,
            problems=[*card_problems, *note_problems, *island_problems],
            islands=islands,
        )
        return self._document(result)

    def layout(self, as_of: str | None = None) -> dict[str, Any]:
        """Return the document of ``layout --all``.

        Raises:
            NotFoundError: ``as_of`` is given. ``layout --as-of`` is not
                part of the library yet; the panel then shows a fallback.
        """
        if as_of is not None:
            raise NotFoundError(as_of)
        return workspace_layout(
            self.notes, self.workspace, self.stores, include_archived=True
        )

    def land(self) -> dict[str, Any]:
        """Return the document of ``layout --land``."""
        return workspace_land(self.notes, self.workspace, self.stores)

    def sky(
        self, as_of: str | None = None, land: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Return the document of ``layout --sky [--as-of ...]``.

        ``land`` is the land of another topic tree, so that the islands float
        over the land that is drawn.

        Raises:
            NotFoundError: ``as_of`` does not name a revision of an island.
        """
        try:
            return workspace_sky(
                self.notes, self.workspace, self.stores, as_of=as_of, land=land
            )
        except ValueError as error:
            raise NotFoundError(as_of or "") from error

    def card(self, card_id: str) -> dict[str, Any] | None:
        """Return the detail document of one card, or None if it is unknown."""
        cards, _ = CardRepository(self.notes).load_valid()
        card = next((c for c in cards if c.id == card_id), None)
        if card is None:
            return None
        notes, _ = load_notes(self.notes)
        citing = [
            CardCitation(
                note.path,
                citation.line,
                citation.id,
                citation.first_page,
                citation.last_page,
            )
            for note in notes
            for citation in note.citations
            if cited_work(citation.id) == card.id
        ]
        versions = [
            CardVersion(
                id=version.id,
                type=version.type,
                label=version.label,
                fetch_status=version.fetch_status,
                files=[self._card_file(f) for f in version.files],
            )
            for version in card.versions
        ]
        detail = CardDetail(
            id=card.id,
            title=card.title,
            authors=list(card.authors),
            year=card.year,
            status=card.status,
            classification=card.classification,
            tlp=card.tlp,
            manual_reason=card.manual_reason,
            versions=versions,
            cited_by=citing,
        )
        return self._document(detail)

    def _card_file(self, record: FileRecord) -> CardFile:
        return CardFile(
            sha256=record.sha256,
            size=record.size,
            media_type=record.media_type,
            stored=self._store_of(record.sha256) is not None,
        )

    def _store_of(self, digest: str) -> ContentStore | None:
        return next((s for s in self.stores if s.has(digest)), None)

    def file(self, digest: str) -> FileRef | None:
        """Return a stored file that a valid source card lists.

        The GUI serves only files that a card of this workspace names, from
        the stores of this workspace. Like ``store get``, the first request
        checks the sha256 of the copy; a remote blob goes through the cache.

        Raises:
            StoreError: The copy does not match its digest, or the cache
                cannot hold it.
        """
        try:
            bare = parse_digest(digest)
        except ValueError:
            return None
        cards, _ = CardRepository(self.notes).load_valid()
        record, card_id = next(
            (
                (record, card.id)
                for card in cards
                for version in card.versions
                for record in version.files
                if parse_digest(record.sha256) == bare
            ),
            (None, None),
        )
        if record is None or card_id is None:
            return None
        with self._copies_lock:
            path = self._copies.get(bare)
            # The cache can evict a remote copy; then fetch it again.
            if path is None or not path.is_file():
                if self._store_of(bare) is None:
                    return None
                path, _ = local_copy(self.stores, self.cache, bare)
                self._copies[bare] = path
        return FileRef(
            bare, path, path.stat().st_size, record.media_type, card_id
        )

    def cited_pdf(self, cited: str) -> str | None:
        """Return the digest of the PDF to open for a citation.

        A version ID opens the first stored PDF of that version. A work ID
        opens the first stored PDF of the card, in version order.
        """
        cards, _ = CardRepository(self.notes).load_valid()
        card = next((c for c in cards if c.id == cited_work(cited)), None)
        if card is None:
            return None
        versions = [v for v in card.versions if v.id == cited]
        for version in versions or card.versions:
            for record in version.files:
                if record.media_type == PDF and self._store_of(record.sha256):
                    return parse_digest(record.sha256)
        return None
