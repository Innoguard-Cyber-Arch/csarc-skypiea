"""The ``service-limits`` command: show the limits and what was taken.

It only reads the configuration and the audit file; it writes nothing.
"""

import argparse
import time
from dataclasses import fields

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.service_audit import AuditError, iter_records
from csarc_skypiea.service_limits import daily_counts

LABELS = {
    "user_per_minute": "requests per user per minute",
    "global_per_minute": "requests of all users per minute",
    "user_concurrent": "requests per user in progress",
    "global_concurrent": "requests of all users in progress",
    "max_bytes": "bytes of one answer",
    "stream_seconds": "seconds to send one answer",
    "original_daily": "originals per user in 24 hours",
}


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the ``show`` action."""
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser(
        "show",
        help="print the limits in force and the originals each user took "
        "in the last 24 hours",
    )


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run ``show``."""
    limits = ctx.config.service.limits
    ctx.out("Limits in force:")
    for each in fields(limits):
        ctx.out(f"  {LABELS[each.name]}: {getattr(limits, each.name)}")
    path = ctx.config.service.audit_log
    if path is None:
        ctx.out("No audit log is set, so there is no count of originals.")
        return 0
    try:
        counts = daily_counts(iter_records(path), time.time())
    except AuditError as error:
        ctx.err(f"ERROR: {error}")
        return 1
    if not counts:
        ctx.out("No original was provided in the last 24 hours.")
        return 0
    ctx.out("Originals provided in the last 24 hours:")
    for who in sorted(counts):
        left = max(0, limits.original_daily - counts[who])
        ctx.out(f"  {who}: {counts[who]} taken, {left} left")
    return 0


COMMAND = Command(
    name="service-limits",
    help="show the limits of the login service and what each user took",
    configure=configure,
    run=run,
)
