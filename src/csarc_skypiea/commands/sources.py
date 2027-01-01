"""Commands that collect sources: search, intake, fetch, queue, and scan."""

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from csarc_skypiea.cards import (
    DISTRIBUTIONS,
    FETCH_STATUSES,
    MANUAL_REASONS,
    NEEDS_BASIS,
    CardRepository,
    DistributionBasis,
    SourceCard,
    Version,
)
from csarc_skypiea.collect import (
    Sources,
    blocked_versions,
    fetch_card,
    intake_record,
    lookup,
    missing_files,
    restore_card,
    scan_file,
    suggested_name,
    utc_now,
)
from csarc_skypiea.commands.base import (
    JSON_HELP,
    Command,
    Context,
    add_json_option,
    always,
    common_options,
)
from csarc_skypiea.config import TLP_LABELS
from csarc_skypiea.identifiers import (
    Identifier,
    IdentifierError,
    parse_identifier,
)
from csarc_skypiea.islands import IslandRepository, island_cards, visible_cards
from csarc_skypiea.net import NetworkError
from csarc_skypiea.sources import SourceError
from csarc_skypiea.store import ClassificationError

DEFAULT_TLP = "TLP:RED"
UNSPECIFIED = "unspecified"
BLOCKED_HEADING = "another version is stored; fetch could not get these"


def _add_label_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--level",
        help="classification level of new cards; default: the highest level",
    )
    parser.add_argument(
        "--tlp",
        choices=TLP_LABELS,
        default=DEFAULT_TLP,
        help=f"TLP label of new cards; default: {DEFAULT_TLP}",
    )


def _level(ctx: Context, requested: str | None) -> str:
    levels = ctx.workspace.classification
    if requested is None:
        return levels[-1]
    if requested not in levels:
        known = ", ".join(f"'{lv}'" for lv in levels)
        raise ClassificationError(
            f"Level '{requested}' is unknown: the workspace levels are "
            f"{known}. Use one of these levels."
        )
    return requested


@dataclass(frozen=True)
class IntakeItem:
    """The outcome of one identifier given to ``intake``.

    Attributes:
        input: The identifier, as ``<scheme>:<value>``.
        id: The card ID, or ``None`` when the lookup failed.
        title: The card title, or ``None`` when the lookup failed.
        created: Whether a new card was added.
        possible_duplicates: Cards with an equal title but no shared
            identifier.
        error: Why the lookup failed, or ``None``.
    """

    input: str
    id: str | None
    title: str | None
    created: bool
    possible_duplicates: list[str]
    error: str | None


@dataclass(frozen=True)
class IntakeReport:
    """The outcome of ``intake``, one item per identifier, in order."""

    cards: list[IntakeItem]


def intake(
    ctx: Context,
    identifiers: list[Identifier],
    level: str | None,
    tlp: str,
    report: Callable[[IntakeItem], None] | None = None,
) -> IntakeReport:
    """Add or update one card per identifier.

    ``report`` gets each item as soon as it is done. A failed lookup is
    an item with an ``error``; the other identifiers still run.
    """
    chosen = _level(ctx, level)
    repository = CardRepository(ctx.notes)
    cards = repository.load_all()
    sources = Sources.over(ctx.http)
    items = []
    for identifier in identifiers:
        name = f"{identifier.kind}:{identifier.value}{identifier.version or ''}"
        try:
            record = lookup(sources, identifier)
        except (SourceError, NetworkError) as error:
            item = IntakeItem(name, None, None, False, [], str(error))
        else:
            result = intake_record(
                repository, cards, record, level=chosen, tlp=tlp, now=utc_now()
            )
            item = IntakeItem(
                name,
                result.card.id,
                result.card.title,
                result.created,
                list(result.possible_duplicates),
                None,
            )
        items.append(item)
        if report is not None:
            report(item)
    return IntakeReport(items)


def _say_intake(ctx: Context, item: IntakeItem) -> None:
    if item.error is not None:
        ctx.err(f"ERROR: {item.error}")
        return
    if item.created:
        ctx.out(f"OK: Added card '{item.id}': {item.title}.")
    else:
        ctx.out(
            f"NOTICE: Card '{item.id}' already has this identifier; "
            "no new card was added."
        )
    for other in item.possible_duplicates:
        ctx.err(
            f"WARNING: Card '{item.id}' may duplicate '{other}': "
            "the titles are equal but no identifier is shared. Review "
            "both cards."
        )


def _intake(
    ctx: Context, identifiers: list[Identifier], args: argparse.Namespace
) -> int:
    if getattr(args, "json", False):
        result = intake(ctx, identifiers, args.level, args.tlp)
        ctx.json(result)
    else:
        result = intake(
            ctx, identifiers, args.level, args.tlp, partial(_say_intake, ctx)
        )
    return 1 if any(item.error for item in result.cards) else 0


# search.


def configure_search(parser: argparse.ArgumentParser) -> None:
    """Add the search arguments."""
    parser.add_argument("query", nargs="+", help="words to search for")
    parser.add_argument(
        "--limit", type=int, default=10, help="most results; default: 10"
    )
    parser.add_argument(
        "--add", action="store_true", help="add a candidate card per result"
    )
    _add_label_options(parser)


def run_search(ctx: Context, args: argparse.Namespace) -> int:
    """List arXiv results; with --add, add them as candidate cards."""
    records = Sources.over(ctx.http).arxiv.search(
        " ".join(args.query), args.limit
    )
    if not records:
        ctx.out("NOTICE: arXiv returned no results.")
        return 0
    for record in records:
        year = record.year or "----"
        # message-pattern: allow X5 one row of the result list
        ctx.out(f"arXiv:{record.identifiers['arxiv']}  {year}  {record.title}")
    if not args.add:
        return 0
    found = [Identifier("arxiv", r.identifiers["arxiv"]) for r in records]
    return _intake(ctx, found, args)


# intake.


def configure_intake(parser: argparse.ArgumentParser) -> None:
    """Add the intake arguments."""
    parser.add_argument(
        "inputs", nargs="+", metavar="ID", help="DOI, arXiv ID, or URL"
    )
    _add_label_options(parser)
    add_json_option(parser)


def run_intake(ctx: Context, args: argparse.Namespace) -> int:
    """Add or update one card per input."""
    parsed = []
    for text in args.inputs:
        try:
            parsed.append(parse_identifier(text))
        except IdentifierError as error:
            ctx.err(f"ERROR: {error}")
            return 1
    return _intake(ctx, parsed, args)


# fetch.


def configure_fetch(parser: argparse.ArgumentParser) -> None:
    """Add the fetch arguments."""
    parser.add_argument(
        "cards",
        nargs="*",
        metavar="WORK_ID",
        help="cards to fetch; default: every candidate card",
    )
    parser.add_argument(
        "--accept-new-hash",
        action="store_true",
        help="accept a file whose sha256 differs from the card, and note "
        "the old hash on the card",
    )
    parser.add_argument(
        "--missing",
        action="store_true",
        help="restore store files that downloaded cards record but the "
        "local store lacks",
    )
    parser.add_argument(
        "--allow-internal-network",
        dest="public_only",
        action="store_false",
        help="also download from loopback, private and other internal "
        "addresses, or through a proxy on one",
    )
    parser.set_defaults(public_only=True)
    add_json_option(parser)


def _select(cards: list[SourceCard], wanted: list[str]) -> list[SourceCard]:
    if not wanted:
        return [c for c in cards if c.status == "candidate"]
    by_id = {c.id: c for c in cards} | {c.short: c for c in cards}
    missing = [w for w in wanted if w not in by_id]
    if missing:
        names = ", ".join(f"'{m}'" for m in missing)
        raise SourceError(
            f"Cards {names} were not found: no card in 'sources/' has these "
            "IDs. Run 'csarc-skypiea queue' or check the IDs."
        )
    return [by_id[w] for w in wanted]


@dataclass(frozen=True)
class FetchItem:
    """The outcome of fetching one card.

    Attributes:
        id: The card ID.
        outcome: ``downloaded``, ``manual-download``, ``retry``, or
            ``hash-changed``. A ``retry`` or ``hash-changed`` card was
            not saved; run ``fetch`` again later, or with
            ``--accept-new-hash``.
        address: The ``sha256:<hex>`` address of the stored PDF, or
            ``None``.
        notes: What each attempt found.
        old_addresses: The recorded addresses of a ``hash-changed`` file.
        new_address: The address of the file that differs, or ``None``.
    """

    id: str
    outcome: str
    address: str | None
    notes: list[str]
    old_addresses: list[str]
    new_address: str | None


@dataclass(frozen=True)
class FetchReport:
    """The outcome of ``fetch``, one item per card, in order."""

    cards: list[FetchItem]


def fetch(
    ctx: Context,
    wanted: list[str],
    report: Callable[[FetchItem], None] | None = None,
    *,
    accept_new_hash: bool = False,
) -> FetchReport:
    """Download open PDFs; mark cards without one for manual download.

    Without ``wanted``, every candidate card is fetched. ``report`` gets
    each item as soon as it is done.
    """
    repository = CardRepository(ctx.notes)
    targets = _select(repository.load_all(), wanted)
    if not targets:
        return FetchReport([])
    router = ctx.router()
    items = []
    for card in targets:
        result = fetch_card(
            card,
            ctx.http,
            router,
            now=utc_now(),
            accept_new_hash=accept_new_hash,
        )
        if result.outcome not in ("retry", "hash-changed"):
            repository.save(card)
        address = None if result.stored is None else result.stored.address
        item = FetchItem(
            card.id,
            result.outcome,
            address,
            list(result.notes),
            list(result.old_addresses),
            result.new_address,
        )
        items.append(item)
        if report is not None:
            report(item)
    return FetchReport(items)


def _say_fetch(ctx: Context, item: FetchItem) -> None:
    if item.outcome == "hash-changed":
        ctx.err(
            f"ERROR: Card '{item.id}' was not changed: the downloaded file "
            "has another sha256 than the card records."
        )
        for note in item.notes:
            # message-pattern: allow X5 one line of the fetch report
            ctx.err(f"  {note}")
        return
    if item.outcome == "retry":
        ctx.err(
            f"WARNING: Card '{item.id}' was not fetched: a request "
            "failed. Run 'csarc-skypiea fetch' again later."
        )
        for note in item.notes:
            # message-pattern: allow X5 one line of the fetch report
            ctx.err(f"  {note}")
        return
    if item.address is not None:
        ctx.out(f"OK: Stored '{item.address}' for '{item.id}'.")
    else:
        ctx.out(
            f"NOTICE: Card '{item.id}' needs a manual download: no open "
            "PDF was found."
        )
    for note in item.notes:
        # message-pattern: allow X5 one line of the fetch report
        ctx.out(f"  {note}")


@dataclass(frozen=True)
class RestoreItem:
    """The outcome of restoring the missing files of one card.

    Attributes:
        id: The card ID.
        outcome: ``restored``, ``mismatch``, ``no-source``, or ``retry``.
        restored: The ``sha256:<hex>`` addresses written to the store.
        notes: Why a file was not restored.
    """

    id: str
    outcome: str
    restored: list[str]
    notes: list[str]


@dataclass(frozen=True)
class RestoreReport:
    """The outcome of ``fetch --missing``, one item per card with a gap."""

    cards: list[RestoreItem]


def restore(
    ctx: Context,
    wanted: list[str],
    report: Callable[[RestoreItem], None] | None = None,
) -> RestoreReport:
    """Restore store files that downloaded cards record but a store lacks.

    Without ``wanted``, every downloaded card is checked. Cards with no
    missing file are left out of the report. ``report`` gets each item as
    soon as it is done.
    """
    cards = CardRepository(ctx.notes).load_all()
    if wanted:
        targets = _select(cards, wanted)
    else:
        targets = [c for c in cards if c.status == "downloaded"]
    router = ctx.router()
    items = []
    for card in targets:
        pending = missing_files(card, router)
        if not pending:
            continue
        result = restore_card(card, pending, ctx.http)
        item = RestoreItem(
            card.id, result.outcome, result.restored, result.notes
        )
        items.append(item)
        if report is not None:
            report(item)
    return RestoreReport(items)


def _say_restore(ctx: Context, item: RestoreItem) -> None:
    for address in item.restored:
        ctx.out(f"OK: Restored '{address}' for '{item.id}'.")
    if item.outcome == "restored":
        return
    ctx.err(
        f"WARNING: Card '{item.id}' was not fully restored "
        f"({item.outcome}). Check the notes below."
    )
    for note in item.notes:
        # message-pattern: allow X5 one line of the restore report
        ctx.err(f"  {note}")


def _run_restore(ctx: Context, args: argparse.Namespace) -> int:
    if args.json:
        result = restore(ctx, args.cards)
        ctx.json(result)
    else:
        result = restore(ctx, args.cards, partial(_say_restore, ctx))
        if not result.cards:
            ctx.out("NOTICE: No missing store files to restore.")
    return 1 if any(i.outcome != "restored" for i in result.cards) else 0


def run_fetch(ctx: Context, args: argparse.Namespace) -> int:
    """Download open PDFs; mark cards without one for manual download."""
    if args.missing:
        return _run_restore(ctx, args)
    accept = args.accept_new_hash
    if args.json:
        result = fetch(ctx, args.cards, accept_new_hash=accept)
        ctx.json(result)
    else:
        result = fetch(
            ctx,
            args.cards,
            partial(_say_fetch, ctx),
            accept_new_hash=accept,
        )
        if not result.cards:
            ctx.out("NOTICE: No candidate cards to fetch.")
    failed = ("retry", "hash-changed")
    return 1 if any(item.outcome in failed for item in result.cards) else 0


# queue and mark-manual.


def configure_queue(parser: argparse.ArgumentParser) -> None:
    """Add the queue arguments."""
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--markdown",
        type=Path,
        metavar="FILE",
        help="also write the list as Markdown to FILE",
    )
    output.add_argument("--json", action="store_true", help=JSON_HELP)
    parser.add_argument(
        "--island",
        metavar="CODE",
        help="list only the source cards of this research island",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="also list cards that are only on archived islands",
    )


def _queue_cards(ctx: Context, args: argparse.Namespace) -> list[SourceCard]:
    """Return the cards for the queue: one island, or all but archived."""
    cards = CardRepository(ctx.notes).load_all()
    islands = IslandRepository(ctx.notes)
    if args.island is not None:
        island = islands.load(args.island)
        if island.status == "archived" and not args.json:
            ctx.out(f"NOTICE: Island '{island.code}' is archived.")
        return island_cards(cards, island)
    valid, _ = islands.load_valid()
    return visible_cards(cards, valid, include_archived=args.all)


def _groups(cards: list[SourceCard]) -> list[tuple[str, list[SourceCard]]]:
    order = [*MANUAL_REASONS, None]
    waiting = [c for c in cards if c.status == "manual-download"]
    groups = []
    for reason in order:
        members = [c for c in waiting if c.manual_reason == reason]
        if members:
            groups.append((reason or UNSPECIFIED, members))
    return groups


def _blocked(cards: list[SourceCard]) -> list[tuple[SourceCard, Version]]:
    return [(c, v) for c in cards for v in blocked_versions(c)]


def _describe(reason: str) -> str:
    return MANUAL_REASONS.get(reason, "no reason recorded")


def queue_markdown(
    groups: list[tuple[str, list[SourceCard]]],
    blocked: Sequence[tuple[SourceCard, Version]] = (),
) -> str:
    """Return the manual-download list as Markdown, grouped by reason."""

    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", " ")

    lines = ["## Manual downloads", ""]
    for reason, members in groups:
        lines += [
            f"### `{reason}`: {_describe(reason)} ({len(members)})",
            "",
            "| Card | File name | Link | Title | Note |",
            "| --- | --- | --- | --- | --- |",
        ]
        for card in members:
            link = card.landing_url()
            lines.append(
                f"| `{card.id}` | `{suggested_name(card)}` | "
                f"{f'<{link}>' if link else '-'} | {cell(card.title)} | "
                f"{cell(card.manual_note or '-')} |"
            )
        lines.append("")
    if blocked:
        lines += [
            f"### `blocked-version`: {BLOCKED_HEADING} ({len(blocked)})",
            "",
            "| Version | File name | Link | Title | Fetch status |",
            "| --- | --- | --- | --- | --- |",
        ]
        for card, version in blocked:
            link = card.landing_url()
            lines.append(
                f"| `{version.id}` | `{suggested_name(card, version)}` | "
                f"{f'<{link}>' if link else '-'} | {cell(card.title)} | "
                f"`{version.fetch_status}` |"
            )
        lines.append("")
    return "\n".join(lines)


@dataclass(frozen=True)
class QueueCard:
    """One card that needs a manual download.

    Attributes:
        id: The work ID.
        file_name: The file name that ``scan`` matches to the card.
        link: A page where a person can find the work, or None.
        title: The title of the work.
        note: The ``manual_note`` of the card, or None.
    """

    id: str
    file_name: str
    link: str | None
    title: str
    note: str | None


@dataclass(frozen=True)
class QueueGroup:
    """The cards that wait for the same reason, sorted by ID."""

    reason: str
    description: str
    cards: list[QueueCard]


@dataclass(frozen=True)
class BlockedVersion:
    """A version that fetch could not get, on a card with another file.

    Attributes:
        id: The version ID.
        file_name: The file name that ``scan`` matches to the version.
        link: A page where a person can find the work, or None.
        title: The title of the work.
        fetch_status: Why fetch could not get the version.
        description: What ``fetch_status`` means.
    """

    id: str
    file_name: str
    link: str | None
    title: str
    fetch_status: str
    description: str


@dataclass(frozen=True)
class ManualQueue:
    """The manual-download list.

    Attributes:
        groups: The waiting cards, grouped by reason in the order of the
            text output: the known reasons first, ``unspecified`` last.
        blocked: The blocked versions, sorted by card ID.
    """

    groups: list[QueueGroup]
    blocked: list[BlockedVersion]


def manual_queue(cards: Sequence[SourceCard]) -> ManualQueue:
    """Return the cards that need a manual download, grouped by reason.

    Versions that fetch could not get, on cards with another stored
    version, are listed apart in ``blocked``.
    """
    ordered = sorted(cards, key=lambda c: c.id)
    groups = [
        QueueGroup(
            reason=reason,
            description=_describe(reason),
            cards=[
                QueueCard(
                    id=card.id,
                    file_name=suggested_name(card),
                    link=card.landing_url(),
                    title=card.title,
                    note=card.manual_note or None,
                )
                for card in members
            ],
        )
        for reason, members in _groups(ordered)
    ]
    blocked = []
    for card, version in _blocked(ordered):
        status = version.fetch_status or ""
        blocked.append(
            BlockedVersion(
                id=version.id,
                file_name=suggested_name(card, version),
                link=card.landing_url(),
                title=card.title,
                fetch_status=status,
                description=FETCH_STATUSES[status],
            )
        )
    return ManualQueue(groups=groups, blocked=blocked)


def run_queue(ctx: Context, args: argparse.Namespace) -> int:
    """List cards that need a manual download, grouped by reason.

    Versions that fetch could not get, on cards with another stored
    version, follow in their own group.
    """
    cards = _queue_cards(ctx, args)
    result = manual_queue(cards)
    if args.json:
        ctx.json(result)
        return 0
    if not result.groups and not result.blocked:
        ctx.out("NOTICE: No card needs a manual download.")
        return 0
    # message-pattern: allow-begin X5 the grouped queue report
    for group in result.groups:
        ctx.out(f"[{group.reason}] {group.description}")
        for card in group.cards:
            link = card.link or "-"
            ctx.out(f"  {card.id}  {card.file_name}  {link}  {card.title}")
            if card.note:
                ctx.out(f"    note: {card.note}")
    if result.blocked:
        ctx.out(f"[blocked-version] {BLOCKED_HEADING}")
    for version in result.blocked:
        link = version.link or "-"
        ctx.out(f"  {version.id}  {version.file_name}  {link}  {version.title}")
        ctx.out(
            f"    fetch_status: {version.fetch_status}: {version.description}"
        )
    # message-pattern: allow-end
    if args.markdown is not None:
        text = queue_markdown(_groups(cards), _blocked(cards))
        args.markdown.write_text(text, encoding="utf-8")
        ctx.out(f"OK: Wrote the Markdown list to '{args.markdown}'.")
    return 0


def configure_mark_manual(parser: argparse.ArgumentParser) -> None:
    """Add the mark-manual arguments."""
    parser.add_argument("card", metavar="WORK_ID", help="card to mark")
    parser.add_argument(
        "--reason",
        choices=tuple(MANUAL_REASONS),
        help="why a person must download the file",
    )
    parser.add_argument("--note", help="free text, for example who tried")


def run_mark_manual(ctx: Context, args: argparse.Namespace) -> int:
    """Put a card on the manual-download list with a reason."""
    repository = CardRepository(ctx.notes)
    (card,) = _select(repository.load_all(), [args.card])
    if card.status not in ("candidate", "manual-download"):
        raise SourceError(
            f"Card '{card.id}' was not marked: its status is '{card.status}'. "
            "Mark only 'candidate' or 'manual-download' cards."
        )
    card.status = "manual-download"
    if args.reason is not None:
        card.manual_reason = args.reason
    if args.note is not None:
        card.manual_note = args.note
    repository.save(card)
    reason = card.manual_reason or UNSPECIFIED
    ctx.out(f"OK: Marked '{card.id}' for manual download ({reason}).")
    return 0


# scan.


def configure_scan(parser: argparse.ArgumentParser) -> None:
    """Add the scan arguments."""
    parser.add_argument("folder", type=Path, help="folder with dropped PDFs")
    add_json_option(parser)


@dataclass(frozen=True)
class ScanItem:
    """The outcome of one PDF file that ``scan`` found.

    Attributes:
        file: The file name, without its folder.
        outcome: ``stored``, ``unmatched``, ``ambiguous``, or ``not-pdf``.
        card: The card the file was stored on, or ``None``.
        address: The ``sha256:<hex>`` address of the stored file, or
            ``None``.
        candidates: The cards an ``ambiguous`` file matches.
    """

    file: str
    outcome: str
    card: str | None
    address: str | None
    candidates: list[str]


@dataclass(frozen=True)
class ScanReport:
    """The outcome of ``scan``, one item per PDF file, by file name."""

    files: list[ScanItem]


def scan(
    ctx: Context,
    folder: Path,
    report: Callable[[ScanItem], None] | None = None,
) -> ScanReport:
    """Match dropped PDFs to cards and store each match.

    ``report`` gets each item as soon as it is done.

    Raises:
        SourceError: ``folder`` is not a folder.
    """
    if not folder.is_dir():
        raise SourceError(
            f"Folder '{folder}' was not found: scan needs a folder. Pass the "
            "folder that holds the PDF files."
        )
    repository = CardRepository(ctx.notes)
    cards = repository.load_all()
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".pdf")
    if not files:
        return ScanReport([])
    router = ctx.router()
    items = []
    for path in files:
        result = scan_file(
            path, cards, router, now=utc_now(), save=repository.save
        )
        item = ScanItem(
            file=path.name,
            outcome=result.outcome,
            card=None if result.card is None else result.card.id,
            address=None if result.stored is None else result.stored.address,
            candidates=list(result.candidates),
        )
        items.append(item)
        if report is not None:
            report(item)
    return ScanReport(items)


def _say_scan(ctx: Context, item: ScanItem) -> None:
    if item.outcome == "stored":
        ctx.out(
            f"OK: Stored '{item.file}' as '{item.address}' for '{item.card}'."
        )
        return
    if item.outcome == "not-pdf":
        reason = "it is not a PDF file"
    elif item.outcome == "ambiguous":
        reason = "it matches " + ", ".join(f"'{c}'" for c in item.candidates)
    else:
        reason = "no card has its file name or first-page title"
    ctx.err(
        f"WARNING: File '{item.file}' was not stored: {reason}. Rename it "
        "to a name from 'csarc-skypiea queue'."
    )


def run_scan(ctx: Context, args: argparse.Namespace) -> int:
    """Match dropped PDFs to cards; list every file that does not match."""
    if args.json:
        result = scan(ctx, args.folder)
        ctx.json(result)
    else:
        result = scan(ctx, args.folder, partial(_say_scan, ctx))
        if not result.files:
            ctx.out(f"NOTICE: Folder '{args.folder}' has no PDF files.")
    return 1 if any(item.outcome != "stored" for item in result.files) else 0


SEARCH = Command(
    "search", "search arXiv for candidate sources", configure_search, run_search
)
INTAKE = Command(
    "intake",
    "add cards from DOIs, arXiv IDs, or URLs",
    configure_intake,
    run_intake,
    writes=always,
)
FETCH = Command(
    "fetch",
    "download open PDFs into the store",
    configure_fetch,
    run_fetch,
    writes=always,
)
MARK_MANUAL = Command(
    "mark-manual",
    "put a card on the manual-download list with a reason",
    configure_mark_manual,
    run_mark_manual,
    writes=always,
)
QUEUE = Command(
    "queue",
    "list sources that need a manual download, grouped by reason",
    configure_queue,
    run_queue,
)
SCAN = Command(
    "scan",
    "store dropped PDFs on their cards",
    configure_scan,
    run_scan,
    writes=always,
)


# source distribution.

AUDIT_FILE = "audit/distribution.jsonl"


@dataclass(frozen=True)
class DistributionItem:
    """The distribution of one version, as ``check`` reads it."""

    version: str
    distribution: str
    declared: bool
    basis: dict[str, str]


@dataclass(frozen=True)
class DistributionReport:
    """The distribution of every version of one card, or of one version."""

    card: str
    versions: list[DistributionItem]


def configure_source(parser: argparse.ArgumentParser) -> None:
    """Add the source arguments."""
    actions = parser.add_subparsers(dest="action", required=True)
    sub = actions.add_parser(
        "distribution",
        parents=[common_options()],
        help="read or set what the public layer may show of a version",
    )
    sub.add_argument("card", metavar="WORK_ID", help="card to read or change")
    sub.add_argument("--version", help="version label; needed with --set")
    sub.add_argument(
        "--set",
        dest="value",
        choices=DISTRIBUTIONS,
        help="set the value; without it the command only reads",
    )
    sub.add_argument("--license", help="license name; open-license needs it")
    sub.add_argument("--url", help="where the ground can be read")
    sub.add_argument("--date", help="judgement date, YYYY-MM-DD")
    sub.add_argument("--by", help="who judged it")
    add_json_option(sub)


def _item(version: Version) -> DistributionItem:
    basis = version.distribution_basis
    return DistributionItem(
        version.label,
        version.effective_distribution,
        version.distribution is not None,
        {}
        if basis is None
        else {
            key: value
            for key in ("license", "url", "date", "decided_by")
            if (value := getattr(basis, key))
        },
    )


def _append_audit(ctx: Context, entry: dict[str, object]) -> None:
    path = ctx.notes / AUDIT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def _set_distribution(
    ctx: Context,
    repository: CardRepository,
    card: SourceCard,
    version: Version,
    args: argparse.Namespace,
) -> None:
    value: str = args.value
    given = {
        "license": args.license,
        "url": args.url,
        "date": args.date or utc_now().strftime("%Y-%m-%d"),
        "decided_by": args.by,
    }
    basis = DistributionBasis(**{k: v for k, v in given.items() if v})
    if value in NEEDS_BASIS:
        if missing := basis.missing(value):
            flags = {
                "license": "--license",
                "url": "--url",
                "decided_by": "--by",
            }
            names = ", ".join(flags.get(key, "--" + key) for key in missing)
            raise SourceError(
                f"Version '{version.label}' of '{card.id}' was not changed: "
                f"'{value}' needs its ground. Pass {names}."
            )
    elif value in ("note-only", "none"):
        # A value that shows less needs no ground, and an old one is dropped.
        basis = DistributionBasis()
    before = _item(version)
    _append_audit(
        ctx,
        {
            "time": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "card": card.id,
            "version": version.label,
            "from": before.distribution,
            "to": value,
            "basis": {k: v for k, v in vars(basis).items() if v},
        },
    )
    version.distribution = value
    version.distribution_basis = basis if any(vars(basis).values()) else None
    repository.save(card)


def run_source(ctx: Context, args: argparse.Namespace) -> int:
    """Read the distribution of a card, or set it for one version."""
    repository = CardRepository(ctx.notes)
    (card,) = _select(repository.load_all(), [args.card])
    chosen = card.versions
    if args.version is not None:
        found = card.version(args.version)
        if found is None:
            labels = ", ".join(f"'{v.label}'" for v in card.versions)
            raise SourceError(
                f"Card '{card.id}' has no version '{args.version}': "
                f"its versions are {labels}. Use one of these labels."
            )
        chosen = [found]
    if args.value is not None:
        if args.version is None:
            raise SourceError(
                "No version was changed: '--set' acts on one version. "
                "Pass '--version' with a version label."
            )
        _set_distribution(ctx, repository, card, chosen[0], args)
    elif any((args.license, args.url, args.date, args.by)):
        raise SourceError(
            "Nothing was changed: the ground options need '--set'. "
            "Pass '--set' with a value."
        )
    report = DistributionReport(card.id, [_item(v) for v in chosen])
    if args.json:
        ctx.json(report)
        return 0
    for item in report.versions:
        note = "" if item.declared else " (default)"
        ctx.out(f"{card.id}@{item.version}: {item.distribution}{note}")
        for key, value in item.basis.items():
            ctx.out(f"  {key}: {value}")
    return 0


SOURCE = Command(
    "source",
    "read or set the distribution of a source version",
    configure_source,
    run_source,
    reads_mounted=lambda args: args.value is None,
    writes=lambda args: args.value is not None,
)
