"""The ``workspace`` command: show the current workspace."""

import argparse
from dataclasses import dataclass

from csarc_skypiea.commands.base import Command, Context, add_json_option
from csarc_skypiea.config import Config, Workspace


@dataclass(frozen=True)
class StoreInfo:
    """One store of the workspace, as ``workspace`` shows it."""

    name: str
    kind: str
    max_level: str
    primary: bool


@dataclass(frozen=True)
class WorkspaceInfo:
    """The levels, note repositories, and stores of a workspace.

    Attributes:
        classification: The levels, lowest first.
        notes: The note repositories.
        stores: The stores of the workspace, in read order.
    """

    classification: list[str]
    notes: list[str]
    stores: list[StoreInfo]


def workspace_info(config: Config, workspace: Workspace) -> WorkspaceInfo:
    """Return the levels, note repositories, and stores of ``workspace``."""
    return WorkspaceInfo(
        classification=list(workspace.classification),
        notes=list(workspace.notes),
        stores=[
            StoreInfo(store.name, store.kind, store.max_level, store.primary)
            for store in config.stores_for(workspace)
        ],
    )


def configure(parser: argparse.ArgumentParser) -> None:
    """Add ``--json``; the command only reports."""
    add_json_option(parser)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Print the levels, note repositories, and stores of the workspace."""
    info = workspace_info(ctx.config, ctx.workspace)
    if args.json:
        ctx.json(info)
        return 0
    ctx.out("classification: " + " < ".join(info.classification))
    for repository in info.notes:
        ctx.out(f"notes: {repository}")
    for store in info.stores:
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
