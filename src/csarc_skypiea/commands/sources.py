"""Commands that collect sources: search, intake, fetch, queue, and scan."""

import argparse
from collections.abc import Sequence
from pathlib import Path

from csarc_skypiea.cards import (
    FETCH_STATUSES,
    MANUAL_REASONS,
    CardRepository,
    SourceCard,
    Version,
)
from csarc_skypiea.collect import (
    Sources,
    blocked_versions,
    fetch_card,
    intake_record,
    lookup,
    scan_file,
    suggested_name,
    utc_now,
)
from csarc_skypiea.commands.base import Command, Context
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


def _intake(
    ctx: Context, identifiers: list[Identifier], args: argparse.Namespace
) -> int:
    level = _level(ctx, args.level)
    repository = CardRepository(ctx.notes)
    cards = repository.load_all()
    sources = Sources.over(ctx.http)
    failures = 0
    for identifier in identifiers:
        try:
            record = lookup(sources, identifier)
        except (SourceError, NetworkError) as error:
            ctx.err(f"ERROR: {error}")
            failures += 1
            continue
        result = intake_record(
            repository, cards, record, level=level, tlp=args.tlp, now=utc_now()
        )
        if result.created:
            ctx.out(f"OK: Added card '{result.card.id}': {result.card.title}.")
        else:
            ctx.out(
                f"NOTICE: Card '{result.card.id}' already has this identifier; "
                "no new card was added."
            )
        for other in result.possible_duplicates:
            ctx.err(
                f"WARNING: Card '{result.card.id}' may duplicate '{other}': "
                "the titles are equal but no identifier is shared. Review "
                "both cards."
            )
    return 1 if failures else 0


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


def run_fetch(ctx: Context, args: argparse.Namespace) -> int:
    """Download open PDFs; mark cards without one for manual download."""
    repository = CardRepository(ctx.notes)
    targets = _select(repository.load_all(), args.cards)
    if not targets:
        ctx.out("NOTICE: No candidate cards to fetch.")
        return 0
    stores = ctx.primary_stores()
    retry = 0
    for card in targets:
        result = fetch_card(card, ctx.http, stores, now=utc_now())
        if result.outcome == "retry":
            retry += 1
            ctx.err(
                f"WARNING: Card '{card.id}' was not fetched: a request "
                "failed. Run 'csarc-skypiea fetch' again later."
            )
            for note in result.notes:
                # message-pattern: allow X5 one line of the fetch report
                ctx.err(f"  {note}")
            continue
        repository.save(card)
        if result.stored is not None:
            ctx.out(f"OK: Stored '{result.stored.address}' for '{card.id}'.")
        else:
            ctx.out(
                f"NOTICE: Card '{card.id}' needs a manual download: no open "
                "PDF was found."
            )
        for note in result.notes:
            # message-pattern: allow X5 one line of the fetch report
            ctx.out(f"  {note}")
    return 1 if retry else 0


# queue and mark-manual.


def configure_queue(parser: argparse.ArgumentParser) -> None:
    """Add the queue arguments."""
    parser.add_argument(
        "--markdown",
        type=Path,
        metavar="FILE",
        help="also write the list as Markdown to FILE",
    )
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
        if island.status == "archived":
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


def run_queue(ctx: Context, args: argparse.Namespace) -> int:
    """List cards that need a manual download, grouped by reason.

    Versions that fetch could not get, on cards with another stored
    version, follow in their own group.
    """
    cards = _queue_cards(ctx, args)
    groups = _groups(cards)
    blocked = _blocked(cards)
    if not groups and not blocked:
        ctx.out("NOTICE: No card needs a manual download.")
        return 0
    # message-pattern: allow-begin X5 the grouped queue report
    for reason, members in groups:
        ctx.out(f"[{reason}] {_describe(reason)}")
        for card in members:
            link = card.landing_url() or "-"
            ctx.out(
                f"  {card.id}  {suggested_name(card)}  {link}  {card.title}"
            )
            if card.manual_note:
                ctx.out(f"    note: {card.manual_note}")
    if blocked:
        ctx.out(f"[blocked-version] {BLOCKED_HEADING}")
    for card, version in blocked:
        link = card.landing_url() or "-"
        name = suggested_name(card, version)
        ctx.out(f"  {version.id}  {name}  {link}  {card.title}")
        status = version.fetch_status or ""
        ctx.out(f"    fetch_status: {status}: {FETCH_STATUSES[status]}")
    # message-pattern: allow-end
    if args.markdown is not None:
        text = queue_markdown(groups, blocked)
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


def run_scan(ctx: Context, args: argparse.Namespace) -> int:
    """Match dropped PDFs to cards; list every file that does not match."""
    folder: Path = args.folder
    if not folder.is_dir():
        raise SourceError(
            f"Folder '{folder}' was not found: scan needs a folder. Pass the "
            "folder that holds the PDF files."
        )
    repository = CardRepository(ctx.notes)
    cards = repository.load_all()
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".pdf")
    if not files:
        ctx.out(f"NOTICE: Folder '{folder}' has no PDF files.")
        return 0
    stores = ctx.primary_stores()
    left = 0
    for path in files:
        result = scan_file(
            path, cards, stores, now=utc_now(), save=repository.save
        )
        if result.outcome == "stored" and result.card and result.stored:
            ctx.out(
                f"OK: Stored '{path.name}' as '{result.stored.address}' "
                f"for '{result.card.id}'."
            )
            continue
        left += 1
        if result.outcome == "not-pdf":
            reason = "it is not a PDF file"
        elif result.outcome == "ambiguous":
            reason = "it matches " + ", ".join(
                f"'{c}'" for c in result.candidates
            )
        else:
            reason = "no card has its file name or first-page title"
        ctx.err(
            f"WARNING: File '{path.name}' was not stored: {reason}. Rename it "
            "to a name from 'csarc-skypiea queue'."
        )
    return 1 if left else 0


SEARCH = Command(
    "search", "search arXiv for candidate sources", configure_search, run_search
)
INTAKE = Command(
    "intake",
    "add cards from DOIs, arXiv IDs, or URLs",
    configure_intake,
    run_intake,
)
FETCH = Command(
    "fetch", "download open PDFs into the store", configure_fetch, run_fetch
)
MARK_MANUAL = Command(
    "mark-manual",
    "put a card on the manual-download list with a reason",
    configure_mark_manual,
    run_mark_manual,
)
QUEUE = Command(
    "queue",
    "list sources that need a manual download, grouped by reason",
    configure_queue,
    run_queue,
)
SCAN = Command(
    "scan", "store dropped PDFs on their cards", configure_scan, run_scan
)
