"""AWS Signature Version 4 for S3-compatible storage.

S3, Cloudflare R2, and MinIO all accept these signatures, so the S3 backend
needs no third-party SDK. Only the parts that S3 object requests use are
here: signed headers, and presigned URLs for GET requests.
"""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "s3"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
MAX_PRESIGN_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class Credentials:
    """An access key pair.

    The secret never appears in ``repr`` so that it stays out of logs and
    error messages.
    """

    access_key_id: str
    secret_access_key: str

    def __repr__(self) -> str:
        """Return a form that hides the secret."""
        return f"Credentials(access_key_id={self.access_key_id!r}, ...)"


@dataclass(frozen=True)
class Request:
    """The parts of an HTTP request that the signature covers.

    Attributes:
        method: The HTTP method, such as ``GET``.
        host: The ``Host`` header value, with the port when it is not the
            default one.
        path: The path, not yet percent-encoded.
        query: Query parameters, not yet percent-encoded.
        headers: Headers to sign besides ``host``.
    """

    method: str
    host: str
    path: str
    query: tuple[tuple[str, str], ...] = ()
    headers: tuple[tuple[str, str], ...] = ()


def amz_date(now: datetime) -> str:
    """Return ``now`` in the ``YYYYMMDDTHHMMSSZ`` form, in UTC."""
    return now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _encode(value: str, *, keep_slash: bool = False) -> str:
    return quote(value, safe="-_.~/" if keep_slash else "-_.~")


def encode_path(path: str) -> str:
    """Return ``path`` percent-encoded as S3 expects; slashes stay."""
    return _encode(path, keep_slash=True)


def canonical_query(query: tuple[tuple[str, str], ...]) -> str:
    """Return the query in canonical form: encoded and sorted."""
    pairs = sorted((_encode(k), _encode(v)) for k, v in query)
    return "&".join(f"{k}={v}" for k, v in pairs)


def _canonical_headers(request: Request) -> tuple[str, str]:
    headers = {"host": request.host.strip()}
    for name, value in request.headers:
        headers[name.lower()] = " ".join(value.split())
    names = sorted(headers)
    lines = "".join(f"{name}:{headers[name]}\n" for name in names)
    return lines, ";".join(names)


def canonical_request(request: Request, payload_hash: str) -> tuple[str, str]:
    """Return the canonical request and its signed header list."""
    lines, signed = _canonical_headers(request)
    text = "\n".join(
        (
            request.method,
            encode_path(request.path),
            canonical_query(request.query),
            lines,
            signed,
            payload_hash,
        )
    )
    return text, signed


def _scope(date: str, region: str) -> str:
    return f"{date[:8]}/{region}/{SERVICE}/aws4_request"


def _signing_key(secret: str, date: str, region: str) -> bytes:
    key = ("AWS4" + secret).encode()
    for part in (date[:8], region, SERVICE, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


def signature(
    request: Request,
    payload_hash: str,
    credentials: Credentials,
    region: str,
    date: str,
) -> tuple[str, str]:
    """Return the hex signature and the signed header list.

    Args:
        request: The request to sign. For header signing, its headers must
            include ``x-amz-date`` and ``x-amz-content-sha256``.
        payload_hash: The hex sha256 of the body, or ``UNSIGNED-PAYLOAD``.
        credentials: The key pair.
        region: The signing region, such as ``auto`` for R2.
        date: The request time from :func:`amz_date`.
    """
    text, signed = canonical_request(request, payload_hash)
    to_sign = "\n".join(
        (
            ALGORITHM,
            date,
            _scope(date, region),
            hashlib.sha256(text.encode()).hexdigest(),
        )
    )
    key = _signing_key(credentials.secret_access_key, date, region)
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest(), signed


def authorization(
    request: Request,
    payload_hash: str,
    credentials: Credentials,
    region: str,
    date: str,
) -> str:
    """Return the ``Authorization`` header value for ``request``."""
    sig, signed = signature(request, payload_hash, credentials, region, date)
    return (
        f"{ALGORITHM} Credential={credentials.access_key_id}/"
        f"{_scope(date, region)}, SignedHeaders={signed}, Signature={sig}"
    )


def presigned_query(
    request: Request,
    credentials: Credentials,
    region: str,
    date: str,
    expires: int,
) -> str:
    """Return the query string of a presigned URL for ``request``.

    The URL signs only the ``host`` header and leaves the body unsigned,
    so a reader can add a ``Range`` header to fetch part of the object.

    Raises:
        ValueError: ``expires`` is not between 1 second and 7 days.
    """
    if not 1 <= expires <= MAX_PRESIGN_SECONDS:
        raise ValueError(
            f"Link lifetime {expires} s is not allowed: S3 accepts 1 to "
            f"{MAX_PRESIGN_SECONDS} seconds. Choose a shorter lifetime."
        )
    query = (
        *request.query,
        ("X-Amz-Algorithm", ALGORITHM),
        (
            "X-Amz-Credential",
            f"{credentials.access_key_id}/{_scope(date, region)}",
        ),
        ("X-Amz-Date", date),
        ("X-Amz-Expires", str(expires)),
        ("X-Amz-SignedHeaders", "host"),
    )
    unsigned = Request(request.method, request.host, request.path, query)
    sig, _ = signature(unsigned, UNSIGNED_PAYLOAD, credentials, region, date)
    return canonical_query((*query, ("X-Amz-Signature", sig)))
