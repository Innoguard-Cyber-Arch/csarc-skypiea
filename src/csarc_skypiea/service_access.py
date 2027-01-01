"""Verify the token that Cloudflare Access adds to a request.

Used by the ``cloudflare-access`` identity mode of the login service. The
token must be signed with RS256 by a key that the team publishes, chosen by
its ``kid``; it must name the configured issuer and audience, be inside its
``exp`` and ``nbf`` times and hold the same email as ``X-CSARC-Email``.
Anything that cannot be checked is refused. The token is never logged.

The keys are kept for :data:`KEY_SECONDS` and then read again, so a key the
team removed stops working; an unknown ``kid`` reads them again at once, but
not more often than every :data:`RETRY_SECONDS`.
"""

import importlib
import json
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from csarc_skypiea.net import USER_AGENT

TOKEN_HEADER = "Cf-Access-Jwt-Assertion"  # noqa: S105 - a header name
ALGORITHM = "RS256"
KEY_SECONDS = 3600.0
RETRY_SECONDS = 60.0
LEEWAY_SECONDS = 30
TIMEOUT_SECONDS = 10
MAX_TOKEN = 8192
MAX_CERTS_BYTES = 64 * 1024


class AccessUnavailableError(Exception):
    """The package that checks signatures is not installed."""


class KeysUnavailableError(Exception):
    """There are no keys recent enough to check a token with."""


class TokenError(Exception):
    """The token is refused; ``reason`` is the code for the audit record."""

    def __init__(self, reason: str) -> None:
        """Keep the reason code."""
        super().__init__(reason)
        self.reason = reason


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        """Follow nothing: the keys come from the configured host only."""


def fetch_certs(url: str) -> bytes:
    """Read the key document over HTTPS.

    Raises:
        OSError: The request failed or did not answer 200.
    """
    if not url.startswith("https://"):
        raise OSError("keys are read over HTTPS only")
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    with opener.open(request, timeout=TIMEOUT_SECONDS) as reply:
        return reply.read(MAX_CERTS_BYTES + 1)


class AccessVerifier:
    """Check Access tokens against the published keys of one team."""

    def __init__(
        self,
        team_domain: str,
        audience: str,
        *,
        fetch: Callable[[str], bytes] = fetch_certs,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Remember the settings; the keys are read on first use.

        Raises:
            AccessUnavailableError: ``pyjwt`` or ``cryptography`` is missing.
            ValueError: A setting is empty.
        """
        if not team_domain or not audience:
            raise ValueError("the team domain and the audience are required")
        try:
            self._jwt: Any = importlib.import_module("jwt")
            importlib.import_module("cryptography")
        except ImportError as error:
            raise AccessUnavailableError(
                "The 'cloudflare-access' mode needs the packages of "
                "'csarc-skypiea[access]', which are not installed."
            ) from error
        self.issuer = f"https://{team_domain}"
        self.certs_url = f"{self.issuer}/cdn-cgi/access/certs"
        self.audience = audience
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, Any] = {}
        self._read_at: float | None = None
        self._tried_at: float | None = None

    def verify(self, token: str, email: str) -> None:
        """Accept ``token`` for ``email`` or say why not.

        Raises:
            TokenError: The token is not valid for this request.
            KeysUnavailableError: The keys cannot be read.
        """
        if len(token) > MAX_TOKEN:
            raise TokenError("token-invalid")
        jwt = self._jwt
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise TokenError("token-invalid") from error
        kid = header.get("kid")
        if header.get("alg") != ALGORITHM or not isinstance(kid, str):
            raise TokenError("token-invalid")
        key = self._key(kid)
        try:
            claims: Mapping[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],
                audience=self.audience,
                issuer=self.issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "nbf", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError as error:
            raise TokenError("token-expired") from error
        except jwt.ImmatureSignatureError as error:
            raise TokenError("token-not-yet-valid") from error
        except jwt.InvalidAudienceError as error:
            raise TokenError("token-audience") from error
        except jwt.InvalidIssuerError as error:
            raise TokenError("token-issuer") from error
        except jwt.PyJWTError as error:
            raise TokenError("token-invalid") from error
        claimed = claims.get("email")
        if not isinstance(claimed, str) or claimed.lower() != email.lower():
            raise TokenError("token-email-mismatch")

    def _key(self, kid: str) -> object:
        with self._lock:
            now = self._clock()
            if not (self._fresh(now) and kid in self._keys) and (
                self._tried_at is None or now - self._tried_at >= RETRY_SECONDS
            ):
                self._tried_at = now
                self._read(now)
            if not self._fresh(now):
                raise KeysUnavailableError
            if kid not in self._keys:
                raise TokenError("token-unknown-key")
            return self._keys[kid]

    def _fresh(self, now: float) -> bool:
        return self._read_at is not None and now - self._read_at < KEY_SECONDS

    def _read(self, now: float) -> None:
        """Replace the keys by the published ones; keep them on a failure."""
        try:
            data = self._fetch(self.certs_url)
            if len(data) > MAX_CERTS_BYTES:
                return
            keys = {
                entry["kid"]: self._jwt.PyJWK(entry, algorithm=ALGORITHM).key
                for entry in json.loads(data)["keys"]
                if entry.get("kty") == "RSA" and isinstance(entry["kid"], str)
            }
        # Whatever the document holds, a bad one must only leave no new keys.
        except Exception:
            return
        if keys:
            self._keys = keys
            self._read_at = now
