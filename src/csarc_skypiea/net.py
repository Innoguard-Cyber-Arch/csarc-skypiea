"""HTTP access for metadata APIs and PDF downloads.

Requests carry a generic User-Agent and no personal data: no user name, no
personal email address, and no cookies.
"""

import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import Message
from http.client import HTTPMessage
from typing import IO, Protocol
from urllib.parse import urlsplit

from csarc_skypiea import __version__

USER_AGENT = (
    f"csarc-skypiea/{__version__} "
    "(+https://github.com/Innoguard-Cyber-Arch/csarc-skypiea)"
)
TIMEOUT_SECONDS = 30
MAX_BYTES = 200 * 1024 * 1024
ALLOWED_SCHEMES = ("http", "https")


class NetworkError(Exception):
    """A request failed before a response arrived, or was refused."""


@dataclass(frozen=True)
class Response:
    """One HTTP response.

    Attributes:
        url: The final URL after redirects.
        status: The HTTP status code.
        body: The response body.
        headers: The response headers with lower-case names.
    """

    url: str
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Return whether the status is 2xx."""
        return 200 <= self.status < 300


class HttpClient(Protocol):
    """The HTTP interface that sources and ``fetch`` use."""

    def get(self, url: str, *, accept: str = "*/*") -> Response:
        """Return the response for a GET request to ``url``.

        Raises:
            NetworkError: The request failed or the URL is not allowed.
        """
        ...


def request_headers(accept: str) -> dict[str, str]:
    """Return the only headers this package sends."""
    return {"User-Agent": USER_AGENT, "Accept": accept}


def check_url(url: str) -> str:
    """Return ``url`` if its scheme is http or https.

    Raises:
        NetworkError: The URL has another scheme, such as ``file``.
    """
    if urlsplit(url).scheme.lower() not in ALLOWED_SCHEMES:
        raise NetworkError(
            f"URL '{url}' was refused: only http and https are allowed. "
            "Use an http or https URL."
        )
    return url


class _Reply(Protocol):
    headers: Message

    def read(self, amt: int, /) -> bytes: ...


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        check_url(newurl)
        return super().redirect_request(
            req,
            fp,
            code,
            msg,
            headers,
            newurl,
        )


class UrllibClient:
    """An :class:`HttpClient` built on :mod:`urllib.request`."""

    def __init__(
        self, timeout: float = TIMEOUT_SECONDS, max_bytes: int = MAX_BYTES
    ) -> None:
        """Set the timeout in seconds and the largest accepted body."""
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._opener = urllib.request.build_opener(_RedirectHandler())

    def get(self, url: str, *, accept: str = "*/*") -> Response:
        """Send a GET request; a non-2xx status is a response, not an error."""
        request = urllib.request.Request(  # noqa: S310
            check_url(url), headers=request_headers(accept)
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as reply:
                return self._read(reply.geturl(), reply.status, reply)
        except urllib.error.HTTPError as error:
            return self._read(error.url or url, error.code, error)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise NetworkError(
                f"Request to '{url}' failed: {error}. Check the network "
                "connection and try again."
            ) from None

    def _read(self, url: str, status: int, reply: _Reply) -> Response:
        body = reply.read(self.max_bytes + 1)
        if len(body) > self.max_bytes:
            raise NetworkError(
                f"Response from '{url}' was refused: it is larger than "
                f"{self.max_bytes} bytes. Download the file by hand."
            )
        headers = {k.lower(): v for k, v in reply.headers.items()}
        return Response(url, status, body, headers)
