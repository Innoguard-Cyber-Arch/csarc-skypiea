"""The ``csarc-skypiea`` command-line entry point."""

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from csarc_skypiea import __version__
from csarc_skypiea.cards import CardError
from csarc_skypiea.commands import COMMANDS, Command, Context
from csarc_skypiea.commands.base import WORKSPACE_HELP, common_options
from csarc_skypiea.config import (
    CONFIG_ENV,
    ConfigError,
    WorkspaceError,
    config_path,
    levels_config,
    load_config,
)
from csarc_skypiea.identifiers import IdentifierError
from csarc_skypiea.islands import IslandError
from csarc_skypiea.net import HttpClient, NetworkError, UrllibClient
from csarc_skypiea.sources import SourceError
from csarc_skypiea.store import StoreError
from csarc_skypiea.topics import TopicsError

EXIT_OK = 0
EXIT_ERROR = 1
# The workspace name when no configuration file is read.
NO_CONFIG_WORKSPACE = "-"


def build_parser(
    commands: Sequence[Command] = COMMANDS,
) -> argparse.ArgumentParser:
    """Return the argument parser with one subparser per command."""
    parser = argparse.ArgumentParser(
        prog="csarc-skypiea",
        description="Research notes toolkit with content-addressed files.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "--config",
        type=Path,
        help=f"configuration file; default: ${CONFIG_ENV} or "
        "~/.config/csarc-skypiea/config.toml",
    )
    parser.add_argument("--workspace", default=None, help=WORKSPACE_HELP)
    parser.add_argument(
        "--notes",
        type=Path,
        default=Path(),
        help="checkout of the notes repository; default: current folder",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in commands:
        sub = subparsers.add_parser(
            command.name, parents=[common_options()], help=command.help
        )
        sub.set_defaults(handler=command.run)
        command.configure(sub)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    http: HttpClient | None = None,
) -> int:
    """Run one command and return the exit status.

    The first output line is always ``workspace: <name>``, except with
    ``--json``: then the output is one JSON document with a ``workspace``
    key.
    """
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    args = build_parser().parse_args(argv)
    try:
        levels = getattr(args, "levels", None)
        if levels is not None:
            name = args.workspace or NO_CONFIG_WORKSPACE
            config = levels_config(levels, name)
        else:
            config = load_config(args.config or config_path(env))
        workspace = config.select_workspace(args.workspace)
    except ConfigError as error:
        err.write(f"ERROR: {error}\n")
        for issue in error.issues:
            # message-pattern: allow X5 one line of the configuration report
            err.write(f"  {issue}\n")
        return EXIT_ERROR
    except WorkspaceError as error:
        err.write(f"ERROR: {error}\n")
        return EXIT_ERROR
    ctx = Context(
        config,
        workspace,
        out,
        err,
        notes=args.notes,
        http=UrllibClient() if http is None else http,
    )
    if not getattr(args, "json", False):
        # message-pattern: allow X1 scripts read the workspace line
        ctx.out(f"workspace: {workspace.name}")
    try:
        return args.handler(ctx, args)
    except (
        StoreError,
        CardError,
        SourceError,
        NetworkError,
        IdentifierError,
        IslandError,
        TopicsError,
        OSError,
    ) as error:
        if isinstance(error, (CardError, IslandError, TopicsError)):
            err.write(f"ERROR: {error}\n")
            for problem in error.problems:
                # message-pattern: allow X5 one line of the card report
                err.write(f"  {problem}\n")
            return EXIT_ERROR
        err.write(f"ERROR: {error}\n")
        return EXIT_ERROR
