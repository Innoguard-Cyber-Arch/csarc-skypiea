"""The ``island`` command: research islands in ``islands/<code>/``.

Each action calls a function of :mod:`csarc_skypiea.islands` that returns
data, then prints it. ``list`` and ``show`` print what
:func:`~csarc_skypiea.islands.list_islands` and
:func:`~csarc_skypiea.islands.show_island` return.
"""

import argparse
from datetime import date
from pathlib import Path

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.collect import utc_now
from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    common_options,
)
from csarc_skypiea.islands import (
    CITED_NOTE_PREFIXES,
    CLAIM_ID,
    CLAIM_STATUSES,
    DEFAULT_REVIEW_DAYS,
    ISLAND_FILE,
    KINDS,
    NOTE_PATH,
    Evidence,
    Island,
    IslandError,
    IslandHeader,
    IslandRepository,
    IslandUpdate,
    IslandView,
    add_claim,
    add_sources,
    archive,
    build_on,
    cite_note,
    conclude,
    list_islands,
    new_island,
    parse_evidence,
    reopen,
    resolve_cards,
    retract_claim,
    review,
    revise,
    save_valid,
    set_claim,
    show_island,
)
from csarc_skypiea.notes import load_notes
from csarc_skypiea.stale import IslandStaleness, StaleList, stale_islands
from csarc_skypiea.store import StoreUnavailableError, open_store
from csarc_skypiea.topics import load_topics, resolve_topics


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the island actions."""
    actions = parser.add_subparsers(dest="action", required=True)

    def action(name: str, help_text: str) -> argparse.ArgumentParser:
        sub = actions.add_parser(
            name, parents=[common_options()], help=help_text
        )
        if name == "stale":
            sub.add_argument(
                "code", nargs="?", help="island code; default: every island"
            )
        elif name != "list":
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
    new.add_argument(
        "--builds-on",
        action="append",
        default=[],
        metavar="ISLAND",
        help="an island this one builds on; repeat for more",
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
        "note", help="conclusion note, relative to the notes repository"
    )
    revise_parser = action("revise", "record a revision of the report")
    revise_parser.add_argument(
        "--add",
        action="append",
        default=[],
        type=_evidence,
        metavar="VERSION[#PAGE]",
        help="evidence the revision adds, for example 'v:a-2024@published#2'",
    )
    revise_parser.add_argument(
        "--remove",
        action="append",
        default=[],
        type=_evidence,
        metavar="VERSION[#PAGE]",
        help="evidence the revision removes",
    )
    _configure_claim(
        actions.add_parser(
            "claim",
            parents=[common_options()],
            help="add, change, or retract a claim of an island",
        )
    )
    build = action("build-on", "make an island build on an older island")
    build.add_argument("older", metavar="OLDER_ISLAND", help="island code")
    cite = action("cite", "list a note in the notes of an island")
    cite.add_argument(
        "note", help="note path, relative to the notes repository"
    )
    action("archive", "hide an island from the default lists")
    action("reopen", "return a concluded or archived island to active")
    listing = action("list", "list islands with their progress")
    listing.add_argument(
        "--all", action="store_true", help="also list archived islands"
    )
    add_json_option(listing)
    stale = action("stale", "list new cards under the topics of islands")
    add_json_option(stale)
    show = action("show", "show cards, queue, citations, and progress")
    show.add_argument(
        "--skip-store",
        action="store_true",
        help="do not look for files in the stores",
    )
    add_json_option(show)
    for write_parser in (
        new,
        revise_parser,
        build,
        cite,
    ):
        add_json_option(write_parser)


def _configure_claim(claim: argparse.ArgumentParser) -> None:
    claim_actions = claim.add_subparsers(dest="claim_action", required=True)

    def claim_action(name: str, help_text: str) -> argparse.ArgumentParser:
        sub = claim_actions.add_parser(
            name, parents=[common_options()], help=help_text
        )
        sub.add_argument("code", help="island code (a short code)")
        sub.add_argument("claim_id", metavar="CLAIM_ID", help="claim ID")
        add_json_option(sub)
        return sub

    def stances(sub: argparse.ArgumentParser) -> None:
        for stance in ("for", "against"):
            sub.add_argument(
                f"--{stance}",
                action="append",
                default=[],
                dest=f"stance_{stance}",
                type=_evidence,
                metavar="VERSION[#PAGE]",
                help=f"evidence {stance} the claim",
            )

    add_parser = claim_action("add", "add a claim")
    add_parser.add_argument("--text", required=True, help="the claim")
    add_parser.add_argument(
        "--status", choices=CLAIM_STATUSES, default="open", help="status"
    )
    stances(add_parser)
    set_parser = claim_action("set", "change the text, status, or evidence")
    set_parser.add_argument("--text", help="the new text of the claim")
    set_parser.add_argument("--status", choices=CLAIM_STATUSES, help="status")
    stances(set_parser)
    claim_action("retract", "remove a claim and log it as withdrawn")


def _evidence(text: str) -> str:
    try:
        parse_evidence(text)
    except IslandError as error:
        raise argparse.ArgumentTypeError(str(error)) from None
    return text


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
        return run_new(ctx, repository, args)
    if args.action == "stale":
        return run_stale(ctx, repository, args.code, json=args.json)
    if args.action == "show":
        return run_show(
            ctx, repository, args.code, args.skip_store, json=args.json
        )
    island = repository.load(args.code)
    if args.action in REPORT_ACTIONS:
        return run_report(ctx, repository, island, args)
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
            f"OK: Concluded island '{island.code}' with '{island.conclusion}'."
        )
        return 0
    return run_state(ctx, repository, island, args.action)


def run_state(
    ctx: Context, repository: IslandRepository, island: Island, action: str
) -> int:
    """Archive an island, or return it to active."""
    if action == "archive":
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


def run_new(
    ctx: Context, repository: IslandRepository, args: argparse.Namespace
) -> int:
    """Create an island."""
    island = new_island(
        repository,
        args.code,
        kind=args.kind,
        title=args.title or args.code,
        question=args.question,
        today=_today(),
        review_every=args.review_every,
        builds_on=args.builds_on,
    )
    if args.json:
        ctx.json(_update(island, "new", None))
        return 0
    ctx.out(
        f"OK: Created {island.kind} island '{island.code}' in "
        f"'{island.folder}/{ISLAND_FILE}'."
    )
    return 0


REPORT_ACTIONS = ("revise", "claim", "build-on", "cite")


def _update(island: Island, action: str, subject: str | None) -> IslandUpdate:
    return IslandUpdate(
        island.code,
        action,
        True,
        subject,
        island.as_of,
        len(island.revisions),
    )


def _stance_evidence(args: argparse.Namespace) -> list[Evidence]:
    items = [parse_evidence(t, "for") for t in args.stance_for]
    return items + [parse_evidence(t, "against") for t in args.stance_against]


def _apply(island: Island, args: argparse.Namespace) -> IslandUpdate:
    today = _today()
    if args.action == "revise":
        return revise(
            island,
            today,
            [parse_evidence(t) for t in args.add],
            [parse_evidence(t) for t in args.remove],
        )
    if args.action == "build-on":
        return build_on(island, args.older)
    if args.action == "cite":
        if not (
            NOTE_PATH.fullmatch(args.note)
            and args.note.startswith(CITED_NOTE_PREFIXES)
        ):
            raise IslandError(
                f"Note '{args.note}' was not listed: give the path of a "
                "'.md' note under 'notes/' or 'projects/', relative to the "
                "notes repository."
            )
        return cite_note(island, args.note)
    if not CLAIM_ID.fullmatch(args.claim_id):
        raise IslandError(
            f"Claim ID '{args.claim_id}' is not valid: use lower-case "
            "letters, digits, '.', '_', and '-', for example 'c1'."
        )
    if args.claim_action == "add":
        return add_claim(
            island,
            today,
            args.claim_id,
            args.text,
            args.status,
            _stance_evidence(args),
        )
    if args.claim_action == "set":
        return set_claim(
            island,
            today,
            args.claim_id,
            text=args.text,
            status=args.status,
            evidence=_stance_evidence(args),
        )
    return retract_claim(island, today, args.claim_id)


def run_report(
    ctx: Context,
    repository: IslandRepository,
    island: Island,
    args: argparse.Namespace,
) -> int:
    """Change the report of one island; write it only if it is valid."""
    update = _apply(island, args)
    if update.changed:
        cards = CardRepository(ctx.notes).load_all()
        save_valid(repository, island, cards)
    if args.json:
        ctx.json(update)
        return 0
    ctx.out(_reported(update))
    return 0


def _reported(update: IslandUpdate) -> str:
    code, subject = update.code, update.subject
    if not update.changed:
        return f"NOTICE: Island '{code}' already has '{subject}'."
    if update.action == "revise":
        return (
            f"OK: Recorded a revision of island '{code}' dated {subject}; "
            f"it is now as of {update.as_of}."
        )
    verbs = {
        "claim-add": f"Added claim '{subject}' to island '{code}'.",
        "claim-set": f"Changed claim '{subject}' of island '{code}'.",
        "claim-retract": (
            f"Retracted claim '{subject}' of island '{code}' and logged it "
            "as withdrawn."
        ),
        "build-on": f"Island '{code}' now builds on '{subject}'.",
        "cite": f"Listed note '{subject}' on island '{code}'.",
    }
    return f"OK: {verbs[update.action]}"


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


def stale_document(
    repository: IslandRepository, root: Path, code: str | None
) -> StaleList:
    """Return what ``island stale`` reports for the notes at ``root``."""
    if code is not None:
        repository.load(code)
    islands, _ = repository.load_valid()
    cards = CardRepository(root).load_valid()[0]
    tree = load_topics(root)
    return stale_islands(
        islands,
        cards,
        None if tree is None else resolve_topics(tree, None),
        code,
    )


def run_stale(
    ctx: Context,
    repository: IslandRepository,
    code: str | None,
    *,
    json: bool = False,
) -> int:
    """Print the new cards of each active island, and those with none."""
    result = stale_document(repository, ctx.notes, code)
    if json:
        ctx.json(result)
        return 0
    if not result.islands:
        ctx.out("NOTICE: No active islands to check.")
        return 0
    for row in result.islands:
        print_stale(ctx, row)
    return 0


def stale_line(row: IslandStaleness) -> str:
    """Return the one-line summary of an island's new cards."""
    count = len(row.cards)
    if count == 0:
        return f"{row.code}  r{row.revision}  as of {row.as_of}  no new cards"
    noun = "card" if count == 1 else "cards"
    return f"{row.code}  r{row.revision}  as of {row.as_of}  {count} new {noun}"


def print_stale(ctx: Context, row: IslandStaleness) -> None:
    """Print one island row, then its new cards."""
    # message-pattern: allow X5 one row of the stale list
    ctx.out(stale_line(row))
    for card in row.cards:
        ctx.out(f"  {card.id}  {card.added}  {card.title}")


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
