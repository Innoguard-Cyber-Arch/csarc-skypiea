"""The ``service-content`` command: update the content the service reads."""

import argparse

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.service_content import (
    REASON_TEXT,
    ContentUpdater,
    WorkspaceUpdate,
)


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the ``update`` action."""
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser(
        "update",
        help="fast-forward each mounted workspace folder to the configured "
        "branch once",
    )


def describe(update: WorkspaceUpdate) -> str:
    """Return the one line that tells how a workspace went."""
    if update.ok:
        how = "updated" if update.changed else "already up to date"
        return (
            f"OK: workspace '{update.workspace}' is at {update.head} ({how})."
        )
    reason = REASON_TEXT.get(update.reason, update.reason)
    return f"ERROR: workspace '{update.workspace}' was not updated: {reason}."


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Update every mounted workspace folder once."""
    mounted = ctx.mounted or ((ctx.workspace, ctx.notes),)
    updater = ContentUpdater(
        [(w.name, folder) for w, folder in mounted],
        ctx.config.service.content_branch,
    )
    status = updater.refresh()
    failed = False
    for update in status.updates:
        line = describe(update)
        if update.ok:
            ctx.out(line)
        else:
            ctx.err(line)
            failed = True
    return 1 if failed else 0


COMMAND = Command(
    name="service-content",
    help="update the content the login service reads from its branch",
    configure=configure,
    run=run,
    serves_mounted=True,
)
