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
from csarc_skypiea.layout import dump_layout, workspace_layout
from csarc_skypiea.store import StoreUnavailableError, open_store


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
