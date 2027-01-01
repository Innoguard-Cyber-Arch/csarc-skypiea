"""The ``csarc-skypiea`` command-line entry point."""

import argparse
import json
import sys
import webbrowser
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO, cast

from csarc_skypiea import __version__
from csarc_skypiea.cards import CardError
from csarc_skypiea.commands import COMMANDS, Command, Context
from csarc_skypiea.commands.base import (
    JSON_SCHEMA,
    TARGET_HELP,
    WORKSPACE_HELP,
    LabelledStream,
    common_options,
)
from csarc_skypiea.config import (
    CONFIG_ENV,
    Config,
    ConfigError,
    Workspace,
    WorkspaceError,
    config_path,
    levels_config,
    load_config,
)
from csarc_skypiea.gui.first_run import serve_setup
from csarc_skypiea.gui.netguard import GuardedHttp, PublicUrllibClient
from csarc_skypiea.identifiers import IdentifierError
from csarc_skypiea.islands import IslandError
from csarc_skypiea.net import HttpClient, NetworkError, UrllibClient
from csarc_skypiea.setup import DEFAULT_NAME, InitError, run_init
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
    parser.add_argument(
        "--workspace", action="append", default=None, help=WORKSPACE_HELP
    )
    parser.add_argument("--target", default=None, help=TARGET_HELP)
    parser.add_argument(
        "--notes",
        type=Path,
        default=None,
        help="checkout of the notes repository; default: the 'path' of the "
        "workspace, else the current folder",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in commands:
        sub = subparsers.add_parser(
            command.name, parents=[common_options()], help=command.help
        )
        sub.set_defaults(
            handler=command.run,
            reads_mounted=command.reads_mounted,
            writes=command.writes,
            serves_mounted=command.serves_mounted,
        )
        command.configure(sub)
    init = subparsers.add_parser(
        "init",
        help="write a first configuration from two answers",
        description="Write the configuration file for one personal "
        "workspace: the folder of the notes and the folder of the original "
        "files. Without those flags, ask in a terminal. An existing file is "
        "never changed.",
    )
    init.add_argument("--notes", type=Path, dest="init_notes", default=None)
    init.add_argument("--sources", type=Path, default=None)
    init.add_argument("--name", default=DEFAULT_NAME, help="workspace name")
    init.set_defaults(handler=None)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    http: HttpClient | None = None,
    stdin: TextIO | None = None,
) -> int:
    """Run one command and return the exit status.

    The first output line is always ``workspace: <name>``, except with
    ``--json``: then the output is one JSON document with a ``workspace``
    key.
    """
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    args = build_parser().parse_args(argv)
    status = before_config(
        args, env, out, err, sys.stdin if stdin is None else stdin
    )
    if status is not None:
        return status
    try:
        levels = getattr(args, "levels", None)
        names: list[str] | None = args.workspace
        if levels is not None:
            if names and len(names) > 1:
                raise WorkspaceError(
                    "'--levels' describes one workspace: pass at most one "
                    "'--workspace'."
                )
            config = levels_config(levels, (names or [NO_CONFIG_WORKSPACE])[0])
        else:
            config = load_config(args.config or config_path(env))
        workspaces = config.select_workspaces(names)
        folders = [
            notes_folder(workspace, args.notes, len(workspaces) > 1)
            for workspace in workspaces
        ]
        workspaces, folders = choose_target(args, workspaces, folders)
    except ConfigError as error:
        err.write(f"ERROR: {error}\n")
        for issue in error.issues:
            # message-pattern: allow X5 one line of the configuration report
            err.write(f"  {issue}\n")
        return EXIT_ERROR
    except WorkspaceError as error:
        err.write(f"ERROR: {error}\n")
        return EXIT_ERROR
    client = default_client(args) if http is None else http
    serves = bool(getattr(args, "serves_mounted", False))
    if len(workspaces) > 1 and not serves:
        return run_mounted(args, config, workspaces, folders, out, err, client)
    ctx = Context(
        config,
        workspaces[0],
        out,
        err,
        notes=folders[0],
        http=client,
        mounted=tuple(zip(workspaces, folders, strict=True)) if serves else (),
    )
    if len(workspaces) > 1:
        listed = ", ".join(w.name for w in workspaces)
        # message-pattern: allow X1 scripts read the workspaces line
        ctx.out(f"workspaces: {listed}")
    elif not getattr(args, "json", False):
        # message-pattern: allow X1 scripts read the workspace line
        ctx.out(f"workspace: {ctx.workspace.name}")
    return run_handler(ctx, args)


def default_client(args: argparse.Namespace) -> HttpClient:
    """Return the HTTP client for one command.

    ``fetch`` follows URLs that source records hold, so it refuses internal
    addresses unless ``--allow-internal-network`` is given.
    """
    if getattr(args, "public_only", False):
        return GuardedHttp(PublicUrllibClient())
    return UrllibClient()


def before_config(
    args: argparse.Namespace,
    env: Mapping[str, str] | None,
    out: TextIO,
    err: TextIO,
    stdin: TextIO,
) -> int | None:
    """Run what needs no configuration file yet; return its status.

    ``init`` writes the file. ``gui`` shows the setup page if there is no
    file. Any other command returns ``None`` and goes on.
    """
    if args.command == "init":
        return init_command(args, env, out, err, stdin)
    if (
        args.command == "gui"
        and getattr(args, "levels", None) is None
        and not first_run(args, env, out)
    ):
        return EXIT_OK
    return None


def first_run(
    args: argparse.Namespace,
    env: Mapping[str, str] | None,
    out: TextIO,
) -> bool:
    """Show the setup page if there is no configuration file yet.

    Returns:
        ``False`` if the user stopped before the file was written, so the
        command is over. ``True`` otherwise; after a setup, ``args`` holds
        the port and session that the GUI takes over.
    """
    config = args.config or config_path(env)
    if config.exists():
        return True

    def announce(url: str) -> None:
        # message-pattern: allow X1 scripts read the notice
        out.write(
            f"NOTICE: No configuration file yet. The setup page is at "
            f"'{url}'. The token in the URL works once. Press Ctrl-C to "
            "stop.\n"
        )
        out.flush()
        if not args.no_browser:
            webbrowser.open(url)

    outcome = serve_setup(config, args.port, announce)
    if outcome is None:
        out.write("OK: Stopped before a configuration was written.\n")
        return False
    args.config = config
    args.session, args.port = outcome
    return True


def init_command(
    args: argparse.Namespace,
    env: Mapping[str, str] | None,
    out: TextIO,
    err: TextIO,
    stdin: TextIO,
) -> int:
    """Write the first configuration; it needs no configuration to exist."""
    config = args.config or config_path(env)
    try:
        result = run_init(
            config,
            notes=args.init_notes,
            sources=args.sources,
            name=args.name,
            stdin=stdin,
            stdout=out,
        )
    except InitError as error:
        err.write(f"ERROR: {error}\n")
        return EXIT_ERROR
    except OSError as error:
        err.write(f"ERROR: {error}\n")
        return EXIT_ERROR
    out.write(f"OK: Wrote '{result.config}'.\n")
    out.write(f"notes: {result.notes}\n")
    out.write(f"files: {result.sources}\n")
    out.write("Next: run 'csarc-skypiea gui' to open the pages.\n")
    return EXIT_OK


def choose_target(
    args: argparse.Namespace,
    workspaces: Sequence[Workspace],
    folders: Sequence[Path],
) -> tuple[Sequence[Workspace], Sequence[Path]]:
    """Narrow the mounted workspaces to ``--target``, if it is given.

    Raises:
        WorkspaceError: The target is not one of the mounted workspaces.
    """
    target = getattr(args, "target", None)
    if target is None:
        return workspaces, folders
    for workspace, folder in zip(workspaces, folders, strict=True):
        if workspace.name == target:
            return [workspace], [folder]
    mounted = ", ".join(f"'{w.name}'" for w in workspaces)
    raise WorkspaceError(
        f"Target '{target}' is not mounted: a target is one of the mounted "
        f"workspaces. Use one of these: {mounted}."
    )


def notes_folder(
    workspace: Workspace, notes: Path | None, mounted: bool
) -> Path:
    """Return the notes folder a command reads for ``workspace``.

    ``--notes`` wins for one workspace; else the ``path`` of the workspace;
    else the current folder. With several mounted workspaces each uses its
    own ``path``, so none is guessed.

    Raises:
        WorkspaceError: The workspace has no usable folder.
    """
    if mounted and notes is not None:
        raise WorkspaceError(
            "'--notes' names one folder, but several workspaces are "
            "mounted: remove '--notes' and set 'path' on each workspace."
        )
    if not mounted and notes is not None:
        return notes
    folder = workspace.path
    if folder is None:
        if mounted:
            raise WorkspaceError(
                f"Workspace '{workspace.name}' has no 'path': a mounted "
                "workspace reads its own folder. Set 'path' in "
                f"[workspaces.{workspace.name}]."
            )
        return Path()
    if not folder.is_dir():
        raise WorkspaceError(
            f"The 'path' of workspace '{workspace.name}' is not a folder: "
            f"'{folder}'. Create the folder or fix 'path'."
        )
    return folder


def command_label(args: argparse.Namespace) -> str:
    """Return the command name, with its action when it has one."""
    action = getattr(args, "action", None)
    return f"{args.command} {action}" if action else str(args.command)


def run_mounted(
    args: argparse.Namespace,
    config: Config,
    workspaces: Sequence[Workspace],
    folders: Sequence[Path],
    out: TextIO,
    err: TextIO,
    client: HttpClient,
) -> int:
    """Run a read command on every mounted workspace.

    Each line of output starts with ``[<workspace>] ``. With ``--json`` the
    one document has a ``workspaces`` list with one document per workspace.
    """
    names = ", ".join(workspace.name for workspace in workspaces)
    if args.writes(args):
        err.write(
            f"ERROR: Several workspaces are mounted ({names}), and "
            f"'{command_label(args)}' writes: it needs a target, and none "
            "is guessed. Pass '--target NAME' with one of them.\n"
        )
        return EXIT_ERROR
    if not args.reads_mounted(args):
        err.write(
            f"ERROR: Several workspaces are mounted ({names}), but "
            f"'{command_label(args)}' acts on one workspace. Pass "
            "'--target NAME' with one of them.\n"
        )
        return EXIT_ERROR
    as_json = getattr(args, "json", False)
    documents: list[dict[str, Any]] = []
    if not as_json:
        # message-pattern: allow X1 scripts read the workspaces line
        out.write(f"workspaces: {names}\n")
    status = EXIT_OK
    for workspace, folder in zip(workspaces, folders, strict=True):
        ctx = Context(
            config,
            workspace,
            cast(TextIO, LabelledStream(out, workspace.name)),
            cast(TextIO, LabelledStream(err, workspace.name)),
            notes=folder,
            http=client,
            documents=documents if as_json else None,
        )
        status = max(status, run_handler(ctx, args))
    if as_json:
        for document in documents:
            document.pop("schema", None)
        combined = {"schema": JSON_SCHEMA, "workspaces": documents}
        out.write(
            json.dumps(combined, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n"
        )
    return status


def run_handler(ctx: Context, args: argparse.Namespace) -> int:
    """Run the command handler and turn its known errors into a status."""
    err = ctx.stderr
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
