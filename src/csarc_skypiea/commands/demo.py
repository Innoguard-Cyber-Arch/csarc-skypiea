"""The ``demo`` command: preview, pack, check and publish the public demo.

See :mod:`csarc_skypiea.public_demo`. No action creates a release, and only
``publish`` changes anything outside this computer, through the program that
``--apply`` names. No option skips a check.
"""

import argparse
import sys
import tempfile
from pathlib import Path

from csarc_skypiea import public_demo
from csarc_skypiea.commands.base import Command, Context, common_options
from csarc_skypiea.public_export import ExportError


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the demo actions."""
    actions = parser.add_subparsers(dest="action", required=True)

    def action(name: str, text: str) -> argparse.ArgumentParser:
        return actions.add_parser(name, help=text, parents=[common_options()])

    preview = action("preview", "export the latest notes for review")
    preview.add_argument("--out", type=Path, required=True, metavar="FOLDER")
    preview.add_argument("--generated-date", default="", metavar="YYYY-MM-DD")
    pack = action("pack", "write the tar and release notes of a preview")
    pack.add_argument("--export", type=Path, required=True, metavar="FOLDER")
    pack.add_argument("--out", type=Path, required=True, metavar="FILE.tar")
    pack.add_argument("--notes-file", type=Path, required=True, metavar="FILE")
    pack.add_argument("--tool-commit", required=True, metavar="SHA")
    check = action("check", "verify a release; publishes nothing")
    publish = action("publish", "verify a release, ask, then apply it")
    for parser_ in (check, publish):
        parser_.add_argument("--tag", required=True)
        parser_.add_argument("--sha256", required=True)
        parser_.add_argument("--repository-id", type=int, required=True)
    publish.add_argument(
        "--apply",
        type=Path,
        required=True,
        metavar="PROGRAM",
        help="your own deploy program, kept outside this repository; it gets "
        "the verified folder as its only argument",
    )


def confirm(question: str) -> str:
    """Ask the owner in a terminal; a pipe cannot answer."""
    if not sys.stdin.isatty():
        raise public_demo.DemoError(
            "ERROR: 'demo publish' needs a terminal for the last question. Run "
            "it yourself in a terminal."
        )
    return input(question)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run one demo action."""
    notes = public_demo.Notes(
        ctx.notes,
        ctx.workspace,
        tuple(
            str(path)
            for store in ctx.stores()
            for path in (getattr(store, "path", None),)
            if path
        ),
    )
    try:
        ACTIONS[args.action](ctx, args, notes)
    except ExportError as error:
        ctx.err(str(error))
        return 1
    return 0


def _preview(
    ctx: Context, args: argparse.Namespace, notes: public_demo.Notes
) -> None:
    found = public_demo.preview(notes, args.out, args.generated_date)
    ctx.out(f"content commit: {found['content_commit']}")
    ctx.out(f"allowed ({len(found['allowed'])}):")
    for item in found["allowed"]:
        ctx.out(f"  {item['kind']} {item['id']}")
    ctx.out(f"export-manifest.json SHA-256: {found['export_manifest_sha256']}")
    ctx.out("NOTICE: Review every file, then run 'demo pack'.")


def _pack(
    ctx: Context, args: argparse.Namespace, notes: public_demo.Notes
) -> None:
    public_demo.require_outside(args.notes_file)
    if args.notes_file.exists():
        raise public_demo.DemoError(
            f"ERROR: '{args.notes_file.name}' exists. Use a new file name."
        )
    digest, body = public_demo.pack(
        notes, args.export, args.out, args.tool_commit
    )
    args.notes_file.write_text(body, encoding="utf-8")
    ctx.out(f"tar SHA-256: {digest}")


def _release(args: argparse.Namespace) -> public_demo.Release:
    return public_demo.Release(args.tag, args.sha256, args.repository_id)


def _check(
    ctx: Context, args: argparse.Namespace, notes: public_demo.Notes
) -> None:
    with tempfile.TemporaryDirectory(prefix="skypiea-check-") as scratch:
        commit = public_demo.check(
            notes, _release(args), Path(scratch) / "site"
        )
    ctx.out(f"OK: The release '{args.tag}' passed every check at '{commit}'.")


def _publish(
    ctx: Context, args: argparse.Namespace, notes: public_demo.Notes
) -> None:
    public_demo.publish(notes, _release(args), args.apply, confirm)
    ctx.out(f"OK: The apply program published the release '{args.tag}'.")


ACTIONS = {
    "preview": _preview,
    "pack": _pack,
    "check": _check,
    "publish": _publish,
}

COMMAND = Command(
    name="demo",
    help="preview, pack, check or publish the public demo",
    configure=configure,
    run=run,
)
