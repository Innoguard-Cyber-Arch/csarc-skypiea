"""The ``export-public`` command: list what may go to the public tier.

Only ``--dry-run`` exists for now: the command lists what the public filter
allows and rejects, each with its reasons, and writes no file. The output
holds work IDs, version IDs, note paths relative to the notes repository,
and island codes; it holds no local path.
"""

import argparse

from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    always,
)
from csarc_skypiea.public_filter import FilterResult, public_filter


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the export-public arguments."""
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list what the public tier allows and rejects, with the reasons; "
        "writes no file (the only mode so far)",
    )
    add_json_option(parser)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Print the allowed and rejected items with their reasons."""
    if not args.dry_run:
        ctx.err(
            "ERROR: Only '--dry-run' is available: no export is written "
            "yet. Add '--dry-run' to list what the public tier allows."
        )
        return 1
    result = public_filter(ctx.notes)
    if args.json:
        ctx.json(result)
        return 0
    _print(ctx, result)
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
    help="list what may go to the public tier, with reasons (--dry-run)",
    configure=configure,
    run=run,
    reads_mounted=always,
)
