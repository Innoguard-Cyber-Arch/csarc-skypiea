"""The ``layout`` command: print the island layout JSON of the workspace.

The command prints what :func:`csarc_skypiea.layout.workspace_layout`
returns. JSON is the only output: ``--json`` is accepted like on other
commands but changes nothing. As with ``--json``, the command does not
print the ``workspace:`` line; the document has a ``workspace`` key.

The document is not written with ``Context.json()``: that method takes a
dataclass and sets ``schema`` to the ``--json`` version, while the layout
document carries the version of its own format and JSON Schema.
"""

import argparse

from csarc_skypiea.commands.base import Command, Context, add_json_option
from csarc_skypiea.land import workspace_land
from csarc_skypiea.layout import dump_layout, workspace_layout
from csarc_skypiea.sky import workspace_sky
from csarc_skypiea.store import ContentStore, StoreUnavailableError, open_store


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the layout arguments."""
    add_json_option(parser)
    # The output is always JSON, with or without '--json'; cli.main reads
    # this default to leave out the workspace line.
    parser.set_defaults(json=True)
    parser.add_argument(
        "--island",
        metavar="CODE",
        help="lay out only this research island, even if it is archived",
    )
    parser.add_argument(
        "--all", action="store_true", help="also lay out archived islands"
    )
    parser.add_argument(
        "--max-level",
        metavar="LEVEL",
        help="leave out cards above this level; default: the highest level",
    )
    parser.add_argument(
        "--land",
        action="store_true",
        help="lay out the source cards of the workspace by arrival order "
        "and topic (format version 2) instead of the islands",
    )
    parser.add_argument(
        "--upto",
        type=int,
        metavar="N",
        help="with --land: draw only the first N cards by arrival",
    )

    parser.add_argument(
        "--sky",
        action="store_true",
        help="lay out the islands that float over the land, from the cards "
        "and notes they cite (format version 3)",
    )
    parser.add_argument(
        "--as-of",
        metavar="ISLAND@REVISION",
        help="with --sky: show the sky at a revision of an island, a number "
        "(0 is before any revision) or a date; implies --sky",
    )


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Print the layout JSON document."""
    levels = ctx.workspace.classification
    if args.max_level is not None and args.max_level not in levels:
        known = ", ".join(f"'{level}'" for level in levels)
        ctx.err(
            f"ERROR: Level '{args.max_level}' is unknown: the workspace levels "
            f"are {known}. Use one of these levels."
        )
        return 1
    stores = []
    for config in ctx.stores():
        try:
            stores.append(open_store(config, ctx.workspace))
        except StoreUnavailableError as error:
            ctx.err(f"WARNING: {error}")
    if args.land and (args.sky or args.as_of is not None):
        ctx.err("ERROR: Use '--land' or '--sky', not both.")
        return 1
    if args.land:
        return _land(ctx, args, stores)
    if args.sky or args.as_of is not None:
        return _sky(ctx, args, stores)
    if args.upto is not None:
        ctx.err("ERROR: '--upto' needs '--land'. Add '--land' or drop it.")
        return 1
    document = workspace_layout(
        ctx.notes,
        ctx.workspace,
        stores,
        island=args.island,
        include_archived=args.all,
        max_level=args.max_level,
    )
    ctx.stdout.write(dump_layout(document))
    return 0


def _land(
    ctx: Context, args: argparse.Namespace, stores: list[ContentStore]
) -> int:
    """Print the land layout JSON document."""
    if args.island is not None or args.all:
        ctx.err(
            "ERROR: '--land' lays out the whole land; "
            "drop '--island' and '--all'."
        )
        return 1
    if args.upto is not None and args.upto < 0:
        ctx.err("ERROR: '--upto' must not be negative. Use 0 or more.")
        return 1
    document = workspace_land(
        ctx.notes,
        ctx.workspace,
        stores,
        max_level=args.max_level,
        upto=args.upto,
    )
    ctx.stdout.write(dump_layout(document))
    return 0


def _sky(
    ctx: Context, args: argparse.Namespace, stores: list[ContentStore]
) -> int:
    """Print the sky layout JSON document."""
    if args.all or args.max_level is not None or args.upto is not None:
        ctx.err(
            "ERROR: '--sky' does not take '--all', '--max-level' or "
            "'--upto'; drop them."
        )
        return 1
    try:
        document = workspace_sky(
            ctx.notes,
            ctx.workspace,
            stores,
            as_of=args.as_of,
            island=args.island,
        )
    except ValueError as error:
        ctx.err(f"ERROR: {error}")
        return 1
    ctx.stdout.write(dump_layout(document))
    return 0


COMMAND = Command(
    name="layout",
    help="print the layout JSON of the islands and the archipelago",
    configure=configure,
    run=run,
)
