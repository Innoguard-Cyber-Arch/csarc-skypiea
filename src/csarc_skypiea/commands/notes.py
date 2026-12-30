"""Commands that read the notes repository: check, inventory, extract."""

import argparse
from collections.abc import Sequence
from dataclasses import dataclass

from csarc_skypiea.cards import CardRepository, SourceCard
from csarc_skypiea.check import STORE_MODES, check
from csarc_skypiea.collect import blocked_versions
from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    always,
)
from csarc_skypiea.config import parse_levels
from csarc_skypiea.extract import extract_file
from csarc_skypiea.islands import Island, IslandRepository, island_cards
from csarc_skypiea.notes import Note, load_notes
from csarc_skypiea.sources import SourceError
from csarc_skypiea.store import ContentStore, StoreUnavailableError, open_store
from csarc_skypiea.topics import TopicsError, TopicTree, load_topics


def _readable_stores(ctx: Context) -> list[ContentStore]:
    stores = []
    for config in ctx.stores():
        try:
            stores.append(open_store(config, ctx.workspace))
        except StoreUnavailableError as error:
            ctx.err(f"WARNING: {error}")
    return stores


# check.


@dataclass(frozen=True)
class CheckResult:
    """The outcome of ``check``: errors fail it, warnings do not.

    Attributes:
        ok: Whether the check found no errors.
        cards: The number of valid source cards checked.
        notes: The number of notes checked.
        islands: The number of valid islands checked.
        errors: Each problem, in the order the text output lists them.
        warnings: Each warning, in the order the text output lists them.
        blocked: Each version fetch could not get, as
            ``<version ID>: <fetch status>``, from the local state file.
            This is information only; it never fails the check.
    """

    ok: bool
    cards: int
    notes: int
    islands: int
    errors: list[str]
    warnings: list[str]
    blocked: list[str]


def check_result(
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    levels: Sequence[str],
    stores: Sequence[ContentStore],
    *,
    store_mode: str = "error",
    problems: Sequence[str] = (),
    warn_uncited: bool = False,
    islands: Sequence[Island] = (),
    topics: TopicTree | None = None,
) -> CheckResult:
    """Check cards, notes, islands, citations, labels, and stored files.

    The arguments are those of :func:`csarc_skypiea.check.check`.
    """
    report = check(
        cards,
        notes,
        levels,
        stores,
        store_mode=store_mode,
        problems=problems,
        warn_uncited=warn_uncited,
        islands=islands,
        topics=topics,
    )
    return CheckResult(
        ok=report.ok,
        cards=len(cards),
        notes=len(notes),
        islands=len(islands),
        errors=list(report.errors),
        warnings=list(report.warnings),
        blocked=[
            f"{v.id}: {v.fetch_status}"
            for c in cards
            for v in blocked_versions(c)
        ],
    )


def configure_check(parser: argparse.ArgumentParser) -> None:
    """Add the check arguments."""
    parser.add_argument(
        "--warn-uncited",
        action="store_true",
        help="warn about each paragraph that has no citation; the exit "
        "status does not change",
    )
    parser.add_argument(
        "--store-check",
        choices=STORE_MODES,
        default="error",
        help="a file missing from every store is an 'error' (default), a "
        "'warn'ing, or not checked ('skip', for CI without store access)",
    )
    parser.add_argument(
        "--levels",
        type=_levels,
        metavar="LEVEL,...",
        help="the workspace levels, lowest first; the configuration file is "
        "not read (for CI); needs '--store-check skip'",
    )
    add_json_option(parser)


def _levels(text: str) -> tuple[str, ...]:
    try:
        return parse_levels(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def run_check(ctx: Context, args: argparse.Namespace) -> int:
    """Check cards, notes, citations, labels, and stored files."""
    if args.levels is not None and args.store_check != "skip":
        ctx.err(
            "ERROR: Option '--levels' needs '--store-check skip': without a "
            "configuration file no store is known. Add '--store-check skip'."
        )
        return 1
    cards, card_problems = CardRepository(ctx.notes).load_valid()
    notes, note_problems = load_notes(ctx.notes)
    islands, island_problems = IslandRepository(ctx.notes).load_valid()
    topics: TopicTree | None = None
    topic_problems: list[str] = []
    try:
        topics = load_topics(ctx.notes)
    except TopicsError as error:
        topic_problems = list(error.problems)
    stores = [] if args.store_check == "skip" else _readable_stores(ctx)
    result = check_result(
        cards,
        notes,
        ctx.workspace.classification,
        stores,
        store_mode=args.store_check,
        problems=[
            *card_problems,
            *note_problems,
            *island_problems,
            *topic_problems,
        ],
        warn_uncited=args.warn_uncited,
        islands=islands,
        topics=topics,
    )
    if args.json:
        ctx.json(result)
        return 0 if result.ok else 1
    for warning in result.warnings:
        ctx.err(f"WARNING: {warning}.")
    for blocked in result.blocked:
        ctx.out(f"NOTICE: Fetch could not get version {blocked}.")
    if result.ok:
        card_noun = "source card" if result.cards == 1 else "source cards"
        note_noun = "note" if result.notes == 1 else "notes"
        checked = f"{result.cards} {card_noun} and {result.notes} {note_noun}"
        if result.islands:
            island_noun = "island" if result.islands == 1 else "islands"
            checked = (
                f"{result.cards} {card_noun}, {result.notes} {note_noun}, "
                f"and {result.islands} {island_noun}"
            )
        ctx.out(f"OK: Checked {checked}.")
        return 0
    count = len(result.errors)
    noun = "problem" if count == 1 else "problems"
    ctx.err(
        f"ERROR: Check failed: {count} {noun} found. Fix each listed problem."
    )
    for problem in result.errors:
        # message-pattern: allow X5 one line of the check report
        ctx.err(f"  {problem}")
    return 1


# inventory.


@dataclass(frozen=True)
class InventoryRow:
    """One source as ``inventory`` shows it.

    Attributes:
        id: The work ID.
        status: The card status.
        classification: The classification level of the card.
        versions: The number of versions.
        files: The number of files over all versions.
        files_in_store: How many of the files are in a store, or None when
            the stores were not checked.
    """

    id: str
    status: str
    classification: str
    versions: int
    files: int
    files_in_store: int | None


@dataclass(frozen=True)
class Inventory:
    """Every source card, sorted by ID."""

    cards: list[InventoryRow]


def inventory(
    cards: Sequence[SourceCard], stores: Sequence[ContentStore] | None
) -> Inventory:
    """Return each card with status, level, versions, and stored files.

    Args:
        cards: The source cards.
        stores: The stores to look for files in, or None to not look.
    """
    rows = []
    for card in sorted(cards, key=lambda c: c.id):
        digests = [f.sha256 for v in card.versions for f in v.files]
        present = None
        if stores is not None:
            present = sum(any(s.has(d) for s in stores) for d in digests)
        rows.append(
            InventoryRow(
                id=card.id,
                status=card.status,
                classification=card.classification,
                versions=len(card.versions),
                files=len(digests),
                files_in_store=present,
            )
        )
    return Inventory(cards=rows)


def configure_inventory(parser: argparse.ArgumentParser) -> None:
    """Add the inventory arguments."""
    parser.add_argument(
        "--skip-store",
        action="store_true",
        help="do not look for files in the stores",
    )
    parser.add_argument(
        "--island",
        metavar="CODE",
        help="list only the source cards of this research island",
    )
    add_json_option(parser)


def run_inventory(ctx: Context, args: argparse.Namespace) -> int:
    """List each source with status, level, versions, and stored files."""
    cards = CardRepository(ctx.notes).load_all()
    if args.island is not None:
        island = IslandRepository(ctx.notes).load(args.island)
        cards = island_cards(cards, island)
    stores = None if args.skip_store else _readable_stores(ctx)
    result = inventory(cards, stores)
    if args.json:
        ctx.json(result)
        return 0
    if not result.cards:
        ctx.out("NOTICE: No source cards found.")
        return 0
    for row in result.cards:
        if row.files_in_store is None:
            files = f"files {row.files} not checked"
        else:
            files = f"files {row.files_in_store}/{row.files} in store"
        # message-pattern: allow X5 one row of the inventory
        ctx.out(
            f"{row.id}  {row.status}  {row.classification}  "
            f"versions {row.versions}  {files}"
        )
    return 0


# extract.


def configure_extract(parser: argparse.ArgumentParser) -> None:
    """Add the extract arguments."""
    parser.add_argument(
        "cards",
        nargs="*",
        metavar="WORK_ID",
        help="cards to extract; default: every card with files",
    )


def _targets(cards: list[SourceCard], wanted: list[str]) -> list[SourceCard]:
    if not wanted:
        return [c for c in cards if any(v.files for v in c.versions)]
    by_id = {c.id: c for c in cards} | {c.short: c for c in cards}
    missing = [w for w in wanted if w not in by_id]
    if missing:
        names = ", ".join(f"'{m}'" for m in missing)
        raise SourceError(
            f"Cards {names} were not found: no card in 'sources/' has these "
            "IDs. Run 'csarc-skypiea inventory' or check the IDs."
        )
    return [by_id[w] for w in wanted]


def run_extract(ctx: Context, args: argparse.Namespace) -> int:
    """Extract the full text of each stored PDF, one file per page."""
    cards = _targets(CardRepository(ctx.notes).load_all(), args.cards)
    router = ctx.router()
    done = 0
    for card in cards:
        for version in card.versions:
            for record in version.files:
                result = extract_file(
                    record.sha256,
                    router.for_level(card.classification),
                    level=card.classification,
                )
                done += 1
                if result.created:
                    ctx.out(
                        f"OK: Extracted {result.pages} pages of "
                        f"'{record.sha256}' for '{version.id}'."
                    )
                else:
                    ctx.out(
                        f"NOTICE: Text of '{record.sha256}' already exists "
                        f"({result.pages} pages)."
                    )
    if not done:
        ctx.out("NOTICE: No stored files to extract.")
    return 0


CHECK = Command(
    "check",
    "check notes against sources and stores",
    configure_check,
    run_check,
    reads_mounted=lambda args: True,
)
INVENTORY = Command(
    "inventory",
    "list sources with status, level, and stored files",
    configure_inventory,
    run_inventory,
)
EXTRACT = Command(
    "extract",
    "extract the full text of stored PDFs",
    configure_extract,
    run_extract,
    writes=always,
)
