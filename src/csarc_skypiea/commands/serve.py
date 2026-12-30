"""The ``serve`` command: the read-only login service.

Only the skeleton for now (see :mod:`csarc_skypiea.service`): ``/health``
answers, every other path asks for a credential from the gateway.
"""

import argparse
import contextlib

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.service import ServiceError, ServiceServer, settings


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
        help="listen on an address that is not loopback; keep it behind "
        "the gateway",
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
    try:
        server = ServiceServer(checked)
    except OSError as error:
        ctx.err(
            f"ERROR: Cannot listen on '{checked.host}:{checked.port}': "
            f"{error.strerror}."
        )
        return 1
    try:
        ctx.out(
            f"NOTICE: The service answers at '{server.url}'. Only '/health' "
            "answers without a credential; every other path gets 401 until "
            "the gateway check is built. Press Ctrl-C to stop."
        )
        ctx.stdout.flush()
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        server.server_close()
    ctx.out("OK: Stopped the service.")
    return 0


COMMAND = Command(
    name="serve",
    help="start the read-only login service (skeleton: /health only)",
    configure=configure,
    run=run,
)
