"""The rag-manifest command: write the RAG sync manifest of a workspace."""

import argparse
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    always,
)
from csarc_skypiea.notes import load_notes
from csarc_skypiea.rag import (
    ManifestError,
    build_manifest,
    dump_manifest,
    read_previous,
)


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the rag-manifest arguments."""
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="file to write the manifest to; it can be the --previous file",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        help="manifest from the last run; documents missing now are listed "
        "as deleted. Without it, every document is listed as added",
    )
    add_json_option(parser)


@dataclass(frozen=True)
class KnowledgeBaseChanges:
    """The change counts of one knowledge base in the manifest."""

    name: str
    documents: int
    add: int
    update: int
    delete: int


@dataclass(frozen=True)
class RagManifestResult:
    """What ``rag-manifest`` wrote.

    Attributes:
        written: False when the workspace has no ``rag`` settings; then
            nothing was written and ``output`` is ``None``.
        output: The manifest file, as given with ``--output``.
        collections: The change counts per knowledge base.
    """

    written: bool
    output: str | None
    collections: list[KnowledgeBaseChanges]


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ManifestError(
            [f"previous manifest '{path}': not JSON: {error.msg}"]
        ) from None


def _write(path: Path, text: str) -> None:
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_manifest(
    ctx: Context, output: Path, previous_path: Path | None
) -> RagManifestResult:
    """Write the manifest of the workspace to ``output``.

    Raises:
        ManifestError: The previous manifest, a card, or a note is not
            valid; nothing was written.
    """
    if ctx.workspace.rag is None:
        return RagManifestResult(written=False, output=None, collections=[])
    previous = None
    if previous_path is not None:
        previous = read_previous(_read_json(previous_path), ctx.workspace.name)
    cards = CardRepository(ctx.notes).load_all()
    notes, problems = load_notes(ctx.notes)
    if problems:
        raise ManifestError(problems)
    manifest = build_manifest(ctx.workspace, notes, cards, ctx.notes, previous)
    _write(output, dump_manifest(manifest))
    collections = []
    for entry in manifest["collections"]:
        changes = entry["changes"]
        collections.append(
            KnowledgeBaseChanges(
                name=entry["name"],
                documents=len(entry["documents"]),
                add=len(changes["add"]),
                update=len(changes["update"]),
                delete=len(changes["delete"]),
            )
        )
    return RagManifestResult(
        written=True, output=str(output), collections=collections
    )


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Write the manifest and print the change counts per knowledge base."""
    try:
        result = write_manifest(ctx, args.output, args.previous)
    except ManifestError as error:
        ctx.err(f"ERROR: {error}")
        for problem in error.problems:
            # message-pattern: allow X5 one line of the manifest report
            ctx.err(f"  {problem}")
        return 1
    if args.json:
        ctx.json(result)
        return 0
    if not result.written:
        ctx.out(
            f"NOTICE: Workspace '{ctx.workspace.name}' has no 'rag' "
            "settings, so no manifest was written."
        )
        return 0
    for entry in result.collections:
        ctx.out(
            f"OK: Knowledge base '{entry.name}' has "
            f"{entry.documents} documents: "
            f"{entry.add} to add, {entry.update} to "
            f"update, {entry.delete} to delete."
        )
    ctx.out(f"OK: Wrote the RAG manifest to '{args.output}'.")
    return 0


COMMAND = Command(
    "rag-manifest",
    "write the RAG sync manifest of the workspace",
    configure,
    run,
    writes=always,
)
