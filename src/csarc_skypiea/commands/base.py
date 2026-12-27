"""Shared types for CLI commands."""

import argparse
import dataclasses
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol, TextIO

from csarc_skypiea.config import Config, StoreConfig, Workspace
from csarc_skypiea.net import HttpClient, UrllibClient
from csarc_skypiea.store import ContentStore, StoreError, open_store

TARGET_HELP = (
    "with several workspaces mounted: the one workspace the command acts "
    "on; a command that writes needs it"
)
WORKSPACE_HELP = (
    "workspace to use instead of 'default_workspace'; repeat it to mount "
    "several workspaces"
)
# The version of the ``--json`` output. Raise it when a key changes meaning
# or goes away; adding a key keeps the version.
JSON_SCHEMA = 1
JSON_HELP = "print the result as JSON instead of text"


class DataclassInstance(Protocol):
    """Any dataclass instance."""

    __dataclass_fields__: ClassVar[dict[str, Any]]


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
    # With several workspaces mounted, ``json`` adds its document here and
    # the caller prints one combined document.
    documents: list[dict[str, Any]] | None = None
    # Every mounted workspace with its notes folder, for a command that
    # serves them all (``gui``); empty for any other command.
    mounted: tuple[tuple[Workspace, Path], ...] = ()

    def out(self, line: str) -> None:
        """Write one line to standard output."""
        self.stdout.write(line + "\n")

    def err(self, line: str) -> None:
        """Write one line to standard error."""
        self.stderr.write(line + "\n")

    def json(self, data: DataclassInstance) -> None:
        """Write ``data``, a dataclass, as the ``--json`` document."""
        document = json_document(self.workspace.name, data)
        if self.documents is not None:
            self.documents.append(document)
            return
        self.stdout.write(
            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n"
        )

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


def never(args: argparse.Namespace) -> bool:
    """Return ``False``: the action does not do what is asked."""
    return False


def always(args: argparse.Namespace) -> bool:
    """Return ``True``: the action always does what is asked."""
    return True


class LabelledStream:
    """A text stream that starts every line with ``[workspace] ``."""

    def __init__(self, target: TextIO, workspace: str) -> None:
        """Label the lines written to ``target`` with ``workspace``."""
        self.target = target
        self.prefix = f"[{workspace}] "
        self.pending = ""

    def write(self, text: str) -> int:
        """Write ``text``; each complete line gets the label."""
        self.pending += text
        *lines, self.pending = self.pending.split("\n")
        for line in lines:
            self.target.write(self.prefix + line + "\n")
        return len(text)

    def flush(self) -> None:
        """Flush the target stream."""
        self.target.flush()


@dataclass(frozen=True)
class Command:
    """One top-level subcommand.

    Attributes:
        name: The subcommand name, for example ``store``.
        help: One line for the command list.
        configure: Adds arguments to the subcommand parser.
        run: Runs the command and returns the exit status.
        reads_mounted: Tells, for the parsed arguments, whether the action
            only reads and labels each result with its workspace, so that it
            may run on several mounted workspaces.
        writes: Tells, for the parsed arguments, whether the action writes
            cards, notes, islands, store files, or a manifest. With several
            workspaces mounted, it needs a ``--target``.
        serves_mounted: Whether the command takes every mounted workspace
            itself (``gui``) instead of running once for each.
    """

    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    run: Callable[[Context, argparse.Namespace], int]
    reads_mounted: Callable[[argparse.Namespace], bool] = never
    writes: Callable[[argparse.Namespace], bool] = never
    serves_mounted: bool = False


def common_options() -> argparse.ArgumentParser:
    """Return a parent parser with options every subcommand accepts.

    Pass it in ``parents`` of each nested subparser, so that
    ``--workspace`` works after the subcommand name too.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--workspace",
        action="append",
        default=argparse.SUPPRESS,
        help=WORKSPACE_HELP,
    )
    parser.add_argument("--target", default=argparse.SUPPRESS, help=TARGET_HELP)
    return parser


def add_json_option(parser: argparse.ArgumentParser) -> None:
    """Add ``--json``, which prints the result as one JSON document."""
    parser.add_argument("--json", action="store_true", help=JSON_HELP)


def json_document(workspace: str, data: DataclassInstance) -> dict[str, Any]:
    """Return the ``--json`` document for ``data``, a dataclass.

    The document has the keys of ``data`` plus ``schema`` and
    ``workspace``. It holds only what the text output shows.
    """
    return {
        "schema": JSON_SCHEMA,
        "workspace": workspace,
        **dataclasses.asdict(data),
    }
