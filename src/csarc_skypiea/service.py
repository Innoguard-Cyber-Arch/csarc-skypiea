"""The read-only login service: the skeleton that every endpoint will join.

This is the first step of the second milestone of the
``hosted-service-and-public-demo`` ADR, with the identity of S2; the threat
model is ``docs/threat-models/hosted-service.md``. The service fixes these
before any content is served, so that each later endpoint is behind them:

- It answers only ``GET`` and ``HEAD``; every other method gets 405.
- It does not start without an identity mode (``trusted-headers`` or
  ``cloudflare-access``) and a
  loopback address. ``--allow-non-loopback`` does not work in this mode, and
  the service never listens on every address.
- It answers only a request with one ``Host`` header that it was set to
  answer (``[service] hosts``, else the loopback names and the port). Any
  other gets 421 and an audit record, so a web page that points its own
  name at this machine reaches nothing.
- Only ``/health`` answers without an identity, and it holds no content.
  Every other request needs a loopback peer and exactly one
  ``X-CSARC-Email`` and one ``X-CSARC-Role`` header with a valid email and a
  known role; else it gets 401 and an audit record. No other header counts.
- In the ``cloudflare-access`` mode the request also needs one Access token
  that verifies and names the same email (:mod:`csarc_skypiea.service_access`),
  and ``X-CSARC-Role`` must be a role that ``[users]`` of the roster gives
  that email.
- Nothing in a request names an address to connect to, and nothing in a
  request is logged beyond the method and the path without its query.

Accepted risk (owner decision): a local administrator of the host can send
these headers, and a person removed from a role loses access only at the
next apply plus the 60 second cache of the roster.
"""

import contextlib
import ipaddress
import json
import re
import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass
from email.message import Message
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

from csarc_skypiea.config import (
    SERVICE_IDENTITIES,
    SERVICE_IDENTITY_ACCESS,
    SERVICE_IDENTITY_HEADERS,
    ServiceConfig,
)
from csarc_skypiea.service_access import (
    TOKEN_HEADER,
    AccessVerifier,
    KeysUnavailableError,
    TokenError,
)
from csarc_skypiea.service_audit import (
    RESULT_REFUSED,
    AuditError,
    AuditLog,
    Entry,
)
from csarc_skypiea.service_limits import (
    KIND_ORIGINAL,
    KIND_READ,
    Limiter,
    LimitError,
    Permit,
)
from csarc_skypiea.service_original import (
    REASON_CHANGED,
    MissingError,
    Stores,
    Stream,
    UnavailableError,
    chunks,
    provide,
)
from csarc_skypiea.service_page import POLICY, Page, page
from csarc_skypiea.service_policy import Roster, RosterError, User
from csarc_skypiea.service_view import (
    Catalog,
    CatalogError,
    Original,
    Route,
    find,
)
from csarc_skypiea.store.errors import DigestMismatchError, StoreError

HEALTH_PATH = "/health"
ALLOWED_METHODS = ("GET", "HEAD")
# The names that mean this machine only. A name is never resolved: it is
# either one of these or it counts as another address.
LOOPBACK_NAMES = ("localhost",)
EMAIL_HEADER = "X-CSARC-Email"
ROLE_HEADER = "X-CSARC-Role"
ROLES = ("admins", "developers", "testers", "users")
MAX_EMAIL = 254
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
UNKNOWN_WHO = "unknown"


class ServiceError(Exception):
    """The service cannot start with these settings."""


@dataclass(frozen=True)
class ServiceSettings:
    """The settings the service starts with, after every check.

    Attributes:
        host: The address to listen on.
        port: The port; ``0`` lets the system pick a free one.
        identity: The identity mode.
        hosts: The configured ``Host`` values; empty means the defaults.
    """

    host: str
    port: int
    identity: str
    hosts: tuple[str, ...] = ()
    access_team_domain: str = ""
    access_audience: str = ""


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


def settings(
    config: ServiceConfig,
    *,
    listen: str | None = None,
    port: int | None = None,
    allow_non_loopback: bool = False,
) -> ServiceSettings:
    """Check the configuration and the options of ``serve``.

    Raises:
        ServiceError: The identity mode is not set, the address is every
            address or is not loopback, or the port is out of range.
    """
    if config.identity not in SERVICE_IDENTITIES:
        raise ServiceError(
            "No identity mode is set, so the service does not start. Set "
            f"'identity = \"{SERVICE_IDENTITY_ACCESS}\"' or "
            f"'identity = \"{SERVICE_IDENTITY_HEADERS}\"' in [service]."
        )
    host = config.listen if listen is None else listen
    number = config.port if port is None else port
    if is_wildcard(host):
        raise ServiceError(
            "The service never listens on every address. Name a loopback "
            "address with '--listen'."
        )
    if not is_loopback(host):
        extra = (
            " '--allow-non-loopback' does not change this."
            if allow_non_loopback
            else ""
        )
        raise ServiceError(
            f"'{host}' is not a loopback address. In the "
            f"'{config.identity}' mode the service listens on "
            f"loopback only, behind the gateway on this machine.{extra}"
        )
    if not 0 <= number <= 65535:
        raise ServiceError(f"'{number}' is not a port from 0 to 65535.")
    return ServiceSettings(
        host,
        number,
        config.identity,
        config.hosts,
        config.access_team_domain,
        config.access_audience,
    )


def allowed_hosts(checked: ServiceSettings, port: int) -> frozenset[str]:
    """Return the ``Host`` values to answer, in lower case.

    Args:
        checked: The settings after every check.
        port: The port the server is bound to.
    """
    if checked.hosts:
        return frozenset(value.lower() for value in checked.hosts)
    listen = f"[{checked.host}]" if ":" in checked.host else checked.host
    names = {"127.0.0.1", "[::1]", *LOOPBACK_NAMES, listen.lower()}
    found = {f"{name}:{port}" for name in names}
    # A client leaves out the port of plain HTTP.
    return frozenset(found | names if port == 80 else found)


def peer_is_loopback(address: str) -> bool:
    """Tell whether the peer of a connection is on this machine."""
    try:
        peer = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped:
        peer = peer.ipv4_mapped
    return peer.is_loopback


@dataclass(frozen=True)
class Refusal:
    """Why a request has no identity.

    Attributes:
        reason: The code written to the audit record.
        who: The asserted email when it parsed, else ``unknown``.
    """

    reason: str
    who: str = UNKNOWN_WHO


def _one_header(headers: Message, name: str, word: str) -> str | Refusal:
    values = headers.get_all(name) or []
    if not values:
        return Refusal(f"{word}-missing")
    if len(values) > 1:
        return Refusal(f"{word}-duplicate")
    value = str(values[0]).strip()
    if not value:
        return Refusal(f"{word}-empty")
    return value


def identify(peer: str, headers: Message) -> tuple[str, str] | Refusal:
    """Return the asserted ``(email, role)`` of a request, or why not.

    Only the peer address, ``X-CSARC-Email`` and ``X-CSARC-Role`` count. A
    groups header, an application role header and every other header are
    never read.
    """
    if not peer_is_loopback(peer):
        return Refusal("peer-not-loopback")
    email = _one_header(headers, EMAIL_HEADER, "email")
    if isinstance(email, Refusal):
        return email
    if len(email) > MAX_EMAIL or not _EMAIL.fullmatch(email):
        return Refusal("email-invalid")
    role = _one_header(headers, ROLE_HEADER, "role")
    if isinstance(role, Refusal):
        return Refusal(role.reason, email)
    if role not in ROLES:
        return Refusal("role-unknown", email)
    return email, role


class ServiceHandler(BaseHTTPRequestHandler):
    """Answer ``/health``; refuse everything else."""

    server_version = "csarc-skypiea"
    sys_version = ""
    user: User | None = None

    def version_string(self) -> str:
        """Name the program only: no Python version, no trailing space."""
        return self.server_version

    @property
    def _service(self) -> ServiceServer:
        return cast(ServiceServer, self.server)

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
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in (
            self._service.hosts
        ):
            self._refuse(
                "host-not-allowed",
                UNKNOWN_WHO,
                send_body,
                HTTPStatus.MISDIRECTED_REQUEST,
                "This service does not answer for that host.",
            )
            return
        if path == HEALTH_PATH:
            self._send(HTTPStatus.OK, {"status": "ok"}, send_body)
            return
        found = identify(self.client_address[0], self.headers)
        if isinstance(found, Refusal):
            self._refuse(found.reason, found.who, send_body)
            return
        email, role = found
        if not self._token_ok(email, send_body):
            return
        roster = self._service.roster
        try:
            # A verified email says who asks, not which role: the roster does.
            if self._service.verifier is not None and (
                roster is None or not roster.holds(email, role)
            ):
                self._refuse("role-not-granted", email, send_body)
                return
            self.user = (
                roster.asserted(email, role)
                if roster is not None
                else User(email, (role,))
            )
        except RosterError:
            self._refuse(
                "roster-unreadable",
                email,
                send_body,
                HTTPStatus.SERVICE_UNAVAILABLE,
                "The roster cannot be read.",
            )
            return
        shown = page(path)
        if shown is not None:
            self._serve_page(shown, self.user, send_body)
            return
        catalog = self._service.catalog
        found_route = find(path) if catalog is not None else None
        if catalog is None or found_route is None:
            self._not_found(send_body)
            return
        self._serve(found_route, catalog, self.user, send_body)

    def _token_ok(self, email: str, send_body: bool) -> bool:
        """Check the Access token when the mode asks; refuse otherwise."""
        verifier = self._service.verifier
        if verifier is None:
            return True
        token = _one_header(self.headers, TOKEN_HEADER, "token")
        if isinstance(token, Refusal):
            self._refuse(token.reason, email, send_body)
            return False
        try:
            verifier.verify(token, email)
        except TokenError as error:
            self._refuse(error.reason, email, send_body)
            return False
        except KeysUnavailableError:
            self._refuse(
                "keys-unavailable",
                email,
                send_body,
                HTTPStatus.SERVICE_UNAVAILABLE,
                "The identity cannot be verified now.",
            )
            return False
        return True

    def _not_found(self, send_body: bool) -> None:
        """Send the one 404 answer: hidden, missing and unknown look alike."""
        self._send(HTTPStatus.NOT_FOUND, {"error": "No such path."}, send_body)

    def _serve_page(self, shown: Page, user: User, send_body: bool) -> None:
        """Send one file of the front end, within the limits."""
        limiter = self._service.limiter
        permit: Permit | None = None
        try:
            if limiter is not None:
                permit = limiter.admit(user.name, KIND_READ)
        except LimitError as error:
            self._limited(error, send_body)
            return
        try:
            self._send_data(
                HTTPStatus.OK,
                shown.body,
                send_body,
                {
                    "Content-Security-Policy": POLICY,
                    "Referrer-Policy": "no-referrer",
                },
                media_type=shown.media_type,
            )
        finally:
            if permit is not None:
                permit.release()

    def _serve(
        self,
        found_route: tuple[Route, tuple[str, ...]],
        catalog: Catalog,
        user: User,
        send_body: bool,
    ) -> None:
        """Answer a route for a known user, within the limits."""
        if found_route[0].name == "original" and not send_body:
            # Whatever the file is, a HEAD says the same: it is not served,
            # so a HEAD cannot tell a visible original from a hidden one.
            self._send(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {"error": "Use GET."},
                send_body,
                {"Allow": "GET"},
            )
            return
        limiter = self._service.limiter
        permit: Permit | None = None
        try:
            if limiter is not None:
                permit = limiter.admit(user.name, KIND_READ)
        except LimitError as error:
            self._limited(error, send_body)
            return
        try:
            self._answer_route(found_route, catalog, user, permit, send_body)
        finally:
            if permit is not None:
                permit.release()

    def _answer_route(
        self,
        found_route: tuple[Route, tuple[str, ...]],
        catalog: Catalog,
        user: User,
        permit: Permit | None,
        send_body: bool,
    ) -> None:
        try:
            scope = catalog.scope(user)
        except CatalogError:
            self._send(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "The content cannot be read."},
                send_body,
            )
            return
        route, parts = found_route
        document = route.answer(scope, *parts)
        if document is None:
            self._not_found(send_body)
            return
        if isinstance(document, Original):
            # An original has its own admission: it counts against the daily
            # allowance, so the place of the read request is given back.
            if permit is not None:
                permit.release()
            self._deliver(document, user)
            return
        stale = self._service.stale
        document["stale"] = stale() if stale is not None else None
        data = json.dumps(document).encode()
        try:
            if permit is not None:
                permit.check_size(len(data))
        except LimitError as error:
            self._limited(error, send_body)
            return
        self._send_data(HTTPStatus.OK, data, send_body)

    def _deliver(self, found: Original, user: User) -> None:
        """Provide an original the user may see, audit first."""
        server = self._service
        if server.stores is None or server.audit is None:
            self._send(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "Originals are not provided here."},
                True,
            )
            return
        permit: Permit | None = None
        try:
            if server.limiter is not None:
                permit = server.limiter.admit(
                    user.name,
                    KIND_ORIGINAL,
                    item=found.digest,
                    level=found.level,
                )
        except LimitError as error:
            self._limited(error, True)
            return
        try:
            self._provide(found, user, server.stores, server.audit, permit)
        finally:
            if permit is not None:
                permit.release()

    def _provide(
        self,
        found: Original,
        user: User,
        stores: Stores,
        audit: AuditLog,
        permit: Permit | None,
    ) -> None:
        try:
            store = stores.find(found.workspace, found.digest)
            if store is None:
                self._not_found(True)
                return
            result = provide(
                audit,
                user.name,
                found,
                store,
                permit.check_size if permit is not None else None,
            )
        except MissingError:
            self._not_found(True)
        except LimitError as error:
            self._limited(error, True)
        except UnavailableError, AuditError:
            self._send(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "The original cannot be provided now."},
                True,
            )
        else:
            if isinstance(result, Stream):
                self._stream(result, found, user, audit, permit)
            else:
                self._redirect(result.url)

    def _redirect(self, url: str) -> None:
        """Send the member to the short-lived link (the only place it goes)."""
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def _stream(
        self,
        stream: Stream,
        found: Original,
        user: User,
        audit: AuditLog,
        permit: Permit | None,
    ) -> None:
        """Send the blob; it was checked before this and is checked again."""
        self.send_response(HTTPStatus.OK)
        # The media type is the card's word, not ours: the member always gets
        # a download of unknown type, never a page that runs here.
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(stream.size))
        self.send_header(
            "Content-Disposition", f'attachment; filename="{stream.digest}"'
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy", "default-src 'none'; sandbox"
        )
        self.end_headers()
        reason = ""
        try:
            for piece in chunks(stream):
                if permit is not None:
                    permit.send(len(piece))
                self.wfile.write(piece)
        except LimitError as error:
            reason = error.reason
        except DigestMismatchError:
            reason = REASON_CHANGED
        except StoreError:
            reason = "store-error"
        except OSError:
            # The member went away; nothing more to send.
            self.close_connection = True
            return
        if reason:
            # Bytes are out, so the answer cannot change; cut the connection
            # and say so in the chain.
            self.close_connection = True
            with contextlib.suppress(AuditError):
                audit.record(
                    Entry(
                        user.name,
                        KIND_ORIGINAL,
                        found.digest,
                        found.level,
                        RESULT_REFUSED,
                        reason,
                    )
                )

    def _limited(self, error: LimitError, send_body: bool) -> None:
        self._send(
            HTTPStatus(error.status),
            {"error": str(error)},
            send_body,
            {"Retry-After": str(error.retry_after)},
        )

    def _refuse(
        self,
        reason: str,
        who: str,
        send_body: bool,
        status: HTTPStatus = HTTPStatus.UNAUTHORIZED,
        message: str = "A verified identity is required.",
    ) -> None:
        audit = self._service.audit
        if audit is not None:
            entry = Entry(
                f"asserted:{who}" if who != UNKNOWN_WHO else who,
                "request",
                "none",
                "none",
                RESULT_REFUSED,
                reason,
            )
            try:
                audit.record(entry)
            except AuditError:
                sys.stderr.write("audit record not written\n")
        self._send(status, {"error": message}, send_body)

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
        body: dict[str, Any],
        send_body: bool,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._send_data(status, json.dumps(body).encode(), send_body, headers)

    def _send_data(
        self,
        status: HTTPStatus,
        data: bytes,
        send_body: bool,
        headers: dict[str, str] | None = None,
        *,
        media_type: str = "application/json",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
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

    def __init__(
        self,
        checked: ServiceSettings,
        audit: AuditLog | None = None,
        roster: Roster | None = None,
        catalog: Catalog | None = None,
        limiter: Limiter | None = None,
        stale: Callable[[], bool] | None = None,
        stores: Stores | None = None,
        verifier: AccessVerifier | None = None,
    ) -> None:
        """Bind to the checked address and port.

        Args:
            checked: The settings after every check.
            audit: Where refusals are recorded; ``None`` records nothing.
            roster: The roles and their ceilings; ``None`` gives every
                user no grant.
            catalog: The content to answer with; ``None`` gives no content
                endpoint at all.
            limiter: The limits of every request; ``None`` sets none.
            stale: Tells whether the content may be older than its branch;
                ``None`` says it is not known.
            stores: Where the originals are; ``None`` provides no original.
            verifier: The token check of the ``cloudflare-access`` mode;
                ``None`` builds it from the settings. Other modes have none.

        Raises:
            AccessUnavailableError: The mode needs a package that is not
                installed.
        """
        # Decided by the mode alone, so this mode never runs without it.
        if checked.identity != SERVICE_IDENTITY_ACCESS:
            verifier = None
        elif verifier is None:
            verifier = AccessVerifier(
                checked.access_team_domain, checked.access_audience
            )
        self.verifier = verifier
        if ":" in checked.host:
            self.address_family = socket.AF_INET6
        super().__init__((checked.host, checked.port), ServiceHandler)
        self.checked = checked
        self.hosts = allowed_hosts(checked, self.server_address[1])
        self.audit = audit
        self.roster = roster
        self.catalog = catalog
        self.limiter = limiter
        self.stale = stale
        self.stores = stores

    @property
    def url(self) -> str:
        """The address the service answers on."""
        host, port = self.server_address[:2]
        shown = f"[{host}]" if ":" in str(host) else host
        return f"http://{shown}:{port}"
