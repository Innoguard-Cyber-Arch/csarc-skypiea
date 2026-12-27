"""The ``gui`` command: browse the workspaces in a local web page.

Several mounted workspaces (repeated ``--workspace``, or the
``default_workspaces`` of the configuration) are all served by one page.
"""

import argparse
import contextlib
import webbrowser

from csarc_skypiea.commands.base import Command, Context
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.server import GuiServer


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the port and browser options."""
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="port on 127.0.0.1; default: a free port that the system picks",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="print the URL but do not open the default browser",
    )


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Serve the GUI of the notes repository until the user stops it."""
    mounted = ctx.mounted or ((ctx.workspace, ctx.notes),)
    data = [GuiData(ctx.config, w, folder, ctx.err) for w, folder in mounted]
    server = GuiServer(data[0], port=args.port, others=data[1:])
    try:
        ctx.out(
            f"NOTICE: The GUI is at '{server.url}'. "
            "The token in the URL works once. Press Ctrl-C to stop."
        )
        ctx.stdout.flush()
        if not args.no_browser:
            webbrowser.open(server.url)
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        server.server_close()
    ctx.out("OK: Stopped the GUI.")
    return 0


COMMAND = Command(
    name="gui",
    help="browse the workspace in a local web page, with guarded writes",
    configure=configure,
    run=run,
    serves_mounted=True,
)
