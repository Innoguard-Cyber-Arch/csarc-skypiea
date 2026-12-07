"""A backend in S3-compatible storage, such as Cloudflare R2 or MinIO.

Requests use path-style URLs (``<endpoint>/<bucket>/<key>``) and AWS
Signature Version 4 from :mod:`csarc_skypiea.store.sigv4`, so no SDK is
needed. Writes are write-once: the backend refuses a key that exists, and
sends ``If-None-Match: *`` so that the server refuses a concurrent write
too. The server checks the body against ``x-amz-content-sha256``.
"""

import hashlib
import re
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPMessage
from typing import IO, BinaryIO, Protocol, cast
from urllib.parse import urlsplit

from csarc_skypiea.net import USER_AGENT, NetworkError, check_url
from csarc_skypiea.store import sigv4
from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    DigestMismatchError,
    ObjectExistsError,
    RemoteStoreError,
)

TIMEOUT_SECONDS = 60
SPOOL_BYTES = 8 * 1024 * 1024
MAX_PUT_BYTES = 5 * 1024**3
DEFAULT_REGION = "auto"
_CODE = re.compile(rb"<Code>([^<]{1,100})</Code>")


@dataclass(frozen=True)
class Reply:
    """One HTTP response from the storage service.

    Attributes:
        status: The HTTP status code.
        headers: The response headers with lower-case names.
        body: The response body as a stream; the caller closes it.
    """

    status: int
    headers: Mapping[str, str]
    body: BinaryIO


class Transport(Protocol):
    """Sends one HTTP request; tests replace it with a fake service."""

    def send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: BinaryIO | None = None,
    ) -> Reply:
        """Send a request and return the response, error statuses included.

        Raises:
            NetworkError: No response arrived.
        """
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        # A redirect would carry the signature to another URL.
        return None


class UrllibTransport:
    """A :class:`Transport` built on :mod:`urllib.request`."""

    def __init__(self, timeout: float = TIMEOUT_SECONDS) -> None:
        """Set the timeout in seconds."""
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect())

    def send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: BinaryIO | None = None,
    ) -> Reply:
        """Send a request; an HTTP error status is a reply, not an error."""
        request = urllib.request.Request(  # noqa: S310 (scheme checked)
            check_url(url), data=body, headers=dict(headers), method=method
        )
        try:
            response = self._opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            response = error
        except (urllib.error.URLError, OSError) as error:
            raise NetworkError(
                f"Request to '{urlsplit(url).netloc}' failed: {error}. "
                "Check the endpoint and the network."
            ) from None
        names = {k.lower(): v for k, v in response.headers.items()}
        return Reply(response.status or 0, names, cast("BinaryIO", response))


def _error_code(reply: Reply) -> str:
    with reply.body:
        match = _CODE.search(reply.body.read(4096))
    return match.group(1).decode(errors="replace") if match else "no code"


class S3Backend:
    """Store objects in one bucket of an S3-compatible service."""

    def __init__(
        self,
        endpoint: str,
        bucket: str,
        credentials: sigv4.Credentials,
        *,
        region: str = DEFAULT_REGION,
        transport: Transport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Use ``bucket`` at ``endpoint``, such as ``https://host``.

        Raises:
            NetworkError: The endpoint is not an http or https URL.
        """
        parts = urlsplit(check_url(endpoint))
        self.scheme = parts.scheme
        self.host = parts.netloc
        self.base_path = parts.path.rstrip("/")
        self.bucket = bucket
        self.region = region
        self.credentials = credentials
        self.transport = transport or UrllibTransport()
        self.clock = clock or (lambda: datetime.now(UTC))

    def __repr__(self) -> str:
        """Return a form without credentials."""
        return f"S3Backend({self.host!r}, bucket={self.bucket!r})"

    # Requests.

    def _path(self, key: str) -> str:
        return f"{self.base_path}/{self.bucket}/{key}"

    def _url(self, key: str, query: str = "") -> str:
        encoded = sigv4.encode_path(self._path(key))
        tail = f"?{query}" if query else ""
        return f"{self.scheme}://{self.host}{encoded}{tail}"

    def _send(
        self,
        method: str,
        key: str,
        *,
        extra: Mapping[str, str] | None = None,
        body: BinaryIO | None = None,
        payload_hash: str = sigv4.EMPTY_SHA256,
        length: int | None = None,
    ) -> Reply:
        date = sigv4.amz_date(self.clock())
        signed = {
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": date,
            **(extra or {}),
        }
        request = sigv4.Request(
            method, self.host, self._path(key), (), tuple(signed.items())
        )
        headers = {
            **signed,
            "Authorization": sigv4.authorization(
                request, payload_hash, self.credentials, self.region, date
            ),
            "User-Agent": USER_AGENT,
        }
        if length is not None:
            headers["Content-Length"] = str(length)
        return self.transport.send(method, self._url(key), headers, body)

    def _fail(self, action: str, key: str, reply: Reply) -> RemoteStoreError:
        code = _error_code(reply)
        hint = (
            "Check the credentials and the bucket permissions."
            if reply.status in (401, 403)
            else "Try again later, or check the service status."
        )
        return RemoteStoreError(
            f"{action} of '{key}' in bucket '{self.bucket}' failed: HTTP "
            f"{reply.status} ({code}). {hint}"
        )

    def _missing(self, key: str) -> BlobNotFoundError:
        return BlobNotFoundError(
            f"Object '{key}' is missing: bucket '{self.bucket}' has no such "
            "object. Add the file to the store first."
        )

    # Backend.

    def exists(self, key: str) -> bool:
        """Return whether an object exists at ``key``."""
        reply = self._send("HEAD", key)
        if reply.status in (200, 404):
            reply.body.close()
            return reply.status == 200
        raise self._fail("Lookup", key, reply)

    def open(self, key: str) -> BinaryIO:
        """Open the object at ``key`` as a stream from the service."""
        reply = self._send("GET", key)
        if reply.status == 200:
            return reply.body
        if reply.status == 404:
            reply.body.close()
            raise self._missing(key)
        raise self._fail("Read", key, reply)

    def read_range(self, key: str, start: int, length: int) -> bytes:
        """Return up to ``length`` bytes of ``key`` from offset ``start``.

        Fewer bytes come back only when the object ends sooner.

        Raises:
            BlobNotFoundError: No object exists at ``key``.
            RemoteStoreError: The service ignored the range, or the range
                starts past the end of the object.
        """
        if start < 0 or length < 1:
            raise ValueError(
                f"Range start {start}, length {length} is not valid: use a "
                "start of 0 or more and a length of 1 or more."
            )
        reply = self._send(
            "GET", key, extra={"range": f"bytes={start}-{start + length - 1}"}
        )
        if reply.status == 206:
            with reply.body:
                return reply.body.read(length)
        if reply.status == 404:
            reply.body.close()
            raise self._missing(key)
        if reply.status == 200:
            reply.body.close()
            raise RemoteStoreError(
                f"Range read of '{key}' failed: bucket '{self.bucket}' sent "
                "the whole object instead of the range. Use a service that "
                "supports HTTP Range requests."
            )
        raise self._fail("Range read", key, reply)

    def create(self, key: str, chunks: Iterable[bytes], sha256: str) -> None:
        """Upload a new object at ``key``; never replace one."""
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES) as spool:
            digest = hashlib.sha256()
            size = 0
            for chunk in chunks:
                digest.update(chunk)
                size += len(chunk)
                spool.write(chunk)
            if digest.hexdigest() != sha256:
                raise DigestMismatchError(
                    f"Write of '{key}' was refused: the bytes have sha256 "
                    f"'{digest.hexdigest()}', not '{sha256}'. Check that the "
                    "source file did not change during the write."
                )
            if size > MAX_PUT_BYTES:
                raise RemoteStoreError(
                    f"Write of '{key}' was refused: {size} bytes is more "
                    "than one upload allows (5 GiB). Split the file first."
                )
            if self.exists(key):
                raise self._exists(key)
            spool.seek(0)
            reply = self._send(
                "PUT",
                key,
                extra={"if-none-match": "*"},
                body=cast("BinaryIO", spool),
                payload_hash=sha256,
                length=size,
            )
        if reply.status == 412:
            reply.body.close()
            raise self._exists(key)
        if not 200 <= reply.status < 300:
            raise self._fail("Write", key, reply)
        reply.body.close()

    def presign(self, key: str, expires: int) -> str:
        """Return a GET URL for ``key`` that works for ``expires`` seconds.

        Readers may add a ``Range`` header to the request.

        Raises:
            ValueError: ``expires`` is not between 1 second and 7 days.
        """
        date = sigv4.amz_date(self.clock())
        request = sigv4.Request("GET", self.host, self._path(key))
        query = sigv4.presigned_query(
            request, self.credentials, self.region, date, expires
        )
        return self._url(key, query)

    def _exists(self, key: str) -> ObjectExistsError:
        return ObjectExistsError(
            f"Write of '{key}' was refused: an object already exists there "
            "and store objects never change. Verify the existing object."
        )
