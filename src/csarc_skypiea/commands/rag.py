"""The rag-manifest command: write the RAG sync manifest of a workspace."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.commands.base import Command, Context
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


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Write the manifest and print the change counts per knowledge base."""
    if ctx.workspace.rag is None:
        ctx.out(
            f"NOTICE: Workspace '{ctx.workspace.name}' has no 'rag' "
            "settings, so no manifest was written."
        )
        return 0
    try:
        previous = None
        if args.previous is not None:
            previous = read_previous(
                _read_json(args.previous), ctx.workspace.name
            )
        cards = CardRepository(ctx.notes).load_all()
        notes, problems = load_notes(ctx.notes)
        if problems:
            raise ManifestError(problems)
        manifest = build_manifest(
            ctx.workspace, notes, cards, ctx.notes, previous
        )
    except ManifestError as error:
        ctx.err(f"ERROR: {error}")
        for problem in error.problems:
            # message-pattern: allow X5 one line of the manifest report
            ctx.err(f"  {problem}")
        return 1
    _write(args.output, dump_manifest(manifest))
    for entry in manifest["collections"]:
        changes = entry["changes"]
        ctx.out(
            f"OK: Knowledge base '{entry['name']}' has "
            f"{len(entry['documents'])} documents: "
            f"{len(changes['add'])} to add, {len(changes['update'])} to "
            f"update, {len(changes['delete'])} to delete."
        )
    ctx.out(f"OK: Wrote the RAG manifest to '{args.output}'.")
    return 0


COMMAND = Command(
    "rag-manifest",
    "write the RAG sync manifest of the workspace",
    configure,
    run,
)
