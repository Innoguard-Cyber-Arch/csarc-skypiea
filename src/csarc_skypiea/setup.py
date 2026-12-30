"""The ``init`` command: write a first configuration from two answers.

A personal user needs two answers: the folder of the notes and the folder of
the original files. ``init`` turns them into a configuration file with one
workspace, the four default levels and one local primary store. It writes no
credential and no S3 store; those are added by hand when files are shared
online.

The generated text is checked with the normal loader before anything is
written, and an existing file is never overwritten.
"""

import json
import os
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from csarc_skypiea.config import ConfigError, parse_config

DEFAULT_LEVELS = ("public", "personal", "private", "secret")
DEFAULT_NAME = "me"
DEFAULT_NOTES = "~/csarc-skypiea/notes"
DEFAULT_SOURCES = "~/csarc-skypiea/sources"


class InitError(Exception):
    """``init`` cannot do what was asked; the message says what to change."""


@dataclass(frozen=True)
class InitResult:
    """What ``init`` wrote.

    Attributes:
        config: The configuration file.
        notes: The notes folder.
        sources: The folder of the original files.
        name: The workspace name.
    """

    config: Path
    notes: Path
    sources: Path
    name: str


def check_folders(notes: Path, sources: Path) -> None:
    """Refuse two folders that would mix the notes with the original files.

    Raises:
        InitError: The folders are the same, or one is inside the other.
    """
    if notes == sources or notes in sources.parents or sources in notes.parents:
        raise InitError(
            "The folder of the notes and the folder of the original files "
            "must be two separate folders, neither inside the other: "
            "the original files do not belong in the notes repository."
        )


def _quote(text: str) -> str:
    """Return ``text`` as a TOML basic string."""
    return json.dumps(text, ensure_ascii=False)


def render_config(
    name: str, notes: Path, sources: Path, levels: Sequence[str]
) -> str:
    """Return the configuration text for one workspace and one local store."""
    store = f"{name}-local"
    level_list = ", ".join(_quote(level) for level in levels)
    return (
        "# Written by 'csarc-skypiea init'. Edit it by hand to add stores.\n"
        f"default_workspace = {_quote(name)}\n"
        "\n"
        f"[workspaces.{name}]\n"
        f"classification = [{level_list}]\n"
        f"path = {_quote(str(notes))}\n"
        f"stores = [{_quote(store)}]\n"
        "\n"
        f"[stores.{store}]\n"
        'kind = "local"\n'
        f"path = {_quote(str(sources))}\n"
        f"max_level = {_quote(levels[-1])}\n"
        "primary = true\n"
    )


def ask(question: str, default: str, stdin: TextIO, stdout: TextIO) -> str:
    """Ask one question; an empty answer is the default."""
    stdout.write(f"{question} [{default}]: ")
    stdout.flush()
    answer = stdin.readline().strip()
    return answer or default


def init_config(
    config: Path,
    *,
    notes: Path,
    sources: Path,
    name: str = DEFAULT_NAME,
    levels: Sequence[str] = DEFAULT_LEVELS,
) -> InitResult:
    """Write the configuration file and create the two folders.

    Raises:
        InitError: The file exists, or the generated text is not a valid
            configuration (for example a bad workspace name).
    """
    if config.exists():
        raise InitError(
            f"Configuration file '{config}' already exists: it was not "
            "changed. Edit it by hand, or write a new one elsewhere with "
            "'csarc-skypiea --config <file> init'."
        )
    # An absolute path with no '..': a relative one would depend on where a
    # later command runs. Links are not followed.
    notes = Path(os.path.abspath(notes.expanduser()))
    sources = Path(os.path.abspath(sources.expanduser()))
    check_folders(notes, sources)
    text = render_config(name, notes, sources, levels)
    try:
        parse_config(tomllib.loads(text), config)
    except (ConfigError, tomllib.TOMLDecodeError) as error:
        raise InitError(
            f"The configuration for workspace name '{name}' is not valid: "
            f"{error}. Use a name of letters, digits, '-' and '_'."
        ) from None
    notes.mkdir(parents=True, exist_ok=True)
    sources.mkdir(parents=True, exist_ok=True)
    config.parent.mkdir(parents=True, exist_ok=True)
    # 'x' refuses to open an existing file, so a race cannot overwrite one.
    try:
        with config.open("x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError:
        raise InitError(
            f"Configuration file '{config}' already exists: it was not "
            "changed. Edit it by hand, or write a new one elsewhere with "
            "'csarc-skypiea --config <file> init'."
        ) from None
    return InitResult(config, notes, sources, name)


def run_init(
    config: Path,
    *,
    notes: Path | None,
    sources: Path | None,
    name: str,
    stdin: TextIO,
    stdout: TextIO,
) -> InitResult:
    """Ask for what is missing, then write the configuration.

    Without a terminal, a missing answer is an error that names the flag;
    nothing waits for input that cannot come.

    Raises:
        InitError: A flag is missing without a terminal, or the file cannot
            be written.
    """
    interactive = stdin.isatty()
    if notes is None or sources is None:
        if not interactive:
            missing = [
                flag
                for flag, value in (("--notes", notes), ("--sources", sources))
                if value is None
            ]
            raise InitError(
                f"Not enough answers: pass {' and '.join(missing)}, or run "
                "'init' in a terminal to be asked."
            )
        if notes is None:
            notes = Path(
                ask("Folder for your notes", DEFAULT_NOTES, stdin, stdout)
            )
        if sources is None:
            sources = Path(
                ask(
                    "Folder for the original files (PDFs)",
                    DEFAULT_SOURCES,
                    stdin,
                    stdout,
                )
            )
    return init_config(config, notes=notes, sources=sources, name=name)
