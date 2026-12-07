"""Shared types for CLI commands."""

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from csarc_skypiea.config import Config, StoreConfig, Workspace
from csarc_skypiea.net import HttpClient, UrllibClient
from csarc_skypiea.store import ContentStore, StoreError, open_store

WORKSPACE_HELP = "workspace to use instead of 'default_workspace'"


@dataclass(frozen=True)
class Context:
    """What a command receives: the configuration and the workspace.

    :func:`csarc_skypiea.cli.main` prints the workspace line before the
    command runs, so every command output names the current workspace.
    """

    config: Config
    workspace: Workspace
    stdout: TextIO
    stderr: TextIO
    notes: Path = field(default_factory=Path)
    http: HttpClient = field(default_factory=UrllibClient)

    def out(self, line: str) -> None:
        """Write one line to standard output."""
        self.stdout.write(line + "\n")

    def err(self, line: str) -> None:
        """Write one line to standard error."""
        self.stderr.write(line + "\n")

    def stores(self) -> tuple[StoreConfig, ...]:
        """Return the stores of the current workspace in read order."""
        return self.config.stores_for(self.workspace)

    def primary_stores(self) -> list[ContentStore]:
        """Open every primary store of the workspace.

        Raises:
            StoreError: The workspace has no primary store, or one of them
                has no backend yet.
        """
        targets = [store for store in self.stores() if store.primary]
        if not targets:
            raise StoreError(
                f"Workspace '{self.workspace.name}' has no primary store: "
                "new files go only to primary stores. Set 'primary = true' "
                "on a store of this workspace."
            )
        return [open_store(config, self.workspace) for config in targets]


@dataclass(frozen=True)
class Command:
    """One top-level subcommand.

    Attributes:
        name: The subcommand name, for example ``store``.
        help: One line for the command list.
        configure: Adds arguments to the subcommand parser.
        run: Runs the command and returns the exit status.
    """

    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    run: Callable[[Context, argparse.Namespace], int]


def common_options() -> argparse.ArgumentParser:
    """Return a parent parser with options every subcommand accepts.

    Pass it in ``parents`` of each nested subparser, so that
    ``--workspace`` works after the subcommand name too.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--workspace", default=argparse.SUPPRESS, help=WORKSPACE_HELP
    )
    return parser
