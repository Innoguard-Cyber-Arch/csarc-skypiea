"""An HTTP client for the GUI that refuses internal addresses.

``intake`` and ``fetch`` take their URLs from the user and from source
records, so a GUI button that runs them must not let a URL reach the local
machine or its network. :class:`GuardedHttp` checks every request before it
is sent, and again for every redirect:

- Only a global address passes. Loopback, private, link-local (the cloud
  metadata address ``169.254.169.254`` too), carrier-grade NAT, reserved and
  multicast addresses are refused, as is an IPv4 address written inside an
  IPv6 one.
- A name passes only if every address it resolves to passes.
- The checks run before a connection opens. After it opens, the address
  that answered is checked once more, so a name that changes its answer
  between the check and the connection is caught too.
- The checks add to the scheme and size limits of the plain client.
"""

import http.client
import ipaddress
import socket
import urllib.request
from collections.abc import Callable
from typing import IO
from urllib.parse import urlsplit

from csarc_skypiea.net import (
    TIMEOUT_SECONDS,
    HttpClient,
    NetworkError,
    Response,
    UrllibClient,
    check_url,
)

Resolver = Callable[[str], list[str]]
Cancelled = Callable[[], bool]


def resolve(host: str) -> list[str]:
    """Return the addresses that ``host`` resolves to.

    Raises:
        NetworkError: The name does not resolve.
    """
    try:
        found = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError as error:
        raise NetworkError(
            f"Host '{host}' did not resolve: {error}. Check the address."
        ) from None
    return sorted({str(item[4][0]) for item in found})


def is_public(address: str) -> bool:
    """Return whether ``address`` is a global unicast address."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def refused(host: str, address: str | None = None) -> NetworkError:
    """Return the error for a host that points at an internal address."""
    where = host if address is None else f"{host} ({address})"
    return NetworkError(
        f"Host '{where}' was refused: it is a loopback, private, "
        "link-local, or otherwise internal address. Use a public source."
    )


def check_address(url: str, lookup: Resolver = resolve) -> str:
    """Return ``url`` if it may be requested.

    Raises:
        NetworkError: The scheme is not http or https, the URL has no host,
            or the host is, or resolves to, an internal address.
    """
    check_url(url)
    host = urlsplit(url).hostname
    if not host:
        raise NetworkError(
            f"URL '{url}' was refused: it has no host. Use a full URL."
        )
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        addresses = lookup(host)
    else:
        addresses = [str(literal)]
    if not addresses:
        raise refused(host)
    for address in addresses:
        if not is_public(address):
            raise refused(host, address)
    return url


def _check_peer(connection: http.client.HTTPConnection) -> None:
    sock = connection.sock
    if sock is None:
        return
    host = str(sock.getpeername()[0])
    if not is_public(host):
        connection.close()
        raise refused(connection.host, host)


class _HttpConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        _check_peer(self)


class _HttpsConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        _check_peer(self)


class _HttpHandler(urllib.request.HTTPHandler):
    def http_open(
        self, req: urllib.request.Request
    ) -> http.client.HTTPResponse:
        return self.do_open(_HttpConnection, req)


class _HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(
        self, req: urllib.request.Request
    ) -> http.client.HTTPResponse:
        return self.do_open(_HttpsConnection, req)


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, lookup: Resolver) -> None:
        self.lookup = lookup

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        check_address(newurl, self.lookup)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PublicUrllibClient(UrllibClient):
    """The plain client, with the address checks on every hop."""

    def __init__(
        self, timeout: float = TIMEOUT_SECONDS, lookup: Resolver = resolve
    ) -> None:
        """Set the timeout in seconds and the name resolver."""
        super().__init__(timeout)
        self._opener = urllib.request.build_opener(
            _HttpHandler(),
            _HttpsHandler(),
            _RedirectHandler(lookup),
        )


class GuardedHttp:
    """Check each request, then pass it to ``inner``.

    ``cancelled`` is asked before each request; once it is true, every
    request fails and the running action ends at its next request. The
    final URL of a response is checked too, so a client that follows
    redirects itself cannot end on an internal address.
    """

    def __init__(
        self,
        inner: HttpClient,
        *,
        lookup: Resolver = resolve,
        cancelled: Cancelled = lambda: False,
    ) -> None:
        """Wrap ``inner``."""
        self.inner = inner
        self.lookup = lookup
        self.cancelled = cancelled

    def get(self, url: str, *, accept: str = "*/*") -> Response:
        """Return the response for ``url``.

        Raises:
            NetworkError: The action was cancelled, or an address is not
                public, or the request failed.
        """
        if self.cancelled():
            raise NetworkError(
                f"Request to '{url}' was not sent: the action was cancelled "
                "or timed out. Start it again."
            )
        check_address(url, self.lookup)
        response = self.inner.get(url, accept=accept)
        if self.cancelled():
            raise NetworkError(
                f"The answer from '{url}' was dropped: the action was "
                "cancelled or timed out. Start it again."
            )
        if response.url != url:
            check_address(response.url, self.lookup)
        return response
