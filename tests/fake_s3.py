"""An in-memory S3-compatible service for tests.

It checks every request the way S3 does where it matters to the backend:
the SigV4 signature (recomputed with the shared secret), the expiry of a
presigned URL, the body against ``x-amz-content-sha256``,
``If-None-Match: *``, and ``Range``. It never opens a socket.
"""

import hashlib
import io
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import BinaryIO
from urllib.parse import parse_qsl, unquote, urlsplit

from csarc_skypiea.store import sigv4
from csarc_skypiea.store.s3 import Reply

_AUTH = re.compile(
    r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/s3/aws4_request, "
    r"SignedHeaders=([a-z0-9;-]+), Signature=([0-9a-f]{64})"
)
START = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def _reply(status: int, body: bytes = b"", **headers: str) -> Reply:
    return Reply(status, headers, io.BytesIO(body))


def _error(status: int, code: str) -> Reply:
    return _reply(status, f"<Error><Code>{code}</Code></Error>".encode())


@dataclass
class Clock:
    """A clock that tests move by hand."""

    now: datetime = START

    def __call__(self) -> datetime:
        """Return the current fake time."""
        return self.now

    def advance(self, seconds: int) -> None:
        """Move the clock forward."""
        self.now += timedelta(seconds=seconds)


@dataclass
class FakeS3:
    """One bucket with one key pair.

    Attributes:
        credentials: The only key pair the service accepts.
        clock: The service time, for presigned URL expiry.
        bucket: The bucket name.
        region: The signing region the service expects.
        objects: Stored objects by key.
        honor_range: Whether GET honors ``Range``; some servers do not.
        hide_from_head: Keys that HEAD reports as missing, to act out a
            concurrent writer.
        requests: Each request as (method, key, lower-case headers).
    """

    credentials: sigv4.Credentials
    clock: Callable[[], datetime] = field(default_factory=Clock)
    bucket: str = "example-bucket"
    region: str = "auto"
    objects: dict[str, bytes] = field(default_factory=dict)
    honor_range: bool = True
    hide_from_head: set[str] = field(default_factory=set)
    requests: list[tuple[str, str, dict[str, str]]] = field(
        default_factory=list
    )

    def send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: BinaryIO | None = None,
    ) -> Reply:
        """Answer one request."""
        parts = urlsplit(url)
        path = unquote(parts.path)
        lower = {k.lower(): v for k, v in headers.items()}
        bucket, _, key = path.lstrip("/").partition("/")
        self.requests.append((method, key, lower))
        data = body.read() if body is not None else b""
        if bucket != self.bucket:
            return _error(404, "NoSuchBucket")
        if parts.query:
            query = tuple(parse_qsl(parts.query, keep_blank_values=True))
            problem = self._check_presigned(method, parts.netloc, path, query)
        else:
            problem = self._check_signed(method, parts.netloc, path, lower)
        if problem:
            return _error(403, problem)
        claimed = lower.get("x-amz-content-sha256", sigv4.UNSIGNED_PAYLOAD)
        if (
            claimed != sigv4.UNSIGNED_PAYLOAD
            and hashlib.sha256(data).hexdigest() != claimed
        ):
            return _error(400, "XAmzContentSHA256Mismatch")
        if method == "HEAD":
            found = key in self.objects and key not in self.hide_from_head
            return _reply(200 if found else 404)
        if method == "PUT":
            return self._put(key, data, lower)
        if method == "GET":
            return self._get(key, lower)
        return _error(405, "MethodNotAllowed")

    def _put(self, key: str, data: bytes, headers: dict[str, str]) -> Reply:
        if headers.get("if-none-match") == "*" and key in self.objects:
            return _error(412, "PreconditionFailed")
        self.objects[key] = data
        return _reply(200)

    def _get(self, key: str, headers: dict[str, str]) -> Reply:
        if key not in self.objects:
            return _error(404, "NoSuchKey")
        data = self.objects[key]
        wanted = headers.get("range")
        if not wanted or not self.honor_range:
            return _reply(200, data)
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", wanted)
        if not match:
            return _error(400, "InvalidArgument")
        start, end = int(match.group(1)), int(match.group(2))
        if start >= len(data):
            return _error(416, "InvalidRange")
        end = min(end, len(data) - 1)
        return _reply(
            206,
            data[start : end + 1],
            **{"content-range": f"bytes {start}-{end}/{len(data)}"},
        )

    def _check_signed(
        self, method: str, host: str, path: str, headers: dict[str, str]
    ) -> str | None:
        match = _AUTH.fullmatch(headers.get("authorization", ""))
        if not match:
            return "AccessDenied"
        key_id, day, region, signed, given = match.groups()
        if key_id != self.credentials.access_key_id:
            return "InvalidAccessKeyId"
        date = headers.get("x-amz-date", "")
        names = signed.split(";")
        if (
            region != self.region
            or not date.startswith(day)
            or not {"host", "x-amz-date", "x-amz-content-sha256"} <= set(names)
            or any(n != "host" and n not in headers for n in names)
        ):
            return "AuthorizationHeaderMalformed"
        request = sigv4.Request(
            method,
            host,
            path,
            (),
            tuple((n, headers[n]) for n in names if n != "host"),
        )
        expected, _ = sigv4.signature(
            request,
            headers["x-amz-content-sha256"],
            self.credentials,
            self.region,
            date,
        )
        return None if expected == given else "SignatureDoesNotMatch"

    def _check_presigned(
        self,
        method: str,
        host: str,
        path: str,
        query: tuple[tuple[str, str], ...],
    ) -> str | None:
        values = dict(query)
        given = values.get("X-Amz-Signature", "")
        rest = tuple((k, v) for k, v in query if k != "X-Amz-Signature")
        date = values.get("X-Amz-Date", "")
        scope = f"{date[:8]}/{self.region}/s3/aws4_request"
        if values.get("X-Amz-Credential") != (
            f"{self.credentials.access_key_id}/{scope}"
        ):
            return "InvalidAccessKeyId"
        issued = datetime.strptime(date, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        expires = int(values.get("X-Amz-Expires", "0"))
        if self.clock() > issued + timedelta(seconds=expires):
            return "AccessDenied"
        request = sigv4.Request(method, host, path, rest)
        expected, _ = sigv4.signature(
            request,
            sigv4.UNSIGNED_PAYLOAD,
            self.credentials,
            self.region,
            date,
        )
        return None if expected == given else "SignatureDoesNotMatch"
