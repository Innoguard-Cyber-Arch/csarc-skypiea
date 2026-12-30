"""The ``service-audit`` command: check the audit chain, print an anchor.

Both actions only read the audit file; they write nothing.
"""

import argparse
from pathlib import Path

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.service_audit import (
    AuditError,
    anchor_line,
    latest,
    parse_anchors,
    verify,
)


def _log_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--log",
        type=Path,
        default=None,
        help="the audit file; default: 'audit_log' of [service]",
    )


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the ``verify`` and ``anchor`` actions."""
    actions = parser.add_subparsers(dest="action", required=True)
    check = actions.add_parser(
        "verify",
        help="check every record of the chain, and the anchors if given",
    )
    _log_option(check)
    check.add_argument(
        "--anchors",
        type=Path,
        default=None,
        help="a file of anchor lines kept elsewhere; each must be in the "
        "chain, which shows a cut tail",
    )
    anchor = actions.add_parser(
        "anchor",
        help="print the anchor line of the latest record, to keep elsewhere",
    )
    _log_option(anchor)


def _log(ctx: Context, args: argparse.Namespace) -> Path | None:
    path = args.log or ctx.config.service.audit_log
    if path is None:
        ctx.err(
            "ERROR: No audit log is set. Set 'audit_log' in [service] or "
            "pass --log."
        )
    return path


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run ``verify`` or ``anchor``."""
    path = _log(ctx, args)
    if path is None:
        return 1
    if args.action == "anchor":
        return _anchor(ctx, path)
    return _verify(ctx, path, args.anchors)


def _anchor(ctx: Context, path: Path) -> int:
    try:
        record = latest(path)
    except AuditError as error:
        ctx.err(f"ERROR: {error}")
        return 1
    ctx.out(anchor_line(record))
    return 0


def _verify(ctx: Context, path: Path, anchors_file: Path | None) -> int:
    anchors = []
    if anchors_file is not None:
        try:
            anchors = parse_anchors(anchors_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, AuditError) as error:
            reason = getattr(error, "strerror", None) or str(error)
            ctx.err(f"ERROR: Cannot use the anchors '{anchors_file}': {reason}")
            return 1
    result = verify(path, anchors)
    if result.problem:
        ctx.err(
            f"ERROR: The audit chain '{path}' is not intact: {result.problem}."
        )
        return 1
    last = result.last.seq if result.last else 0
    ctx.out(
        f"OK: The audit chain holds {result.records} records, up to "
        f"number {last}; {result.anchors} anchors found in it."
    )
    return 0


COMMAND = Command(
    name="service-audit",
    help="check the audit chain of the login service, or print an anchor",
    configure=configure,
    run=run,
)
