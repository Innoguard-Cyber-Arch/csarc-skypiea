"""The setup page that ``csarc-skypiea gui`` shows when there is no config.

The page asks for the folder of the notes and the folder of the original
files, and writes the same configuration as ``init``
(:mod:`csarc_skypiea.setup`). It is served by the same checks as the GUI
(:class:`~csarc_skypiea.gui.server.LocalServer`): the one-time token, the
session cookie, the ``Host`` and ``Origin`` headers and a JSON body. It
exists only while no configuration file does, takes no credential, and
never changes a file that exists.

After the write, the server stops and the GUI starts on the same port with
the same session, so the open page signs in again by itself.
"""

import threading
from collections.abc import Callable, Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Any, override

from csarc_skypiea.gui.server import (
    CONTENT_TYPES,
    NOT_FOUND,
    GuiHandler,
    LocalServer,
    Session,
)
from csarc_skypiea.setup import (
    DEFAULT_NAME,
    DEFAULT_NOTES,
    DEFAULT_SOURCES,
    InitError,
    InitResult,
    init_config,
)

ENDPOINT = "setup"
INDEX = "setup.html"


def folder(body: dict[str, Any], key: str) -> Path:
    """Return the absolute folder in ``body[key]``.

    Raises:
        InitError: The value is missing, is not text, or is not absolute
            (a leading ``~`` counts as absolute).
    """
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InitError(f"Give the '{key}' folder.")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise InitError(
            f"The '{key}' folder must be a full path (it starts with '/' "
            f"or '~'), not '{value.strip()}'."
        )
    return path


class SetupServer(LocalServer):
    """The setup page server; it stops after the configuration is written."""

    def __init__(self, config: Path, port: int = 0) -> None:
        """Bind ``127.0.0.1:port``; ``config`` is the file to write."""
        self.config = config
        self.result: InitResult | None = None
        super().__init__(SetupHandler, port, index=INDEX)


class SetupHandler(GuiHandler):
    """Answer the setup page; the checks are those of the GUI."""

    server: SetupServer  # ty: ignore[incompatible-attribute-override]

    @override
    def _route(self, path: str, query: Mapping[str, list[str]]) -> None:
        if path == "/":
            self._send(HTTPStatus.OK, self.server.index, CONTENT_TYPES[".html"])
        elif path == "/api/setup":
            self._json(
                {
                    "config": str(self.server.config),
                    "notes": DEFAULT_NOTES,
                    "sources": DEFAULT_SOURCES,
                }
            )
        elif path in ("/static/setup.js", "/static/style.css"):
            self._static(path.removeprefix("/static/"))
        else:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)

    @override
    def _write(self, endpoint: str, body: dict[str, Any]) -> None:
        if endpoint != ENDPOINT or self.server.result is not None:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        try:
            result = init_config(
                self.server.config,
                notes=folder(body, "notes"),
                sources=folder(body, "sources"),
                name=DEFAULT_NAME,
            )
        except InitError as error:
            self._error(HTTPStatus.BAD_REQUEST, str(error))
            return
        except OSError as error:
            self._error(
                HTTPStatus.BAD_REQUEST,
                f"The folders could not be made: {error.strerror or error}.",
            )
            return
        self.server.result = result
        self._json({"ok": True})
        # 'shutdown' waits for the serve loop, which runs in another
        # thread, so it must not run in this request's thread.
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def serve_setup(
    config: Path, port: int, announce: Callable[[str], None]
) -> tuple[Session, int] | None:
    """Show the setup page until the configuration is written.

    Args:
        config: The configuration file to write.
        port: The port on 127.0.0.1; 0 lets the system choose one.
        announce: Called once with the URL of the page.

    Returns:
        The session and the port to give to the GUI, or ``None`` if the
        user stopped before the configuration was written.
    """
    server = SetupServer(config, port)
    try:
        announce(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return None
        if server.result is None:
            return None
        return server.session, server.port
    finally:
        server.server_close()
