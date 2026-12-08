"""The ``layout`` command: print the island layout JSON of the workspace.

The command prints what :func:`csarc_skypiea.layout.workspace_layout`
returns. The output is one JSON document, so the command does not print
the ``workspace:`` line; the document has a ``workspace`` key instead.
"""

import argparse

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.layout import dump_layout, workspace_layout
from csarc_skypiea.store import StoreUnavailableError, open_store


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the layout arguments."""
    # The output is always JSON; cli.main reads this to leave out the
    # workspace line.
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


COMMAND = Command(
    name="layout",
    help="print the layout JSON of the islands and the archipelago",
    configure=configure,
    run=run,
)
