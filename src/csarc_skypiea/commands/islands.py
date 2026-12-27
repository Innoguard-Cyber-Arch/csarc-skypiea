"""The ``island`` command: research islands in ``islands/<code>/``.

Each action calls a function of :mod:`csarc_skypiea.islands` that returns
data, then prints it. ``list`` and ``show`` print what
:func:`~csarc_skypiea.islands.list_islands` and
:func:`~csarc_skypiea.islands.show_island` return.
"""

import argparse
from datetime import date

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.collect import utc_now
from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    common_options,
)
from csarc_skypiea.islands import (
    DEFAULT_REVIEW_DAYS,
    ISLAND_FILE,
    KINDS,
    IslandHeader,
    IslandRepository,
    IslandView,
    add_sources,
    archive,
    conclude,
    list_islands,
    new_island,
    reopen,
    resolve_cards,
    review,
    show_island,
)
from csarc_skypiea.notes import load_notes
from csarc_skypiea.store import StoreUnavailableError, open_store


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the island actions."""
    actions = parser.add_subparsers(dest="action", required=True)

    def action(name: str, help_text: str) -> argparse.ArgumentParser:
        sub = actions.add_parser(
            name, parents=[common_options()], help=help_text
        )
        if name != "list":
            sub.add_argument("code", help="island code (a short code)")
        return sub

    new = action("new", "create an active island")
    new.add_argument("--kind", choices=KINDS, required=True, help="kind")
    new.add_argument("--question", required=True, help="the research question")
    new.add_argument("--title", help="island name; default: the code")
    new.add_argument(
        "--review-every",
        type=_days,
        metavar="DAYS",
        help=f"review cycle of a long island; default {DEFAULT_REVIEW_DAYS}",
    )
    add = action("add", "put source cards on an island")
    add.add_argument(
        "cards", nargs="+", metavar="WORK_ID", help="work IDs or short codes"
    )
    add.add_argument(
        "--topic", help="topic path on this island, for example 'a/b'"
    )
    action("review", "record a review of a long island")
    conclude_parser = action("conclude", "mark an island concluded")
    conclude_parser.add_argument(
        "note", help="conclusion note, relative to the island folder"
    )
    action("archive", "hide an island from the default lists")
    action("reopen", "return a concluded or archived island to active")
    listing = action("list", "list islands with their progress")
    listing.add_argument(
        "--all", action="store_true", help="also list archived islands"
    )
    add_json_option(listing)
    show = action("show", "show cards, queue, citations, and progress")
    show.add_argument(
        "--skip-store",
        action="store_true",
        help="do not look for files in the stores",
    )
    add_json_option(show)


def _days(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(
            f"'{text}' is not a positive number of days"
        )
    return value


def _today() -> date:
    return utc_now().date()


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run the selected island action."""
    repository = IslandRepository(ctx.notes)
    if args.action == "list":
        return run_list(ctx, repository, args.all, json=args.json)
    if args.action == "new":
        island = new_island(
            repository,
            args.code,
            kind=args.kind,
            title=args.title or args.code,
            question=args.question,
            today=_today(),
            review_every=args.review_every,
        )
        ctx.out(
            f"OK: Created {island.kind} island '{island.code}' in "
            f"'{island.folder}/{ISLAND_FILE}'."
        )
        return 0
    if args.action == "show":
        return run_show(
            ctx, repository, args.code, args.skip_store, json=args.json
        )
    island = repository.load(args.code)
    if args.action == "add":
        cards = CardRepository(ctx.notes).load_all()
        changes = add_sources(
            island, resolve_cards(cards, args.cards), args.topic
        )
        repository.save(island)
        for card_id, change in changes:
            ctx.out(_added(card_id, change, island.code, args.topic))
        return 0
    if args.action == "review":
        due = review(island, _today())
        repository.save(island)
        ctx.out(
            f"OK: Recorded a review of island '{island.code}'; the next "
            f"review is due by {due.isoformat()}."
        )
        return 0
    if args.action == "conclude":
        conclude(island, args.note, ctx.notes)
        repository.save(island)
        ctx.out(
            f"OK: Concluded island '{island.code}' with "
            f"'{island.folder}/{args.note}'."
        )
        return 0
    if args.action == "archive":
        if not archive(island):
            ctx.out(f"NOTICE: Island '{island.code}' is already archived.")
            return 0
        repository.save(island)
        ctx.out(
            f"OK: Archived island '{island.code}'; its folder stays in "
            "place. Run 'csarc-skypiea island list --all' to see it."
        )
        return 0
    reopen(island)
    repository.save(island)
    ctx.out(f"OK: Reopened island '{island.code}'.")
    return 0


def _added(card_id: str, change: str, code: str, topic: str | None) -> str:
    where = f" under topic '{topic}'" if topic else ""
    if change == "added":
        return f"OK: Added '{card_id}' to island '{code}'{where}."
    if change == "moved":
        return f"OK: Moved '{card_id}' to topic '{topic}' on island '{code}'."
    return f"NOTICE: Card '{card_id}' is already on island '{code}'."


def run_list(
    ctx: Context,
    repository: IslandRepository,
    everything: bool,
    *,
    json: bool = False,
) -> int:
    """Print one row per island; archived islands only with ``--all``."""
    islands, problems = repository.load_valid()
    if problems:
        noun = "problem" if len(problems) == 1 else "problems"
        ctx.err(
            "WARNING: The list leaves out islands that are not valid: "
            f"{len(problems)} {noun} found. Run 'csarc-skypiea check'."
        )
    result = list_islands(islands, _today(), include_archived=everything)
    if json:
        ctx.json(result)
        return 0
    rows, hidden = result.islands, result.archived_hidden
    if not rows:
        extra = (
            f" ({hidden} archived; add '--all' to list them)" if hidden else ""
        )
        ctx.out(f"NOTICE: No islands to list{extra}.")
        return 0
    for row in rows:
        due = "  review due" if row.review_due else ""
        # message-pattern: allow X5 one row of the island list
        ctx.out(
            f"{row.code}  {row.status}  {row.kind}  cards {row.cards}{due}  "
            f"{row.title}"
        )
    if hidden:
        noun = "island" if hidden == 1 else "islands"
        ctx.out(
            f"NOTICE: Left out {hidden} archived {noun}. Add '--all' to list "
            "them."
        )
    return 0


def run_show(
    ctx: Context,
    repository: IslandRepository,
    code: str,
    skip_store: bool,
    *,
    json: bool = False,
) -> int:
    """Print the cards, queue, citations, and progress of one island."""
    island = repository.load(code)
    cards, _ = CardRepository(ctx.notes).load_valid()
    notes, _ = load_notes(ctx.notes)
    stores = None
    if not skip_store:
        stores = []
        for config in ctx.stores():
            try:
                stores.append(open_store(config, ctx.workspace))
            except StoreUnavailableError as error:
                ctx.err(f"WARNING: {error}")
    view = show_island(island, cards, notes, stores, _today())
    if json:
        ctx.json(view)
    else:
        print_view(ctx, view)
    return 0


def _count(value: int | None) -> str:
    return "not checked" if value is None else str(value)


def print_report_fields(ctx: Context, island: IslandHeader) -> None:
    """Print the report fields that the island has."""
    # message-pattern: allow-begin X5 the island report
    if island.as_of is not None:
        ctx.out(f"as of: {island.as_of}")
    if island.builds_on:
        ctx.out(f"builds on: {', '.join(island.builds_on)}")
    if island.claims:
        ctx.out(f"claims: {len(island.claims)}")
        for claim in island.claims:
            ctx.out(
                f"  {claim.id}  {claim.status}  {claim.text}  evidence "
                f"{len(claim.evidence)}"
            )
    if island.revisions:
        ctx.out(f"revisions: {len(island.revisions)}")
        for revision in island.revisions:
            ctx.out(
                f"  {revision.date}  +{len(revision.added)} "
                f"-{len(revision.removed)} evidence"
            )
    # message-pattern: allow-end


def print_view(ctx: Context, view: IslandView) -> None:
    """Print an island view as a text report."""
    island = view.island
    progress = view.progress
    # message-pattern: allow-begin X5 the island report
    ctx.out(f"island: {island.code}")
    ctx.out(f"title: {island.title}")
    ctx.out(f"question: {island.question}")
    ctx.out(f"kind: {island.kind}  status: {island.status}")
    ctx.out(f"created: {island.created}")
    if progress.next_review is not None:
        due = "  review due" if progress.review_due else ""
        ctx.out(
            f"review: every {island.review_every} days  last "
            f"{island.last_reviewed or island.created}  next "
            f"{progress.next_review}{due}"
        )
    if island.conclusion is not None:
        ctx.out(f"conclusion: {island.conclusion}")
    print_report_fields(ctx, island)
    ctx.out(
        f"progress: cards {progress.cards}  stored {_count(progress.stored)}"
        f"  extracted {_count(progress.extracted)}  cited {progress.cited}"
        f"  notes {progress.notes}  uncited paragraphs "
        f"{progress.uncited_paragraphs}"
    )
    ctx.out(f"cards: {len(view.cards)}")
    for card in view.cards:
        topic = f"  topic {card.topic}" if card.topic else ""
        if card.missing:
            ctx.out(f"  {card.id}  missing: no source card{topic}")
            continue
        files = (
            f"files {card.files} not checked"
            if card.stored is None
            else f"files {card.stored}/{card.files} in store"
        )
        text = (
            ""
            if card.extracted is None
            else ("  text yes" if card.extracted else "  text no")
        )
        ctx.out(
            f"  {card.id}  {card.status}  {card.classification}{topic}  "
            f"{files}{text}  cited by {len(card.cited_by)}  {card.title}"
        )
    ctx.out(f"topics: {len(view.topics)}")
    for path in view.topics:
        ctx.out(f"  {path}")
    ctx.out(f"queue: {len(view.queue)}")
    for entry in view.queue:
        ctx.out(f"  {entry.id}  {entry.reason}  {entry.title}")
    ctx.out(f"citations: {len(view.citations)}")
    for citation in view.citations:
        pages = ""
        if citation.first_page is not None:
            pages = f"  p.{citation.first_page}"
            if citation.last_page not in (None, citation.first_page):
                pages += f"-{citation.last_page}"
        outside = "" if citation.on_island else "  not on island"
        ctx.out(
            f"  {citation.note}:{citation.line}  {citation.id}{pages}{outside}"
        )
    # message-pattern: allow-end


COMMAND = Command(
    name="island",
    help="create, change, list, and show research islands",
    configure=configure,
    run=run,
    reads_mounted=lambda args: args.action == "list",
    writes=lambda args: args.action not in ("list", "show"),
)
