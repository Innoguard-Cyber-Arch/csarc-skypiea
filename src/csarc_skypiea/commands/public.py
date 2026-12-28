"""The ``export-public`` command: list or write the public tier.

``--dry-run`` lists what the public filter allows and rejects, each with its
reasons, and writes no file. The output holds work IDs, version IDs, note
paths relative to the notes repository, and island codes; it holds no local
path.

``--out FOLDER`` writes the allowed content as static files; see
:mod:`csarc_skypiea.public_export`. It needs no network. The summary it
prints names the allowed files only: it says nothing about rejected items.
"""

import argparse
from datetime import date
from pathlib import Path

from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    always,
)
from csarc_skypiea.public_export import ExportError, export_public
from csarc_skypiea.public_filter import FilterResult, public_filter


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the export-public arguments."""
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list what the public tier allows and rejects, with the reasons; "
        "writes no file",
    )
    parser.add_argument(
        "--out",
        type=Path,
        metavar="FOLDER",
        help="write the allowed content as static files into FOLDER; the "
        "folder must be empty or not exist",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="with --out: replace an earlier export, removing only the files "
        "its manifest lists",
    )
    parser.add_argument(
        "--generated-date",
        metavar="YYYY-MM-DD",
        help="with --out: the data generation date to show (default today); "
        "the same date gives a byte-identical export",
    )
    add_json_option(parser)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Print the allowed and rejected items with their reasons."""
    if args.dry_run and args.out is not None:
        ctx.err("ERROR: Use '--dry-run' or '--out', not both.")
        return 1
    if args.out is None:
        if args.replace:
            ctx.err("ERROR: '--replace' needs '--out'. Add '--out FOLDER'.")
            return 1
        if args.generated_date:
            ctx.err(
                "ERROR: '--generated-date' needs '--out'. Add '--out FOLDER'."
            )
            return 1
        if not args.dry_run:
            ctx.err(
                "ERROR: Nothing to do. Add '--out FOLDER' to write the "
                "public tier, or '--dry-run' to list what it allows."
            )
            return 1
    else:
        return _export(ctx, args)
    result = public_filter(ctx.notes)
    if args.json:
        ctx.json(result)
        return 0
    _print(ctx, result)
    return 0


def _export(ctx: Context, args: argparse.Namespace) -> int:
    generated = args.generated_date
    if generated is not None:
        try:
            if date.fromisoformat(generated).isoformat() != generated:
                raise ValueError(generated)
        except ValueError:
            ctx.err(
                f"ERROR: '--generated-date {generated}' is not a date. Use "
                "YYYY-MM-DD, for example 2026-12-28."
            )
            return 1
    local = [
        str(path)
        for store in ctx.stores()
        for path in (getattr(store, "path", None),)
        if path
    ]
    try:
        written = export_public(
            ctx.notes,
            ctx.workspace,
            args.out,
            replace=args.replace,
            generated=generated,
            local_paths=local,
        )
    except ExportError as error:
        ctx.err(str(error))
        return 1
    ctx.out(f"exported {len(written)} files; the last one lists them.")
    return 0


def _print(ctx: Context, result: FilterResult) -> None:
    ctx.out(f"allowed ({len(result.allowed)}):")
    for item in result.allowed:
        ctx.out(f"  {item.kind} {item.id}: {'; '.join(item.reasons)}")
    ctx.out(f"rejected ({len(result.rejected)}):")
    for item in result.rejected:
        ctx.out(f"  {item.kind} {item.id}: {'; '.join(item.reasons)}")


COMMAND = Command(
    name="export-public",
    help="list (--dry-run) or write (--out) the public tier",
    configure=configure,
    run=run,
    reads_mounted=always,
)
