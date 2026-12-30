"""The read-only login service: the skeleton that every endpoint will join.

This is the first step of the second milestone of the
``hosted-service-and-public-demo`` ADR; the threat model is
``docs/threat-models/hosted-service.md``. The skeleton fixes four things
before any content is served, so that each later endpoint is behind them:

- It answers only ``GET`` and ``HEAD``; every other method gets 405.
- It does not start without the key that verifies the identity gateway, and
  it listens on a loopback address unless the operator asks for another
  specific address. It never listens on every address.
- Only ``/health`` answers without a credential, and it holds no content.
  Every other path gets 401, whatever it asks for; no store and no
  workspace is read.
- Nothing in a request names an address to connect to, and nothing in a
  request is logged beyond the method and the path without its query.
"""

import ipaddress
import json
import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from csarc_skypiea.config import ServiceConfig

HEALTH_PATH = "/health"
ALLOWED_METHODS = ("GET", "HEAD")
# The names that mean this machine only. A name is never resolved: it is
# either one of these or it counts as another address.
LOOPBACK_NAMES = ("localhost",)


class ServiceError(Exception):
    """The service cannot start with these settings."""


@dataclass(frozen=True)
class ServiceSettings:
    """The settings the service starts with, after every check.

    Attributes:
        host: The address to listen on.
        port: The port; ``0`` lets the system pick a free one.
        gateway_key: The file with the key that verifies the gateway.
    """

    host: str
    port: int
    gateway_key: Path


def is_loopback(host: str) -> bool:
    """Tell whether ``host`` is a loopback address or ``localhost``."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() in LOOPBACK_NAMES


def is_wildcard(host: str) -> bool:
    """Tell whether ``host`` means every address of this machine."""
    if not host:
        return True
    try:
        return ipaddress.ip_address(host).is_unspecified
    except ValueError:
        return False


def check_key(path: Path | None) -> Path:
    """Return the gateway key file, or explain why there is none.

    Only the file is checked here: it must exist, be a file, be readable and
    not be empty. What is in it is not shown.

    Raises:
        ServiceError: The key is not set or cannot be used.
    """
    if path is None:
        raise ServiceError(
            "No gateway key is set, so the service does not start. Set "
            "'gateway_key' in [service] to the file with the key that "
            "verifies the identity gateway."
        )
    try:
        size = path.stat().st_size if path.is_file() else None
        if size is not None:
            with path.open("rb") as handle:
                handle.read(1)
    except OSError as error:
        raise ServiceError(
            f"The gateway key '{path}' cannot be read ({error.strerror}). "
            "Fix 'gateway_key' in [service]; the service does not start "
            "without it."
        ) from error
    if size is None:
        raise ServiceError(
            f"The gateway key '{path}' is not a file. Fix 'gateway_key' in "
            "[service]; the service does not start without it."
        )
    if size == 0:
        raise ServiceError(
            f"The gateway key '{path}' is empty. Fix 'gateway_key' in "
            "[service]; the service does not start without it."
        )
    return path


def settings(
    config: ServiceConfig,
    *,
    listen: str | None = None,
    port: int | None = None,
    allow_non_loopback: bool = False,
) -> ServiceSettings:
    """Check the configuration and the options of ``serve``.

    Raises:
        ServiceError: The key is missing, the address is every address, the
            address is not loopback and the operator did not ask for it, or
            the port is out of range.
    """
    key = check_key(config.gateway_key)
    host = config.listen if listen is None else listen
    number = config.port if port is None else port
    if is_wildcard(host):
        raise ServiceError(
            "The service never listens on every address. Name the one "
            "address the gateway reaches it on with '--listen'."
        )
    if not is_loopback(host) and not allow_non_loopback:
        raise ServiceError(
            f"'{host}' is not a loopback address. Listen on it only on "
            "purpose: add '--allow-non-loopback', and keep the port behind "
            "the gateway."
        )
    if not 0 <= number <= 65535:
        raise ServiceError(f"'{number}' is not a port from 0 to 65535.")
    return ServiceSettings(host, number, key)


class ServiceHandler(BaseHTTPRequestHandler):
    """Answer ``/health``; refuse everything else."""

    server_version = "csarc-skypiea"
    sys_version = ""

    def version_string(self) -> str:
        """Name the program only: no Python version, no trailing space."""
        return self.server_version

    def do_GET(self) -> None:
        """Answer a GET."""
        self._answer(send_body=True)

    def do_HEAD(self) -> None:
        """Answer a HEAD like a GET, without the body."""
        self._answer(send_body=False)

    def __getattr__(self, name: str) -> Callable[[], None]:
        """Send every other ``do_<METHOD>`` the 405 answer."""
        # Every other method name that the base class looks up, from POST
        # to one that no one has heard of, gets the same 405.
        if name.startswith("do_"):
            return self._refuse_method
        raise AttributeError(name)

    def _answer(self, *, send_body: bool) -> None:
        path = self.path.split("?", 1)[0]
        if path == HEALTH_PATH:
            self._send(HTTPStatus.OK, {"status": "ok"}, send_body)
        else:
            self._send(
                HTTPStatus.UNAUTHORIZED,
                {"error": "A credential from the gateway is required."},
                send_body,
                {"WWW-Authenticate": "Bearer"},
            )

    def _refuse_method(self) -> None:
        self._send(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"error": "This service only reads."},
            True,
            {"Allow": ", ".join(ALLOWED_METHODS)},
        )

    def _send(
        self,
        status: HTTPStatus,
        body: dict[str, str],
        send_body: bool,
        headers: dict[str, str] | None = None,
    ) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Log the method, the path and the status; never the query."""
        # The query may one day hold something that must not be logged.
        # A request that did not parse has no method or path yet.
        path = getattr(self, "path", "-").split("?", 1)[0]
        method = getattr(self, "command", None) or "-"
        sys.stderr.write(f"{method} {path} {code_of(code)}\n")

    def log_error(self, format: str, *args: object) -> None:
        """Log only the status of a request that did not parse.

        The text of such an error holds the raw request line, query
        included, so it is not written.
        """
        sys.stderr.write(f"refused {code_of(args[0] if args else '-')}\n")

    def log_message(self, format: str, *args: object) -> None:
        """Write nothing: every line is written by the two methods above."""


def code_of(value: object) -> int | str:
    """Return a status code as a number, or ``-`` if it is not one."""
    return int(value) if isinstance(value, int) else "-"


class ServiceServer(ThreadingHTTPServer):
    """The HTTP server of the service, bound to one checked address."""

    daemon_threads = True

    def __init__(self, checked: ServiceSettings) -> None:
        """Bind to the checked address and port."""
        if ":" in checked.host:
            self.address_family = socket.AF_INET6
        super().__init__((checked.host, checked.port), ServiceHandler)
        self.checked = checked

    @property
    def url(self) -> str:
        """The address the service answers on."""
        host, port = self.server_address[:2]
        shown = f"[{host}]" if ":" in str(host) else host
        return f"http://{shown}:{port}"
