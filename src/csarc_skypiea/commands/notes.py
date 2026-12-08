"""Commands that read the notes repository: check, inventory, extract."""

import argparse

from csarc_skypiea.cards import CardRepository, SourceCard
from csarc_skypiea.check import STORE_MODES, check
from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.config import parse_levels
from csarc_skypiea.extract import extract_file
from csarc_skypiea.islands import IslandRepository, island_cards
from csarc_skypiea.notes import load_notes
from csarc_skypiea.sources import SourceError
from csarc_skypiea.store import ContentStore, StoreUnavailableError, open_store


def _readable_stores(ctx: Context) -> list[ContentStore]:
    stores = []
    for config in ctx.stores():
        try:
            stores.append(open_store(config, ctx.workspace))
        except StoreUnavailableError as error:
            ctx.err(f"WARNING: {error}")
    return stores


# check.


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
    stores = [] if args.store_check == "skip" else _readable_stores(ctx)
    report = check(
        cards,
        notes,
        ctx.workspace.classification,
        stores,
        store_mode=args.store_check,
        problems=[*card_problems, *note_problems, *island_problems],
        warn_uncited=args.warn_uncited,
        islands=islands,
    )
    for warning in report.warnings:
        ctx.err(f"WARNING: {warning}.")
    if report.ok:
        card_noun = "source card" if len(cards) == 1 else "source cards"
        note_noun = "note" if len(notes) == 1 else "notes"
        checked = f"{len(cards)} {card_noun} and {len(notes)} {note_noun}"
        if count := len(islands) + len(island_problems):
            island_noun = "island" if count == 1 else "islands"
            checked = (
                f"{len(cards)} {card_noun}, {len(notes)} {note_noun}, and "
                f"{count} {island_noun}"
            )
        ctx.out(f"OK: Checked {checked}.")
        return 0
    count = len(report.errors)
    noun = "problem" if count == 1 else "problems"
    ctx.err(
        f"ERROR: Check failed: {count} {noun} found. Fix each listed problem."
    )
    for problem in report.errors:
        # message-pattern: allow X5 one line of the check report
        ctx.err(f"  {problem}")
    return 1


# inventory.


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


def run_inventory(ctx: Context, args: argparse.Namespace) -> int:
    """List each source with status, level, versions, and stored files."""
    cards = CardRepository(ctx.notes).load_all()
    if args.island is not None:
        island = IslandRepository(ctx.notes).load(args.island)
        cards = island_cards(cards, island)
    stores = [] if args.skip_store else _readable_stores(ctx)
    if not cards:
        ctx.out("NOTICE: No source cards found.")
        return 0
    for card in cards:
        digests = [f.sha256 for v in card.versions for f in v.files]
        if args.skip_store:
            files = f"files {len(digests)} not checked"
        else:
            present = sum(any(s.has(d) for s in stores) for d in digests)
            files = f"files {present}/{len(digests)} in store"
        # message-pattern: allow X5 one row of the inventory
        ctx.out(
            f"{card.id}  {card.status}  {card.classification}  "
            f"versions {len(card.versions)}  {files}"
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
    stores = ctx.primary_stores()
    done = 0
    for card in cards:
        for version in card.versions:
            for record in version.files:
                result = extract_file(
                    record.sha256, stores, level=card.classification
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
)
