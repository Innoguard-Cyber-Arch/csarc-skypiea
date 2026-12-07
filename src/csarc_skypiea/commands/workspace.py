"""The ``workspace`` command: show the current workspace."""

import argparse

from csarc_skypiea.commands.base import Command, Context


def configure(parser: argparse.ArgumentParser) -> None:
    """Add no arguments; the command only reports."""
    del parser


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Print the levels, note repositories, and stores of the workspace."""
    del args
    workspace = ctx.workspace
    ctx.out("classification: " + " < ".join(workspace.classification))
    for repository in workspace.notes:
        ctx.out(f"notes: {repository}")
    for store in ctx.stores():
        role = ", primary" if store.primary else ""
        ctx.out(
            f"store: {store.name} ({store.kind}, "
            f"max_level={store.max_level}{role})"
        )
    return 0


COMMAND = Command(
    name="workspace",
    help="show the current workspace",
    configure=configure,
    run=run,
)
