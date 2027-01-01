"""Tests for ``scripts/acceptance_check.py`` (Issue #246).

The script runs against a real service behind a small gateway that stands in
for the login: it turns a made-up token into the identity headers and drops
the ones the client sent. Every name, token and file is invented and every
address is loopback.
"""

import hashlib
import http.client
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_gui import loopback_only
from test_service_originals import local_store
from test_service_view import (
    FRONT,
    LEVELS,
    ROSTER_TEXT,
    WORKSPACE,
    make_card,
    write,
    write_island,
)

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.service import ServiceServer, ServiceSettings
from csarc_skypiea.service_access import TokenError
from csarc_skypiea.service_audit import AuditLog
from csarc_skypiea.service_limits import Limiter, Limits
from csarc_skypiea.service_original import Stores
from csarc_skypiea.service_policy import FileRoster, Roster
from csarc_skypiea.service_view import Catalog
from scripts import acceptance_check

_ = loopback_only

ROLES = ("admins", "developers", "testers", "users")
TOKENS = {role: f"token-{role}" for role in ROLES}
EMAILS = {role: f"{role}@example.test" for role in ROLES}
ORIGINAL = b"A private original\n" * 20


class Verifier:
    """Stands in for the Access token check."""

    def verify(self, token: str, email: str) -> None:
        role = email.partition("@")[0]
        if token != TOKENS.get(role):
            raise TokenError("token-invalid")


def serve(server: ThreadingHTTPServer) -> Iterator[str]:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class GatewayServer(ThreadingHTTPServer):
    # Set to True to make the gateway keep the headers the client sent.
    keeps_client_headers = False


@dataclass
class World:
    settings: dict[str, str]
    gateway: GatewayServer


def gateway_for(service: str) -> GatewayServer:
    port = int(service.rsplit(":", 1)[1])

    class Gateway(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            token = self.headers.get("cf-access-token", "")
            role = next((r for r, t in TOKENS.items() if t == token), None)
            if role is None:
                self.send_response(302)
                self.send_header("Location", "/cdn-cgi/access/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            headers = {
                "X-CSARC-Email": EMAILS[role],
                "X-CSARC-Role": role,
                "Cf-Access-Jwt-Assertion": token,
            }
            if gateway.keeps_client_headers:
                for name in ("X-CSARC-Email", "X-CSARC-Role"):
                    headers[name] = self.headers.get(name, headers[name])
            inner = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                inner.request("GET", self.path, headers=headers)
                answer = inner.getresponse()
                body = answer.read()
                self.send_response(answer.status)
                for name, value in answer.getheaders():
                    if name.lower() not in ("server", "date"):
                        self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)
            finally:
                inner.close()

        def log_message(self, format: str, *args: object) -> None:
            pass

    gateway = GatewayServer(("127.0.0.1", 0), Gateway)
    return gateway


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    notes = tmp_path / "notes"
    digest = "sha256:" + hashlib.sha256(ORIGINAL).hexdigest()
    for card in (
        make_card("open-2024", "public"),
        make_card("deep-2022", "private", digest),
        make_card("vault-2021", "secret"),
    ):
        CardRepository(notes).save(card)
    write(
        notes,
        "notes/open.md",
        FRONT.format(level="public") + "Fact [@w:open-2024].\n",
    )
    write(
        notes,
        "notes/vault.md",
        FRONT.format(level="secret") + "Claim [@w:vault-2021].\n",
    )
    write_island(notes, "pub", ["w:open-2024"])
    write_island(notes, "deep", ["w:deep-2022"])

    roster_file = tmp_path / "roster.toml"
    users = "".join(f'[users."{EMAILS[r]}"]\nroles = ["{r}"]\n' for r in ROLES)
    roster_file.write_text(ROSTER_TEXT + users)
    store = local_store(tmp_path / "store")
    store.put_bytes(ORIGINAL, level="private")
    audit = AuditLog(tmp_path / "audit.jsonl")
    service = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "cloudflare-access"),
        audit,
        Roster(FileRoster(roster_file), {"team": LEVELS}),
        Catalog([(WORKSPACE, notes)]),
        Limiter(Limits(), log=audit),
        lambda: False,
        Stores(lambda _: [store]),
        verifier=Verifier(),  # ty: ignore[invalid-argument-type]
    )
    for url in serve(service):
        gateway = gateway_for(url)
        for front in serve(gateway):
            service_log = tmp_path / "service.log"
            service_log.write_text("GET /api/me 200\n")
            settings = {
                "URL": front,
                "DIRECT_URL": url,
                "ROSTER": str(roster_file),
                "AUDIT_LOG": str(audit.path),
                "SERVICE_LOG": str(service_log),
                "EXPECT_STALE": "false",
                **{f"TOKEN_{r.upper()}": t for r, t in TOKENS.items()},
            }
            env = {f"CSARC_ACCEPTANCE_{k}": v for k, v in settings.items()}
            yield World(env, gateway)


def run(
    env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> tuple[int, str]:
    status = acceptance_check.main(env)
    return status, capsys.readouterr().out


def failed(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("FAIL")]


def test_a_sound_deployment_passes(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    env = world.settings | {"CSARC_ACCEPTANCE_RATE_REQUESTS": "200"}
    status, output = run(env, capsys)
    assert failed(output) == []
    # The top role has nothing hidden from it, so that proves nothing.
    assert [s for s in output.splitlines() if s.startswith("SKIP")] == [
        "SKIP hidden admins: no other account sees more, so nothing is proven"
    ]
    assert status == 3
    for name in ("hidden users", "original", "rate-limit", "direct"):
        assert f"PASS {name}" in output


def test_the_output_names_no_address_account_or_content(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    _, output = run(world.settings, capsys)
    for word in ("127.0.0.1", "token-", "example.test", "2024", "team"):
        assert word not in output


def test_a_gateway_that_keeps_client_headers_is_reported(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.gateway.keeps_client_headers = True
    _, output = run(world.settings, capsys)
    assert (
        "PASS forged-headers: status 401 as users, check that the gateway "
        "drops them" in output
    )


def test_a_site_that_answers_without_a_login_fails(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    env = world.settings | {
        "CSARC_ACCEPTANCE_URL": world.settings["CSARC_ACCEPTANCE_DIRECT_URL"]
    }
    status, output = run(env, capsys)
    assert status == 1
    assert "FAIL no-login /health: status 200" in output


def test_a_roster_that_differs_from_the_service_fails(
    world: World, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    other = tmp_path / "expected.toml"
    other.write_text('[roles.users]\nteam = "private"\n')
    env = world.settings | {"CSARC_ACCEPTANCE_ROSTER": str(other)}
    status, output = run(env, capsys)
    assert status == 1
    assert any(s.startswith("FAIL ceilings users") for s in failed(output))


def test_a_link_in_a_log_fails(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    log = Path(world.settings["CSARC_ACCEPTANCE_SERVICE_LOG"])
    log.write_text("GET /x?X-Amz-Signature=0 200\n")
    status, output = run(world.settings, capsys)
    assert status == 1
    assert failed(output) == ["FAIL no-link service log"]


def test_missing_settings_are_skipped_not_passed(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    keep = ("CSARC_ACCEPTANCE_URL", "CSARC_ACCEPTANCE_TOKEN_USERS")
    status, output = run({k: world.settings[k] for k in keep}, capsys)
    assert status == 3
    assert "SKIP direct" in output
    assert "SKIP original" in output
    assert "SKIP hidden users" in output


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"CSARC_ACCEPTANCE_URL": "http://service.example.test"},
        {"CSARC_ACCEPTANCE_URL": "https://service.example.test/path"},
    ],
)
def test_an_unusable_address_stops_without_repeating_it(
    env: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert acceptance_check.main(env) == 2
    assert "example.test" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "location", "expected"),
    [
        (401, "", True),
        (302, "https://login.example.test/x", True),
        (302, "/cdn-cgi/access/login", True),
        (302, "/index.html", False),
        (200, "", False),
    ],
)
def test_only_a_refusal_or_a_login_redirect_counts_as_closed(
    status: int, location: str, expected: bool
) -> None:
    answer = acceptance_check.Answer(status, {"location": location}, (), b"")
    got = acceptance_check.refused_without_login(
        "https://site.example.test", answer
    )
    assert got is expected
