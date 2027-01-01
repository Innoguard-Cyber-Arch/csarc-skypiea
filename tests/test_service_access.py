"""Tests for the ``cloudflare-access`` identity mode (Issue #246).

Keys are made here and the key document is handed to the verifier, so no
test reaches the network. Team, audience and emails are invented.
"""

import http.client
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from test_gui import loopback_only

from csarc_skypiea.config import ConfigError, ServiceConfig, load_config
from csarc_skypiea.service import ServiceServer, ServiceSettings, settings
from csarc_skypiea.service_access import (
    KEY_SECONDS,
    RETRY_SECONDS,
    AccessVerifier,
    KeysUnavailableError,
    TokenError,
)
from csarc_skypiea.service_audit import AuditLog, iter_records
from csarc_skypiea.service_policy import FileRoster, Roster

_ = loopback_only

TEAM = "example-team.cloudflareaccess.com"
AUDIENCE = "a" * 64
EMAIL = "member@example.test"
KEYS = {
    name: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for name in ("one", "two")
}


def document(*kids: str) -> bytes:
    keys = []
    for kid in kids:
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(
            KEYS[kid].public_key(), as_dict=True
        )
        keys.append(jwk | {"kid": kid, "alg": "RS256"})
    return json.dumps({"keys": keys}).encode()


def token(
    kid: str = "one", signer: str | None = None, **changes: object
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"https://{TEAM}",
        "aud": [AUDIENCE],
        "exp": now + 600,
        "nbf": now - 60,
        "email": EMAIL,
    } | changes
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(
        claims, KEYS[signer or kid], algorithm="RS256", headers={"kid": kid}
    )


class Certs:
    """The published keys, as a test wants them."""

    def __init__(self, *kids: str) -> None:
        self.kids = kids
        self.down = False
        self.urls: list[str] = []
        self.now = 1000.0

    def fetch(self, url: str) -> bytes:
        self.urls.append(url)
        if self.down:
            raise OSError("down")
        return document(*self.kids)

    def verifier(self) -> AccessVerifier:
        return AccessVerifier(
            TEAM, AUDIENCE, fetch=self.fetch, clock=lambda: self.now
        )


def reason(verifier: AccessVerifier, text: str, email: str = EMAIL) -> str:
    with pytest.raises(TokenError) as caught:
        verifier.verify(text, email)
    return caught.value.reason


def test_a_valid_token_is_accepted_and_the_keys_are_reused() -> None:
    certs = Certs("one")
    verifier = certs.verifier()
    verifier.verify(token(), EMAIL)
    verifier.verify(token(), EMAIL.upper())
    assert certs.urls == [f"https://{TEAM}/cdn-cgi/access/certs"]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"exp": 1}, "token-expired"),
        ({"nbf": 2**33}, "token-not-yet-valid"),
        ({"aud": ["b" * 64]}, "token-audience"),
        ({"iss": "https://other.cloudflareaccess.com"}, "token-issuer"),
        ({"email": "other@example.test"}, "token-email-mismatch"),
        ({"email": None}, "token-email-mismatch"),
        ({"exp": None}, "token-invalid"),
        ({"nbf": None}, "token-invalid"),
        ({"aud": None}, "token-invalid"),
        ({"iss": None}, "token-invalid"),
    ],
)
def test_a_wrong_claim_is_refused(
    changes: dict[str, Any], expected: str
) -> None:
    assert reason(Certs("one").verifier(), token(**changes)) == expected


def test_a_bad_signature_or_algorithm_is_refused() -> None:
    verifier = Certs("one").verifier()
    assert reason(verifier, token(signer="two")) == "token-invalid"
    shared = jwt.encode(
        {"email": EMAIL}, "s" * 32, algorithm="HS256", headers={"kid": "one"}
    )
    assert reason(verifier, shared) == "token-invalid"
    unsigned = jwt.encode(
        {"email": EMAIL}, "", algorithm="none", headers={"kid": "one"}
    )
    assert reason(verifier, unsigned) == "token-invalid"
    assert reason(verifier, "not-a-token") == "token-invalid"
    assert reason(verifier, "a" * 9000) == "token-invalid"


def test_rotation_reads_a_new_key_but_not_too_often() -> None:
    certs = Certs("one")
    verifier = certs.verifier()
    verifier.verify(token(), EMAIL)
    certs.kids = ("one", "two")
    assert reason(verifier, token("two")) == "token-unknown-key"
    certs.now += RETRY_SECONDS
    verifier.verify(token("two"), EMAIL)
    assert len(certs.urls) == 2


def test_a_removed_key_stops_working_after_the_cache_time() -> None:
    certs = Certs("one")
    verifier = certs.verifier()
    verifier.verify(token(), EMAIL)
    certs.kids = ("two",)
    certs.now += KEY_SECONDS
    assert reason(verifier, token()) == "token-unknown-key"


def test_without_recent_keys_everything_is_refused() -> None:
    certs = Certs("one")
    certs.down = True
    with pytest.raises(KeysUnavailableError):
        certs.verifier().verify(token(), EMAIL)
    certs.down = False
    verifier = certs.verifier()
    verifier.verify(token(), EMAIL)
    certs.down = True
    certs.now += KEY_SECONDS
    with pytest.raises(KeysUnavailableError):
        verifier.verify(token(), EMAIL)


def roster_file(folder: Path, text: str | None = None) -> Path:
    path = folder / "roles.toml"
    if text is None:
        # Another case than the header, as a person would write it.
        text = f'[users."{EMAIL.title()}"]\nroles = ["users"]\n'
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[ServiceServer, Certs, Path]]:
    certs = Certs("one")
    audit = tmp_path / "audit.jsonl"
    server = ServiceServer(
        ServiceSettings(
            "127.0.0.1",
            0,
            "cloudflare-access",
            access_team_domain=TEAM,
            access_audience=AUDIENCE,
        ),
        AuditLog(audit),
        Roster(FileRoster(roster_file(tmp_path)), {"team": ("public",)}),
        verifier=certs.verifier(),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, certs, audit
    server.shutdown()
    server.server_close()


def ask(
    server: ServiceServer, *tokens: str, path: str = "/x", role: str = "users"
) -> int:
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.putrequest("GET", path)
    connection.putheader("X-CSARC-Email", EMAIL)
    connection.putheader("X-CSARC-Role", role)
    for value in tokens:
        connection.putheader("Cf-Access-Jwt-Assertion", value)
    connection.endheaders()
    status = connection.getresponse().status
    connection.close()
    return status


def test_the_service_needs_the_token_as_well_as_the_headers(
    served: tuple[ServiceServer, Certs, Path],
) -> None:
    server, certs, audit = served
    assert ask(server) == 401
    assert ask(server, token(), token()) == 401
    assert ask(server, token(email="other@example.test")) == 401
    assert ask(server, token()) == 404
    assert ask(server, path="/health") == 200
    certs.down = True
    certs.now += KEY_SECONDS
    assert ask(server, token()) == 503
    reasons = [record.reason for record in iter_records(audit)]
    assert reasons == [
        "token-missing",
        "token-duplicate",
        "token-email-mismatch",
        "keys-unavailable",
    ]


def test_a_role_the_roster_does_not_give_the_email_is_refused(
    served: tuple[ServiceServer, Certs, Path],
) -> None:
    server, _, audit = served
    assert ask(server, token(), role="admins") == 401
    assert ask(server, token(), role="users") == 404
    assert [record.reason for record in iter_records(audit)] == [
        "role-not-granted"
    ]


@pytest.mark.parametrize(
    "text",
    [
        '[roles.users]\nteam = "public"\n',
        '[users."other@example.test"]\nroles = ["users"]\n',
        f'[users."{EMAIL}"]\nroles = ["users"]\n'
        f'[users."{EMAIL.upper()}"]\nroles = ["users"]\n',
    ],
)
def test_an_email_without_one_roster_entry_gets_no_role(
    served: tuple[ServiceServer, Certs, Path], tmp_path: Path, text: str
) -> None:
    server, _certs, _audit = served
    server.roster = Roster(
        FileRoster(roster_file(tmp_path, text)), {"team": ("public",)}
    )
    assert ask(server, token()) == 401
    server.roster = None
    assert ask(server, token()) == 401


def config_of(tmp_path: Path, lines: str) -> ServiceConfig:
    path = tmp_path / "config.toml"
    path.write_text(
        'default_workspace = "team"\n[workspaces.team]\n'
        f'path = "{tmp_path}"\nclassification = ["public"]\n'
        f"[service]\n{lines}",
        encoding="utf-8",
    )
    return load_config(path).service


def test_the_mode_is_configured_with_both_values(tmp_path: Path) -> None:
    read = config_of(
        tmp_path,
        'identity = "cloudflare-access"\n'
        f'access_team_domain = "{TEAM}"\naccess_audience = "{AUDIENCE}"\n',
    )
    checked = settings(read)
    assert (checked.access_team_domain, checked.access_audience) == (
        TEAM,
        AUDIENCE,
    )


@pytest.mark.parametrize(
    "lines",
    [
        'identity = "cloudflare-access"\n',
        f'identity = "cloudflare-access"\naccess_team_domain = "{TEAM}"\n',
        'identity = "cloudflare-access"\n'
        'access_team_domain = "example.test"\naccess_audience = "abc"\n',
        'identity = "cloudflare-access"\n'
        f'access_team_domain = "{TEAM}"\naccess_audience = ""\n',
        f'identity = "trusted-headers"\naccess_audience = "{AUDIENCE}"\n',
    ],
)
def test_a_partial_or_unused_setting_is_refused(
    tmp_path: Path, lines: str
) -> None:
    with pytest.raises(ConfigError):
        config_of(tmp_path, lines)
