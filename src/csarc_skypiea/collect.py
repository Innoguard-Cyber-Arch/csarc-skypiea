"""Collect sources into cards: intake, fetch, and scan.

These functions hold the logic of the ``search``, ``intake``, ``fetch``,
``queue``, and ``scan`` commands, so that tests can call them directly.
"""

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from csarc_skypiea.cards import (
    CardRepository,
    FileRecord,
    SourceCard,
    Version,
    find_by_identity,
    identity_pairs,
    make_short,
    normalize_title,
    unique_short,
)
from csarc_skypiea.identifiers import Identifier
from csarc_skypiea.net import MAX_BYTES, HttpClient, NetworkError, Response
from csarc_skypiea.pdf import MEDIA_TYPE, is_pdf, title_candidates
from csarc_skypiea.sources import Record, SourceError, VersionRecord
from csarc_skypiea.sources.arxiv import INTERVAL_SECONDS, ArxivClient
from csarc_skypiea.sources.openalex import OpenAlexClient
from csarc_skypiea.store import (
    ClassificationError,
    ContentStore,
    PutResult,
    StoreRouter,
)

# A title shorter than this, after normalization, never matches by text.
MIN_TITLE_CHARS = 12
# scan looks for a card title in this many normalized first-page chars.
FIRST_PAGE_CHARS = 400


def utc_now() -> datetime:
    """Return the current UTC time without microseconds."""
    return datetime.now(UTC).replace(microsecond=0)


def timestamp(moment: datetime) -> str:
    """Return ``moment`` as ``YYYY-MM-DDTHH:MM:SSZ``."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Sources:
    """The metadata clients that intake uses."""

    arxiv: ArxivClient
    openalex: OpenAlexClient

    @classmethod
    def over(
        cls, http: HttpClient, *, interval: float = INTERVAL_SECONDS
    ) -> Sources:
        """Return clients that share one HTTP client."""
        return cls(ArxivClient(http, interval=interval), OpenAlexClient(http))


def lookup(sources: Sources, identifier: Identifier) -> Record:
    """Return the merged record for one parsed input.

    Raises:
        SourceError: No source knows the identifier, or a source failed.
        NetworkError: A request failed.
    """
    if identifier.kind == "url":
        url = identifier.value
        return Record(
            title=url,
            identifiers={"url": url},
            versions=[VersionRecord("other", "web", {"url": url}, url)],
        )
    if identifier.kind == "arxiv":
        found = sources.arxiv.lookup(identifier.value)
        if found is None:
            raise SourceError(
                f"arXiv ID '{identifier.value}' was not found: arXiv returned "
                "no entry. Check the ID."
            )
        extra = sources.openalex.lookup_doi(
            f"10.48550/arxiv.{identifier.value}"
        )
        if extra is not None:
            # Prefer the OpenAlex title: it follows the published version.
            extra.merge(found)
            return extra
        return found
    found = sources.openalex.lookup_doi(identifier.value)
    if found is None:
        raise SourceError(
            f"DOI '{identifier.value}' was not found: OpenAlex has no work "
            "for it. Check the DOI or intake a URL instead."
        )
    if arxiv := found.identifiers.get("arxiv"):
        preprint = sources.arxiv.lookup(arxiv)
        if preprint is not None:
            found.merge(preprint)
    return found


@dataclass
class IntakeResult:
    """The outcome of one intake."""

    card: SourceCard
    created: bool
    possible_duplicates: list[str] = field(default_factory=list)


def intake_record(
    repository: CardRepository,
    cards: list[SourceCard],
    record: Record,
    *,
    level: str,
    tlp: str,
    now: datetime,
) -> IntakeResult:
    """Merge ``record`` into the card with the same identifier, or add one.

    Only equal identifiers merge. A card with an equal normalized title but
    no shared identifier is listed as a possible duplicate, never merged.
    ``cards`` is updated in place.
    """
    pairs = identity_pairs(record.identifiers)
    for version in record.versions:
        pairs |= identity_pairs(version.identifiers)
    existing = find_by_identity(cards, pairs)
    if existing is not None:
        if _merge_into(existing, record):
            repository.save(existing)
        return IntakeResult(existing, created=False)
    short = unique_short(
        make_short(record.title, record.authors, record.year),
        (c.short for c in cards),
    )
    title_key = normalize_title(record.title)
    duplicates = [
        c.id
        for c in cards
        if title_key and normalize_title(c.title) == title_key
    ]
    card = SourceCard(
        id=f"w:{short}",
        title=record.title,
        status="candidate",
        classification=level,
        tlp=tlp,
        added=now.date().isoformat(),
        authors=list(record.authors),
        year=record.year,
        identifiers=dict(record.identifiers),
        possible_duplicates=duplicates,
    )
    _merge_into(card, record)
    repository.save(card)
    cards.append(card)
    return IntakeResult(card, created=True, possible_duplicates=duplicates)


def _merge_into(card: SourceCard, record: Record) -> bool:
    changed = False
    for key, value in record.identifiers.items():
        if key not in card.identifiers:
            card.identifiers[key] = value
            changed = True
    for incoming in record.versions:
        current = card.version(incoming.label)
        if current is None:
            card.versions.append(
                Version(
                    id=f"v:{card.short}@{incoming.label}",
                    type=incoming.type,
                    label=incoming.label,
                    identifiers=dict(incoming.identifiers),
                    pdf_url=incoming.pdf_url,
                )
            )
            changed = True
        elif current.pdf_url is None and incoming.pdf_url:
            current.pdf_url = incoming.pdf_url
            changed = True
    return changed


# Storing files.


def put_everywhere(
    stores: Sequence[ContentStore], data: bytes, level: str
) -> list[PutResult]:
    """Store ``data`` in every store; check every level limit first.

    ``stores`` are the stores that accept ``level``, from a
    :class:`~csarc_skypiea.store.StoreRouter`. The check here stays as a
    second guard: a store never receives a level above its limit.
    """
    for store in stores:
        store.check_level(level)
    return [store.put_bytes(data, level=level) for store in stores]


def attach_file(
    card: SourceCard,
    version: Version,
    result: PutResult,
    *,
    source: str,
    now: datetime,
) -> None:
    """Record a stored PDF on ``version`` and mark the card downloaded."""
    version.fetch_status = None
    if not any(f.sha256 == result.address for f in version.files):
        version.files.append(
            FileRecord(
                sha256=result.address,
                size=result.size,
                media_type=MEDIA_TYPE,
                source=source,
                retrieved=timestamp(now),
            )
        )
    if card.status in ("candidate", "manual-download"):
        card.status = "downloaded"
        card.manual_reason = None
        card.manual_note = None


# fetch.


@dataclass
class FetchResult:
    """The outcome of fetching one card."""

    card: SourceCard
    outcome: str  # "downloaded", "manual-download", or "retry"
    notes: list[str] = field(default_factory=list)
    stored: PutResult | None = None
    # Set with the outcome "hash-changed": the recorded and the new files.
    old_addresses: list[str] = field(default_factory=list)
    new_address: str | None = None


def _store_download(
    card: SourceCard,
    version: Version,
    response: Response,
    stores: Sequence[ContentStore],
    notes: list[str],
    now: datetime,
    accept_new_hash: bool,
) -> FetchResult:
    address = f"sha256:{hashlib.sha256(response.body).hexdigest()}"
    old = [f.sha256 for f in version.files]
    changed = bool(old) and address not in old
    if changed and not accept_new_hash:
        notes.append(
            f"'{response.url}' returned {address}, but the card records "
            f"{', '.join(old)}. Nothing was changed. Check the file, then "
            "run 'csarc-skypiea fetch --accept-new-hash' to accept it."
        )
        return FetchResult(card, "hash-changed", notes, None, old, address)
    results = put_everywhere(stores, response.body, card.classification)
    if changed:
        version.files = []
    attach_file(card, version, results[0], source=response.url, now=now)
    if changed:
        version.files[0].note = (
            f"Replaced {', '.join(old)} on {timestamp(now)}: the file bytes "
            "changed and a person accepted them with --accept-new-hash."
        )
    return FetchResult(card, "downloaded", notes, results[0])


def fetch_card(
    card: SourceCard,
    http: HttpClient,
    router: StoreRouter,
    *,
    now: datetime,
    accept_new_hash: bool = False,
) -> FetchResult:
    """Download the first open PDF of ``card`` into the stores for its level.

    The stores are the primary stores that accept the level of the card;
    they are chosen before any download, so a level that no store accepts,
    or a store that cannot be opened, fails with the card unchanged.

    The card status becomes ``downloaded``, or ``manual-download`` when no
    version has an open PDF. A network failure leaves the status unchanged.
    Each version that the server refused gets a ``fetch_status``, also when
    fetch then stores a lower-priority version. The caller saves the card.

    A version that already has files and now downloads with another
    sha256 is not changed: the outcome is ``hash-changed``, with the old
    and the new address. With ``accept_new_hash``, the new file replaces
    the old records, and the new record says why.
    """
    stores = router.for_level(card.classification)
    notes: list[str] = []
    failed = False
    statuses: list[int] = []
    for version in card.versions_by_priority():
        if version.pdf_url is None:
            continue
        try:
            response = http.get(version.pdf_url, accept=MEDIA_TYPE)
        except NetworkError as error:
            notes.append(str(error))
            failed = True
            continue
        if not response.ok:
            statuses.append(response.status)
            version.fetch_status = fetch_status(response.status)
            notes.append(
                f"'{version.pdf_url}' returned HTTP {response.status}."
            )
            continue
        if not is_pdf(response.body):
            # A web page instead of a PDF is usually a login or bot wall.
            statuses.append(403)
            version.fetch_status = "fetch-blocked"
            notes.append(f"'{version.pdf_url}' did not return a PDF file.")
            continue
        return _store_download(
            card, version, response, stores, notes, now, accept_new_hash
        )
    if failed:
        return FetchResult(card, "retry", notes)
    card.status = "manual-download"
    if card.manual_reason is None:
        card.manual_reason = manual_reason(card, statuses)
    return FetchResult(card, "manual-download", notes)


@dataclass
class RestoreResult:
    """The outcome of restoring the missing store files of one card."""

    card: SourceCard
    # "restored", "mismatch", "no-source", or "retry".
    outcome: str
    notes: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)


def missing_files(
    card: SourceCard, router: StoreRouter
) -> list[tuple[Version, FileRecord, list[ContentStore]]]:
    """Return each recorded file of ``card`` that some store lacks.

    Only the primary stores that accept the level of the card count: a
    store that refuses the level is not missing the file, and it is never
    asked to take it. When no store accepts the level, nothing is missing.

    Raises:
        StoreError: A store that accepts the level cannot be opened.
    """
    try:
        stores = router.for_level(card.classification)
    except ClassificationError:
        return []
    found = []
    for version in card.versions:
        for record in version.files:
            lacking = [s for s in stores if not s.has(record.sha256)]
            if lacking:
                found.append((version, record, lacking))
    return found


def _restore_url(version: Version, record: FileRecord) -> str | None:
    if record.source.startswith(("https://", "http://")):
        return record.source
    return version.pdf_url


def restore_card(
    card: SourceCard,
    pending: Sequence[tuple[Version, FileRecord, list[ContentStore]]],
    http: HttpClient,
) -> RestoreResult:
    """Download the missing files of ``card`` and store the ones that match.

    A download whose sha256 differs from the card record is never stored.
    A file with no source URL is listed and not retried. The card is not
    changed.
    """
    notes: list[str] = []
    restored: list[str] = []
    outcomes: set[str] = set()
    for version, record, lacking in pending:
        url = _restore_url(version, record)
        if url is None:
            outcomes.add("no-source")
            notes.append(
                f"'{record.sha256}' on '{version.id}' has no source URL "
                "to download from. Store the file with 'csarc-skypiea scan'."
            )
            continue
        try:
            response = http.get(url, accept=MEDIA_TYPE)
        except NetworkError as error:
            outcomes.add("retry")
            notes.append(str(error))
            continue
        if not response.ok:
            outcomes.add("retry")
            notes.append(f"'{url}' returned HTTP {response.status}.")
            continue
        actual = f"sha256:{hashlib.sha256(response.body).hexdigest()}"
        if actual != record.sha256:
            outcomes.add("mismatch")
            notes.append(
                f"'{url}' returned a file with {actual}, which does not "
                f"match {record.sha256} on the card. Nothing was stored."
            )
            continue
        for store in lacking:
            store.put_bytes(
                response.body, level=card.classification, sha256=actual
            )
        restored.append(actual)
    for outcome in ("mismatch", "no-source", "retry"):
        if outcome in outcomes:
            return RestoreResult(card, outcome, notes, restored)
    return RestoreResult(card, "restored", notes, restored)


def fetch_status(status: int) -> str:
    """Return the ``fetch_status`` of a version for an HTTP error status."""
    if status == 401:
        return "login-required"
    if status in (403, 429):
        return "fetch-blocked"
    return "not-found"


def manual_reason(card: SourceCard, statuses: Sequence[int]) -> str:
    """Return the likely reason that ``card`` needs a manual download.

    ``statuses`` are the HTTP statuses of the failed PDF requests. A card
    with no open PDF at all and a DOI is behind a paywall.
    """
    if 401 in statuses:
        return "login-required"
    if any(s in (403, 429) for s in statuses):
        return "fetch-blocked"
    if not statuses and card.identifiers.get("doi"):
        return "paywall"
    return "not-found"


# queue and scan.


def suggested_name(card: SourceCard, version: Version | None = None) -> str:
    """Return the file name that scan matches to ``card`` or ``version``."""
    if version is not None:
        return f"{card.short}@{version.label}.pdf"
    return f"{card.short}.pdf"


def blocked_versions(card: SourceCard) -> list[Version]:
    """Return the refused versions of a card that has another stored version.

    An example is a publisher PDF that returned HTTP 403 when fetch stored
    the preprint instead. A person can still get the refused version.
    """
    if card.status == "rejected" or not any(v.files for v in card.versions):
        return []
    return [v for v in card.versions if v.fetch_status and not v.files]


@dataclass
class ScanResult:
    """The outcome of scanning one file."""

    path: Path
    outcome: str  # "stored", "unmatched", "ambiguous", or "not-pdf"
    card: SourceCard | None = None
    candidates: list[str] = field(default_factory=list)
    stored: PutResult | None = None


def match_file(
    path: Path, data: bytes, cards: Sequence[SourceCard]
) -> tuple[SourceCard | None, Version | None, list[str]]:
    """Match a PDF to a card by file name, then by first-page title.

    Returns the card, the version named in the file name if any, and the
    IDs of every matching card. Nothing is guessed: no match or more than
    one match returns no card.
    """
    stem = path.stem.lower()
    short, _, label = stem.partition("@")
    by_name = [c for c in cards if c.short == short]
    if by_name:
        card = by_name[0]
        return card, card.version(label) if label else None, [card.id]
    texts = [normalize_title(t) for t in title_candidates(data)]
    matches = []
    for card in cards:
        title = normalize_title(card.title)
        if len(title) < MIN_TITLE_CHARS:
            continue
        if any(t == title or title in t[:FIRST_PAGE_CHARS] for t in texts):
            matches.append(card)
    ids = [c.id for c in matches]
    return (matches[0] if len(matches) == 1 else None), None, ids


def scan_file(
    path: Path,
    cards: Sequence[SourceCard],
    router: StoreRouter,
    *,
    now: datetime,
    save: Callable[[SourceCard], object],
) -> ScanResult:
    """Store one dropped PDF on its card, or report why it is not matched."""
    if path.stat().st_size > MAX_BYTES:
        return ScanResult(path, "not-pdf")
    data = path.read_bytes()
    if not is_pdf(data):
        return ScanResult(path, "not-pdf")
    card, version, ids = match_file(path, data, cards)
    if card is None:
        return ScanResult(path, "ambiguous" if ids else "unmatched", None, ids)
    if version is None:
        ordered = card.versions_by_priority()
        version = next((v for v in ordered if not v.files), None) or (
            ordered[0] if ordered else None
        )
    if version is None:
        version = Version(f"v:{card.short}@manual", "other", "manual")
        card.versions.append(version)
    stores = router.for_level(card.classification)
    results = put_everywhere(stores, data, card.classification)
    attach_file(card, version, results[0], source=f"scan:{path.name}", now=now)
    save(card)
    return ScanResult(path, "stored", card, ids, results[0])
