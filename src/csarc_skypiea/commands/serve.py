"""The ``serve`` command: the read-only login service.

See :mod:`csarc_skypiea.service`: ``/health`` answers; every other path needs
the identity headers of the gateway and then answers from what the user may
see (:mod:`csarc_skypiea.service_view`), within the limits.
"""

import argparse
import contextlib

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.commands.service_content import describe
from csarc_skypiea.service import ServiceError, ServiceServer, settings
from csarc_skypiea.service_audit import AuditError, AuditLog, iter_records
from csarc_skypiea.service_content import ContentUpdater, WorkspaceUpdate
from csarc_skypiea.service_limits import Limiter
from csarc_skypiea.service_policy import roster_from_config
from csarc_skypiea.service_view import Catalog


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the address and port options."""
    parser.add_argument(
        "--listen",
        default=None,
        help="address to listen on; default: 'listen' of [service], "
        "else 127.0.0.1. Never every address.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="port; default: 'port' of [service], else 8080; 0 lets the "
        "system pick a free one",
    )
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="has no effect with identity 'trusted-headers': the service "
        "listens on loopback only",
    )


def content_updater(ctx: Context) -> ContentUpdater | None:
    """Return the updater for the mounted folders, or None when it is off.

    It is on only when ``content_interval`` is set in ``[service]``. It
    prints a line when a workspace fails or recovers, not at every check.
    """
    interval = ctx.config.service.content_interval
    if interval is None:
        return None
    mounted = ctx.mounted or ((ctx.workspace, ctx.notes),)

    def report(now: WorkspaceUpdate, before: WorkspaceUpdate | None) -> None:
        if not now.ok:
            if before is None or before.ok or before.reason != now.reason:
                ctx.err(f"WARNING: {describe(now)} The old content stays.")
        elif before is None or not before.ok or now.changed:
            ctx.out(f"NOTICE: {describe(now)}")

    return ContentUpdater(
        [(w.name, folder) for w, folder in mounted],
        ctx.config.service.content_branch,
        interval,
        on_result=report,
    )


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Start the service and serve until the operator stops it."""
    try:
        checked = settings(
            ctx.config.service,
            listen=args.listen,
            port=args.port,
            allow_non_loopback=args.allow_non_loopback,
        )
    except ServiceError as error:
        ctx.err(f"ERROR: {error}")
        return 1
    updater = content_updater(ctx)
    try:
        audit_path = ctx.config.service.audit_log
        audit = AuditLog(audit_path) if audit_path is not None else None
        limiter = Limiter(ctx.config.service.limits, log=audit)
        if audit_path is not None:
            limiter.seed(iter_records(audit_path))
        server = ServiceServer(
            checked,
            audit,
            roster_from_config(ctx.config)
            if ctx.config.service.roster is not None
            else None,
            Catalog(ctx.mounted or ((ctx.workspace, ctx.notes),)),
            limiter,
            (lambda: updater.status().stale) if updater is not None else None,
        )
    except AuditError as error:
        ctx.err(f"ERROR: {error}")
        return 1
    except OSError as error:
        ctx.err(
            f"ERROR: Cannot listen on '{checked.host}:{checked.port}': "
            f"{error.strerror}."
        )
        return 1
    try:
        if updater is not None:
            updater.start()
            ctx.out(
                "NOTICE: The content is updated from branch "
                f"'{ctx.config.service.content_branch}' every "
                f"{ctx.config.service.content_interval} seconds."
            )
        ctx.out(
            f"NOTICE: The service answers at '{server.url}'. Only '/health' "
            "answers without an identity; every other path needs the "
            "gateway headers and gets 401 without them. Press Ctrl-C to "
            "stop."
        )
        ctx.stdout.flush()
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        if updater is not None:
            updater.stop()
        server.server_close()
    ctx.out("OK: Stopped the service.")
    return 0


COMMAND = Command(
    name="serve",
    help="start the read-only login service",
    configure=configure,
    run=run,
    serves_mounted=True,
)
