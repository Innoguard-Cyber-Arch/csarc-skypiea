"""Commands that collect sources: search, intake, fetch, queue, and scan."""

import argparse
from pathlib import Path

from csarc_skypiea.cards import CardRepository, SourceCard
from csarc_skypiea.collect import (
    Sources,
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
from csarc_skypiea.net import NetworkError
from csarc_skypiea.sources import SourceError
from csarc_skypiea.store import ClassificationError

DEFAULT_TLP = "TLP:RED"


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


# queue.


def run_queue(ctx: Context, args: argparse.Namespace) -> int:
    """List cards that need a manual download, with file names for scan."""
    del args
    cards = CardRepository(ctx.notes).load_all()
    waiting = [c for c in cards if c.status == "manual-download"]
    if not waiting:
        ctx.out("NOTICE: No card needs a manual download.")
        return 0
    for card in waiting:
        link = card.landing_url() or "-"
        # message-pattern: allow X5 one row of the queue
        ctx.out(f"{card.id}  {suggested_name(card)}  {link}  {card.title}")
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
QUEUE = Command(
    "queue",
    "list sources that need a manual download",
    lambda p: None,
    run_queue,
)
SCAN = Command(
    "scan", "store dropped PDFs on their cards", configure_scan, run_scan
)
