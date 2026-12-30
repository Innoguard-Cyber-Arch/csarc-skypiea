"""The local HTTP server of the GUI.

The server is for one person on one computer. Each control below blocks
one way that another web page could read the workspace through the browser:

- The socket binds ``127.0.0.1`` only, so other computers cannot connect.
- Each run makes a new token. The URL that opens the browser carries it.
  The first request with the token gets an ``HttpOnly``, ``SameSite=Strict``
  session cookie and a redirect to the same path without the token. After
  that, the token does not work again. Every other request needs the
  cookie, so a cross-site page cannot send an authenticated request.
- A request whose ``Host`` header is not ``127.0.0.1:<port>`` or
  ``localhost:<port>`` is rejected, which stops DNS rebinding.
- Every response carries a Content-Security-Policy that allows only
  same-origin resources, plus the hash of the inline import map.
- Reads come from :class:`~csarc_skypiea.gui.data.GuiData`, which writes
  no file and runs no git.
- A write is a ``POST`` to ``/api/write/<endpoint>``; see
  :mod:`csarc_skypiea.gui.write`. It passes every check below, in this
  order, before any file is touched: the ``Host`` header (403), the session
  cookie (403; the one-time token is not a session), exactly one ``Origin``
  that is this server (403; a missing one is refused too, so a cross-site
  page cannot write), ``Content-Type: application/json`` (415), and a JSON
  object body of at most 64 KiB (400, 411, 413). The target workspace comes
  from the request, and with several workspaces it must be named. A path
  that leaves the notes folder by ``..`` or a symbolic link is refused
  (403). A write is validated before it is saved, so an invalid request
  changes no file (400). The server never runs ``git``, never commits or
  pushes, and never opens a pull request: the answer lists the changed
  files and the user commits them. ``PUT``, ``PATCH`` and ``DELETE`` are
  rejected.
- A stored file is served only if a source card of the workspace lists it.
  Only a PDF opens in the browser; any other file is a download, so a
  stored HTML page cannot run in the origin of the GUI.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import parse_qs, quote, unquote, urlsplit

from csarc_skypiea.cards import CardError
from csarc_skypiea.gui.data import PDF, FileRef, GuiData, NotFoundError
from csarc_skypiea.gui.documents import ENDPOINTS as DOCUMENT_ENDPOINTS
from csarc_skypiea.gui.documents import DocumentService
from csarc_skypiea.gui.files import files_document
from csarc_skypiea.gui.locations import locations_document
from csarc_skypiea.gui.mounts import Mounts, TreeDeniedError
from csarc_skypiea.gui.write import WriteError, write
from csarc_skypiea.islands import CARD_ID, IslandError
from csarc_skypiea.store import StoreError
from csarc_skypiea.topics import TopicsError

LOOPBACK = "127.0.0.1"
STATIC = Path(__file__).with_name("static")
STATIC_PREFIX = "/static/"
COOKIE_PREFIX = "skypiea_gui_"
IMPORT_MAP = re.compile(r'<script type="importmap">(.*?)</script>', re.DOTALL)
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
}
DENIED = (
    "Forbidden: the request has no valid token or session cookie. "
    "Open the URL that 'csarc-skypiea gui' printed, or start it again.\n"
)
BAD_HOST = (
    "Forbidden: the Host header is not this server. "
    "Open the URL that 'csarc-skypiea gui' printed.\n"
)
BAD_ORIGIN = (
    "Forbidden: the request has no Origin header, or it is not this "
    "server. Send writes from the GUI page.\n"
)
NOT_JSON = "Unsupported media type: send 'Content-Type: application/json'.\n"
METHODS = "Method not allowed: the GUI accepts GET and POST only.\n"
WRITE_PREFIX = "/api/write/"
# The largest request body of a write; every write is a few short fields.
MAX_BODY = 64 * 1024
NOT_FOUND = "Not found.\n"
# A 500 body never holds the error text: it can name local paths. The
# terminal that runs the server gets the details.
SERVER_ERROR = (
    "Internal error: the GUI could not read the data. "
    "Read the terminal that runs 'csarc-skypiea gui'.\n"
)
# A stored file gets its own policy: it loads nothing, and no page can
# frame it.
FILE_POLICY = "default-src 'none'; frame-ancestors 'none'"
# ASCII digits only, and at most 18 of them, so every value fits a seek.
# A longer value does not match, and the whole file is sent.
RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})")
CHUNK = 64 * 1024


class UnsatisfiableRangeError(ValueError):
    """The requested byte range is outside the file."""


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Return the first and last byte that a ``Range`` header asks for.

    Returns:
        The inclusive range, or None to send the whole file: there is no
        header, or the header is not one range of bytes.

    Raises:
        UnsatisfiableRangeError: The range starts after the end of the file.
    """
    match = RANGE.fullmatch((header or "").strip())
    if match is None or match[0] == "bytes=-":
        return None
    first, last = match[1], match[2]
    if not first:
        suffix = int(last)
        if suffix == 0 or size == 0:
            raise UnsatisfiableRangeError(header)
        return max(0, size - suffix), size - 1
    start = int(first)
    if last and int(last) < start:
        return None
    if start >= size:
        raise UnsatisfiableRangeError(header)
    return start, min(int(last) if last else size - 1, size - 1)


def content_security_policy(index: bytes) -> str:
    """Return the Content-Security-Policy for the pages of ``index``.

    Scripts come only from this origin. The one inline script, the import
    map, is allowed by its sha256 hash.

    Raises:
        ValueError: ``index`` has no import map.
    """
    match = IMPORT_MAP.search(index.decode("utf-8"))
    if match is None:
        raise ValueError(
            "index.html has no import map: the policy needs its hash. "
            "Add the '<script type=\"importmap\">' element."
        )
    digest = hashlib.sha256(match.group(1).encode("utf-8")).digest()
    script_hash = base64.b64encode(digest).decode("ascii")
    return "; ".join(
        (
            "default-src 'self'",
            f"script-src 'self' 'sha256-{script_hash}'",
            "style-src 'self'",
            "img-src 'self'",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'none'",
        )
    )


class Session:
    """The token of one run and the session cookie that replaces it."""

    def __init__(self) -> None:
        """Make a new random token and cookie value."""
        self.token = secrets.token_urlsafe(32)
        self.cookie = secrets.token_urlsafe(32)
        self._spent = False
        self._lock = threading.Lock()

    def redeem(self, token: str) -> bool:
        """Return whether ``token`` is valid, and spend it if it is."""
        with self._lock:
            if self._spent or not _same(token, self.token):
                return False
            self._spent = True
            return True

    def accepts(self, cookie: str) -> bool:
        """Return whether ``cookie`` is the session cookie value."""
        return _same(cookie, self.cookie)


# A redirect target: one path on this server, with an optional query and
# fragment, written only with URL-safe characters.
SAFE_LOCATION = re.compile(r"/(?![/\\])[A-Za-z0-9._~!$&'()*+,;=:@%/?#-]*")


def _same_origin_path(location: str) -> str:
    r"""Return ``location`` if it stays on this server, otherwise ``/``.

    A path that starts with ``//`` or ``/\`` would send the browser to
    another host, and a control character could split the header.
    """
    return location if SAFE_LOCATION.fullmatch(location) else "/"


def _unsafe(part: str) -> bool:
    """Return whether one part of a static path could leave the folder."""
    return part in ("", ".", "..") or any(c in part for c in "\\\0")


def _same(given: str, expected: str) -> bool:
    """Compare two secrets in constant time."""
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class LocalServer(ThreadingHTTPServer):
    """A server bound to ``127.0.0.1`` with the token, cookie and CSP checks.

    The GUI and the first-run setup page both use it, so both pass the
    same checks before they answer.
    """

    daemon_threads = True

    def __init__(
        self,
        handler: type[BaseHTTPRequestHandler],
        port: int = 0,
        *,
        index: str = "index.html",
        session: Session | None = None,
    ) -> None:
        """Bind ``127.0.0.1:port``; port 0 lets the system choose one.

        ``handler`` answers the requests. ``index`` is the page of ``/``.
        ``session`` keeps the token and cookie of an earlier server on the
        same port, so that the page the browser has open stays signed in.
        """
        self.session = Session() if session is None else session
        self.index = (STATIC / index).read_bytes()
        self.csp = content_security_policy(self.index)
        super().__init__((LOOPBACK, port), handler)
        self.port = int(self.server_address[1])

    @property
    def url(self) -> str:
        """Return the URL that opens the GUI, with the token."""
        return f"http://{LOOPBACK}:{self.port}/?token={self.session.token}"

    @property
    def cookie_name(self) -> str:
        """Return the cookie name; it holds the port.

        Browsers do not separate cookies by port, so two GUI servers need
        two names.
        """
        return f"{COOKIE_PREFIX}{self.port}"

    def allows_host(self, host: str) -> bool:
        """Return whether ``host`` names this server."""
        return host in (f"{LOOPBACK}:{self.port}", f"localhost:{self.port}")

    def allows_origin(self, origin: str) -> bool:
        """Return whether ``origin`` is a page of this server."""
        return origin in (
            f"http://{LOOPBACK}:{self.port}",
            f"http://localhost:{self.port}",
        )


class GuiServer(LocalServer):
    """The GUI server for one workspace, bound to ``127.0.0.1``."""

    def __init__(
        self,
        data: GuiData,
        port: int = 0,
        *,
        others: Sequence[GuiData] = (),
        session: Session | None = None,
    ) -> None:
        """Bind ``127.0.0.1:port``; port 0 lets the system choose one.

        ``others`` are more mounted workspaces; a write then names its
        target. Reads use ``data``.
        """
        self.data = data
        self.mounted = (data, *others)
        self.mounts = Mounts(data.config, self.mounted)
        self.documents = DocumentService()
        super().__init__(GuiHandler, port, session=session)


def _log(line: str) -> None:
    """Write one line to the terminal that runs the server."""
    sys.stderr.write(line + "\n")


def _kind(error: OSError) -> str:
    """Name an OS error without its file name, which is a local path."""
    return error.strerror or type(error).__name__


def _disposition(ref: FileRef, inline: bool) -> str:
    """Return a Content-Disposition with a file name that needs no quoting.

    The name is the short code of a valid card ID, else the digest, so it
    never holds a quote, a control character, or a line break.
    """
    name = ref.card.removeprefix("w:") if CARD_ID.fullmatch(ref.card) else ""
    name = name or ref.digest
    if inline:
        return f'inline; filename="{name}.pdf"'
    return f'attachment; filename="{name}"'


def _one(query: Mapping[str, list[str]], name: str) -> str | None:
    values = query.get(name, [])
    return values[0] if len(values) == 1 else None


class GuiHandler(BaseHTTPRequestHandler):
    """Check each request, then serve a page, a static file, or JSON."""

    # Narrows the base class type; the server always passes a GuiServer.
    server: GuiServer  # ty: ignore[incompatible-mutable-override]
    server_version = "csarc-skypiea-gui"
    sys_version = ""
    policy: str | None = None
    # Seconds a connection can wait for the client before it is closed.
    timeout = 30

    def do_GET(self) -> None:
        """Serve one GET request after the host and session checks."""
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not self.server.allows_host(hosts[0]):
            self._text(HTTPStatus.FORBIDDEN, BAD_HOST)
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        tokens = query.pop("token", [])
        # A URL with the token always lands on the home page, so no part of
        # the request goes into the Location header.
        if self._has_session():
            if tokens:
                self._redirect("/")
            else:
                self._serve(url.path, query)
            return
        if len(tokens) == 1 and self.server.session.redeem(tokens[0]):
            self._redirect("/", set_cookie=True)
            return
        self._text(HTTPStatus.FORBIDDEN, DENIED)

    def _reject_method(self) -> None:
        """Reject a method that is neither GET nor POST."""
        self._text(HTTPStatus.METHOD_NOT_ALLOWED, METHODS, allow="GET, POST")

    # http.server finds a handler by the name 'do_<METHOD>'.
    do_PUT = do_PATCH = do_DELETE = _reject_method  # noqa: N815

    def do_POST(self) -> None:
        """Run one write request after every check; see the module doc."""
        # A refused request leaves its body unread, so the connection ends.
        self.close_connection = True
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or not self.server.allows_host(hosts[0]):
            self._text(HTTPStatus.FORBIDDEN, BAD_HOST)
            return
        if not self._has_session():
            self._text(HTTPStatus.FORBIDDEN, DENIED)
            return
        origins = self.headers.get_all("Origin") or []
        if len(origins) != 1 or not self.server.allows_origin(origins[0]):
            self._text(HTTPStatus.FORBIDDEN, BAD_ORIGIN)
            return
        kind = (self.headers.get("Content-Type") or "").partition(";")[0]
        if kind.strip().lower() != "application/json":
            self._text(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, NOT_JSON)
            return
        path = urlsplit(self.path)
        if not path.path.startswith(WRITE_PREFIX) or path.query:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        body = self._body()
        if body is not None:
            self._write(path.path.removeprefix(WRITE_PREFIX), body)

    def _body(self) -> dict[str, Any] | None:
        """Read the JSON object of a write; answer and return None if not."""
        length = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") is not None or (
            not length.isascii() or not length.isdigit()
        ):
            self._error(HTTPStatus.LENGTH_REQUIRED, "Send a Content-Length.")
            return None
        if int(length) > MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Body too big.")
            return None
        try:
            body = json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._error(HTTPStatus.BAD_REQUEST, "Send one JSON object.")
            return None
        return body

    def _write(self, endpoint: str, body: dict[str, Any]) -> None:
        try:
            if endpoint in DOCUMENT_ENDPOINTS:
                answer = self.server.documents.handle(
                    self.server.mounted, endpoint, body
                )
            else:
                answer = write(self.server.mounted, endpoint, body)
            self._json(answer)
        except WriteError as error:
            self._error(error.status, str(error), error.problems)
        except (IslandError, TopicsError, CardError) as error:
            self._error(HTTPStatus.BAD_REQUEST, str(error), error.problems)
        except (StoreError, OSError, ValueError) as error:
            _log(f"WARNING: GUI write '{endpoint}' failed: {error}")
            self._text(HTTPStatus.INTERNAL_SERVER_ERROR, SERVER_ERROR)

    def _error(
        self, status: HTTPStatus, message: str, problems: Sequence[str] = ()
    ) -> None:
        document = {"error": message, "problems": list(problems)}
        body = json.dumps(document, ensure_ascii=False, sort_keys=True)
        self._send(status, body.encode("utf-8"), "application/json")

    def end_headers(self) -> None:
        """Add the security headers to every response, errors included."""
        policy = self.policy or self.server.csp
        self.send_header("Content-Security-Policy", policy)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Log nothing: a request line can hold the token."""
        del format, args

    def _has_session(self) -> bool:
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        morsel = cookies.get(self.server.cookie_name)
        return morsel is not None and self.server.session.accepts(morsel.value)

    def _serve(self, path: str, query: Mapping[str, list[str]]) -> None:
        try:
            self._route(path, query)
        except TreeDeniedError as error:
            self._error(HTTPStatus.FORBIDDEN, str(error))
        except NotFoundError, IslandError:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
        except (CardError, StoreError, OSError, ValueError) as error:
            # The path has no query, so the line never holds the token.
            _log(f"WARNING: GUI request '{path}' failed: {error}")
            self._text(HTTPStatus.INTERNAL_SERVER_ERROR, SERVER_ERROR)

    def _route(self, path: str, query: Mapping[str, list[str]]) -> None:
        mounts = self.server.mounts
        data = mounts.data(_one(query, "workspace"))
        documents: dict[str, Callable[[], Mapping[str, Any]]] = {
            "/api/workspace": data.workspace_doc,
            "/api/topics": data.topics,
            "/api/islands": data.islands,
            "/api/stale": data.stale,
            "/api/layout": lambda: data.layout(_one(query, "as_of")),
            "/api/sky": lambda: data.sky(
                _one(query, "as_of"),
                mounts.land(_one(query, "tree"))
                if _one(query, "tree") is not None and "workspace" not in query
                else None,
            ),
            "/api/check": data.check,
            "/api/files": lambda: files_document(data),
            "/api/locations": lambda: locations_document(data),
            "/api/inventory": lambda: data.inventory(_one(query, "island")),
            "/api/queue": lambda: data.queue(_one(query, "island")),
            "/api/workspaces": lambda: mounts.document(
                _one(query, "tree"), _one(query, "write")
            ),
            "/api/land": lambda: (
                data.land()
                if _one(query, "tree") is None and "workspace" in query
                else mounts.land(_one(query, "tree"))
            ),
        }
        if path == "/":
            self._send(HTTPStatus.OK, self.server.index, CONTENT_TYPES[".html"])
        elif path in documents:
            self._json(documents[path]())
        elif path.startswith("/api/island/"):
            self._json(data.island(unquote(path.removeprefix("/api/island/"))))
        elif path.startswith("/api/card/"):
            card = data.card(unquote(path.removeprefix("/api/card/")))
            if card is None:
                self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            else:
                self._json(card)
        elif path.startswith("/files/"):
            self._file(data.file(path.removeprefix("/files/")))
        elif path == "/cite":
            self._cite(query, data)
        elif path.startswith(STATIC_PREFIX):
            self._static(unquote(path.removeprefix(STATIC_PREFIX)))
        else:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)

    def _cite(self, query: Mapping[str, list[str]], data: GuiData) -> None:
        """Redirect a citation to its PDF, at the cited page if any."""
        cited = _one(query, "ref")
        page = _one(query, "page")
        digest = None if cited is None else data.cited_pdf(cited)
        if digest is None:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        anchor = f"#page={int(page)}" if page and page.isdigit() else ""
        name = quote(data.workspace.name, safe="")
        which = "" if data is self.server.data else f"?workspace={name}"
        self._redirect(f"/files/{digest}{which}{anchor}")

    def _file(self, ref: FileRef | None) -> None:
        """Send a stored file, or the byte range that the request asks for."""
        if ref is None:
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        try:
            span = byte_range(self.headers.get("Range"), ref.size)
        except UnsatisfiableRangeError:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{ref.size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.policy = FILE_POLICY
        length = ref.size if span is None else span[1] - span[0] + 1
        status = HTTPStatus.OK if span is None else HTTPStatus.PARTIAL_CONTENT
        try:
            handle = ref.path.open("rb")
        except OSError as error:
            self.policy = None
            _log(
                f"WARNING: Stored file 'sha256:{ref.digest}' did not open: "
                f"{_kind(error)}. Run 'csarc-skypiea store verify "
                f"sha256:{ref.digest}'."
            )
            self._text(HTTPStatus.INTERNAL_SERVER_ERROR, SERVER_ERROR)
            return
        with handle:
            self.send_response(status)
            self._send_file(ref, handle, span, length)

    def _send_file(
        self,
        ref: FileRef,
        handle: BinaryIO,
        span: tuple[int, int] | None,
        length: int,
    ) -> None:
        if span is not None:
            self.send_header(
                "Content-Range", f"bytes {span[0]}-{span[1]}/{ref.size}"
            )
        if ref.media_type == PDF:
            self.send_header("Content-Type", PDF)
            self.send_header("Content-Disposition", _disposition(ref, True))
        else:
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", _disposition(ref, False))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        try:
            handle.seek(0 if span is None else span[0])
            left = length
            while left > 0 and (chunk := handle.read(min(CHUNK, left))):
                self.wfile.write(chunk)
                left -= len(chunk)
        except ConnectionError:
            # The browser closed the connection, for example to seek.
            self.close_connection = True
        except OSError as error:
            # The status line is sent; closing the connection early tells
            # the browser that the file is incomplete.
            self.close_connection = True
            _log(
                f"WARNING: Stored file 'sha256:{ref.digest}' was cut off: "
                f"{_kind(error)}. Reload the page to read it again."
            )

    def _static(self, name: str) -> None:
        parts = name.split("/")
        if any(_unsafe(part) for part in parts):
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        root = STATIC.resolve()
        target = root.joinpath(*parts).resolve()
        kind = CONTENT_TYPES.get(target.suffix)
        if kind is None or not target.is_relative_to(root):
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        if not target.is_file():
            self._text(HTTPStatus.NOT_FOUND, NOT_FOUND)
            return
        self._send(HTTPStatus.OK, target.read_bytes(), kind)

    def _redirect(self, location: str, *, set_cookie: bool = False) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", _same_origin_path(location))
        if set_cookie:
            self.send_header(
                "Set-Cookie",
                f"{self.server.cookie_name}={self.server.session.cookie}; "
                "Path=/; HttpOnly; SameSite=Strict",
            )
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, data: Mapping[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False, sort_keys=True)
        self._send(HTTPStatus.OK, body.encode("utf-8"), "application/json")

    def _text(
        self, status: HTTPStatus, text: str, *, allow: str | None = None
    ) -> None:
        body = text.encode("utf-8")
        self._send(status, body, "text/plain; charset=utf-8", allow=allow)

    def _send(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        allow: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if allow is not None:
            self.send_header("Allow", allow)
        self.end_headers()
        self.wfile.write(body)
