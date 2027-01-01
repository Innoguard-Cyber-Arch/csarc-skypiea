"""Tests for the trusted-header identity of the login service (S2).

The gateway on the same machine sends the verified email and role in
``X-CSARC-Email`` and ``X-CSARC-Role``. Threats T1, T2 and T4 of
``docs/threat-models/hosted-service.md``. Only fake data is used.
"""

import http.client
import json
import threading
from collections.abc import Iterator, Mapping
from email.message import Message
from pathlib import Path

import pytest
from test_gui import loopback_only

from csarc_skypiea import service
from csarc_skypiea.service import (
    ROLES,
    Refusal,
    ServiceServer,
    ServiceSettings,
    identify,
    peer_is_loopback,
)
from csarc_skypiea.service_audit import AuditLog, verify
from csarc_skypiea.service_limits import Limiter, LimitError, Limits
from csarc_skypiea.service_policy import (
    FileRoster,
    Item,
    Roster,
    RosterError,
    visible,
)

_ = loopback_only

EMAIL = "user@example.test"
LEVELS = ("public", "personal", "private")
# Fake role ceilings: role names only, no person.
ROSTER_TEXT = (
    '[roles.admins]\nteam = "private"\n'
    '[roles.developers]\nteam = "private"\n'
    '[roles.testers]\nteam = "public"\n'
    '[roles.users]\nteam = "public"\n'
)


def headers(*pairs: tuple[str, str]) -> Message:
    message = Message()
    for name, value in pairs:
        message[name] = value
    return message


@pytest.fixture
def roster_file(tmp_path: Path) -> Path:
    path = tmp_path / "roles.toml"
    path.write_text(ROSTER_TEXT)
    return path


@pytest.fixture
def audit_path(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


@pytest.fixture
def running(roster_file: Path, audit_path: Path) -> Iterator[ServiceServer]:
    server = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "trusted-headers"),
        AuditLog(audit_path),
        Roster(FileRoster(roster_file), {"team": LEVELS}),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def get(
    server: ServiceServer,
    path: str,
    sent: tuple[tuple[str, str], ...] = (),
) -> int:
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(str(host), port, timeout=5)
    try:
        connection.putrequest("GET", path)
        for name, value in sent:
            connection.putheader(name, value)
        connection.endheaders()
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def records(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


GOOD = (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "users"))


def test_a_request_with_both_headers_is_known(running: ServiceServer) -> None:
    # No endpoint yet: a known user reaches the 404 of an empty service.
    assert get(running, "/api/layout", GOOD) == 404


def test_forged_header_from_a_non_loopback_peer(
    running: ServiceServer,
    audit_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "peer_is_loopback", lambda address: False)
    assert get(running, "/api/layout", GOOD) == 401
    (record,) = records(audit_path)
    assert record["result"] == "refused"
    assert record["reason"] == "peer-not-loopback"


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("192.0.2.10", False),
        ("::ffff:192.0.2.10", False),
        ("2001:db8::1", False),
        ("not an address", False),
        ("", False),
    ],
)
def test_the_peer_must_be_loopback(address: str, expected: bool) -> None:
    assert peer_is_loopback(address) is expected


@pytest.mark.parametrize(
    ("sent", "reason"),
    [
        ((("X-CSARC-Role", "users"),), "email-missing"),
        ((("X-CSARC-Email", EMAIL),), "role-missing"),
        ((), "email-missing"),
        (
            (
                ("X-CSARC-Email", EMAIL),
                ("X-CSARC-Email", "other@example.test"),
                ("X-CSARC-Role", "users"),
            ),
            "email-duplicate",
        ),
        (
            (
                ("X-CSARC-Email", EMAIL),
                ("X-CSARC-Role", "users"),
                ("X-CSARC-Role", "admins"),
            ),
            "role-duplicate",
        ),
        (
            (("X-CSARC-Email", ""), ("X-CSARC-Role", "users")),
            "email-empty",
        ),
        (
            (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "")),
            "role-empty",
        ),
        (
            (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "  ")),
            "role-empty",
        ),
        (
            (("X-CSARC-Email", "not-an-email"), ("X-CSARC-Role", "users")),
            "email-invalid",
        ),
        (
            (("X-CSARC-Email", "a@b@example.test"), ("X-CSARC-Role", "users")),
            "email-invalid",
        ),
        (
            (
                ("X-CSARC-Email", f"{EMAIL}, other@example.test"),
                ("X-CSARC-Role", "users"),
            ),
            "email-invalid",
        ),
        (
            (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "root")),
            "role-unknown",
        ),
        (
            (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "Admins")),
            "role-unknown",
        ),
        (
            (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "users, admins")),
            "role-unknown",
        ),
    ],
)
def test_a_bad_identity_header_is_refused_and_recorded(
    running: ServiceServer,
    audit_path: Path,
    sent: tuple[tuple[str, str], ...],
    reason: str,
) -> None:
    assert get(running, "/api/layout", sent) == 401
    (record,) = records(audit_path)
    assert record["result"] == "refused"
    assert record["reason"] == reason
    assert verify(audit_path).records == 1


def test_the_audit_record_names_the_email_as_asserted(
    running: ServiceServer, audit_path: Path
) -> None:
    sent = (("X-CSARC-Email", EMAIL), ("X-CSARC-Role", "root"))
    assert get(running, "/api/layout", sent) == 401
    assert records(audit_path)[0]["who"] == f"asserted:{EMAIL}"
    assert get(running, "/api/layout") == 401
    assert records(audit_path)[1]["who"] == "unknown"


def test_the_groups_header_is_ignored(running: ServiceServer) -> None:
    only_groups = (("X-CSARC-Email", EMAIL), ("X-CSARC-Groups", "admins"))
    assert get(running, "/api/layout", only_groups) == 401
    found = identify(
        "127.0.0.1",
        headers(
            ("X-CSARC-Email", EMAIL),
            ("X-CSARC-Role", "users"),
            ("X-CSARC-Groups", "admins"),
        ),
    )
    assert found == (EMAIL, "users")


def test_the_app_role_header_is_ignored(running: ServiceServer) -> None:
    only_app_role = (("X-CSARC-Email", EMAIL), ("X-CSARC-App-Role", "admins"))
    assert get(running, "/api/layout", only_app_role) == 401
    found = identify(
        "127.0.0.1",
        headers(
            ("X-CSARC-Email", EMAIL),
            ("X-CSARC-Role", "testers"),
            ("X-CSARC-App-Role", "admins"),
            ("X-Forwarded-User", "root@example.test"),
            ("Authorization", "Bearer admins"),
        ),
    )
    assert found == (EMAIL, "testers")


def test_a_duplicate_is_found_whatever_the_case_of_the_name(
    running: ServiceServer, audit_path: Path
) -> None:
    sent = (
        ("X-CSARC-Email", EMAIL),
        ("x-csarc-email", EMAIL),
        ("X-CSARC-Role", "users"),
    )
    assert get(running, "/api/layout", sent) == 401
    assert records(audit_path)[0]["reason"] == "email-duplicate"


def test_health_is_open_without_headers_and_leaves_no_record(
    running: ServiceServer,
    audit_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert get(running, "/health") == 200
    monkeypatch.setattr(service, "peer_is_loopback", lambda address: False)
    assert get(running, "/health") == 200
    assert records(audit_path) == []


def test_every_role_is_known() -> None:
    assert ROLES == ("admins", "developers", "testers", "users")
    for role in ROLES:
        assert identify("127.0.0.1", headers(*GOOD[:1], ("X-CSARC-Role", role)))


def test_identify_names_the_reason() -> None:
    assert identify("192.0.2.10", headers(*GOOD)) == Refusal(
        "peer-not-loopback"
    )


@pytest.mark.parametrize(
    ("role", "ceiling"),
    [
        ("admins", "private"),
        ("developers", "private"),
        ("testers", "public"),
        ("users", "public"),
    ],
)
def test_the_role_gives_the_ceiling_to_the_visibility_function(
    roster_file: Path, role: str, ceiling: str
) -> None:
    roster = Roster(FileRoster(roster_file), {"team": LEVELS})
    user = roster.asserted(EMAIL, role)
    assert user.name == EMAIL
    for level in LEVELS:
        allowed = LEVELS.index(level) <= LEVELS.index(ceiling)
        allowed = allowed and level != "personal"
        assert visible(user, Item("card", "w1", "team", level)) is allowed


def test_a_role_without_a_grant_sees_nothing(roster_file: Path) -> None:
    roster = Roster(FileRoster(roster_file), {"team": ("public",)})
    user = roster.asserted(EMAIL, "root")
    assert not visible(user, Item("card", "w1", "team", "public"))


def test_no_person_is_needed_in_the_roster(roster_file: Path) -> None:
    # The file lists roles only; the asserted email needs no entry.
    roster = Roster(FileRoster(roster_file), {"team": LEVELS})
    assert roster.user(EMAIL) is None
    assert visible(
        roster.asserted(EMAIL, "users"), Item("card", "w1", "team", "public")
    )


def test_an_unreadable_roster_denies_and_is_recorded(
    running: ServiceServer, roster_file: Path, audit_path: Path
) -> None:
    roster_file.unlink()
    assert get(running, "/api/layout", GOOD) == 503
    assert records(audit_path)[0]["reason"] == "roster-unreadable"
    with pytest.raises(RosterError):
        Roster(FileRoster(roster_file), {"team": LEVELS}).asserted(
            EMAIL, "users"
        )


def test_a_refusal_is_still_a_401_when_the_audit_cannot_be_written(
    roster_file: Path, tmp_path: Path
) -> None:
    (tmp_path / "audit-dir").mkdir()
    server = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "trusted-headers"),
        AuditLog(tmp_path / "audit-dir"),
        None,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert get(server, "/api/layout") == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_headers_are_read_as_a_mapping_of_one_each() -> None:
    sent: Mapping[str, str] = {"X-CSARC-Email": EMAIL, "X-CSARC-Role": "users"}
    assert identify("127.0.0.1", headers(*sent.items())) == (EMAIL, "users")


def test_limits_key_on_the_identified_user(tmp_path: Path) -> None:
    limiter = Limiter(Limits(user_per_minute=1), log=AuditLog(tmp_path / "a"))
    found = identify("127.0.0.1", headers(*GOOD))
    assert not isinstance(found, Refusal)
    who = found[0]
    with limiter.admit(who):
        pass
    with pytest.raises(LimitError):
        limiter.admit(who)
    with limiter.admit("other@example.test"):
        pass
