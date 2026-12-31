"""What the login service writes to its log and sends back (Issue #241).

Threat T9 (a key leaks through a log line or an answer) and T15 (a cookie
pollutes another site) of ``docs/threat-models/hosted-service.md``. The
values below are obvious fakes. These tests cover what the service can
answer today; the answers that carry originals and short links come with
S7 and get their own checks there.
"""

import http.client
import re
import socket

import pytest
from test_gui import loopback_only
from test_service import ServiceServer, key, running

# The service fixtures come from test_service so that one place changes
# when the way a test service is started changes.
_ = (key, loopback_only, running)

FAKE_TOKEN = "tok-9f3a1c77d0b24e5aa1"  # noqa: S105
FAKE_SIGNATURE = "sig-4b8e0d62c91f7a30"
FAKE_KEY = "AKIAFAKEFAKEFAKE0000"

# The only two shapes a log line may have: "<method> <path> <status>" and
# "refused <status>" for a request that did not parse.
LOG_LINE = re.compile(r"^(?:[A-Z]+|-) /?\S* \d{3}$|^refused (?:\d{3}|-)$")


def send(
    server: ServiceServer,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes | None = None,
) -> tuple[http.client.HTTPResponse, bytes]:
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(str(host), port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response, response.read()
    finally:
        connection.close()


REQUESTS = [
    ("GET", f"/health?token={FAKE_TOKEN}", {}),
    ("GET", f"/api/layout?X-Amz-Signature={FAKE_SIGNATURE}&k={FAKE_KEY}", {}),
    (
        "HEAD",
        f"/api/file/ab?link=https://store.invalid/o?sig={FAKE_SIGNATURE}",
        {},
    ),
    ("GET", "/api/layout", {"Authorization": f"Bearer {FAKE_TOKEN}"}),
    ("GET", "/api/layout", {"Cookie": f"session={FAKE_TOKEN}"}),
    ("GET", "/health", {"X-Api-Key": FAKE_KEY}),
    ("GET", "/api/layout", {"Referer": f"https://x.invalid/?t={FAKE_TOKEN}"}),
    ("POST", f"/api/file?token={FAKE_TOKEN}", {"X-Api-Key": FAKE_KEY}),
    ("DELETE", f"/api/file?sig={FAKE_SIGNATURE}", {}),
]
SECRETS = (FAKE_TOKEN, FAKE_SIGNATURE, FAKE_KEY)


@pytest.fixture
def exchanges(
    running: ServiceServer,
    capsys: pytest.CaptureFixture[str],
) -> list[tuple[str, str, str]]:
    """Send every request; return (log, answer headers, answer body) of each."""
    seen: list[tuple[str, str, str]] = []
    for method, path, headers in REQUESTS:
        capsys.readouterr()
        body = b"x=1" if method == "POST" else None
        response, content = send(running, method, path, headers, body)
        shown = "".join(f"{k}: {v}\n" for k, v in response.getheaders())
        seen.append((capsys.readouterr().err, shown, content.decode()))
    return seen


def test_no_secret_reaches_the_log(
    exchanges: list[tuple[str, str, str]],
) -> None:
    for logged, _, _ in exchanges:
        for secret in SECRETS:
            assert secret not in logged


def test_no_secret_comes_back_in_an_answer(
    exchanges: list[tuple[str, str, str]],
) -> None:
    for _, headers, body in exchanges:
        for secret in SECRETS:
            assert secret not in headers
            assert secret not in body


def test_every_log_line_is_a_method_a_path_and_a_status(
    exchanges: list[tuple[str, str, str]],
) -> None:
    lines = [line for logged, _, _ in exchanges for line in logged.splitlines()]
    assert len(lines) == len(REQUESTS)
    for line in lines:
        assert LOG_LINE.match(line), line
        # A query string has a question mark; none may be logged.
        assert "?" not in line


def test_a_malformed_request_adds_only_a_status_to_the_log(
    running: ServiceServer, capsys: pytest.CaptureFixture[str]
) -> None:
    host, port = running.server_address[:2]
    for raw in (
        f"GET /x?t={FAKE_TOKEN} HTTP/9.9\r\n\r\n".encode(),
        f"{FAKE_TOKEN}\r\n\r\n".encode(),
        f"GET /x HTTP/1.1\r\nAuthorization: Bearer {FAKE_TOKEN}\r\n".encode()
        + b"X" * 70000
        + b"\r\n\r\n",
    ):
        with socket.create_connection((str(host), port), timeout=5) as sock:
            sock.sendall(raw)
            sock.recv(4096)
    logged = capsys.readouterr().err
    assert FAKE_TOKEN not in logged
    for line in logged.splitlines():
        assert LOG_LINE.match(line), line


def test_the_service_sets_no_cookie(
    running: ServiceServer,
) -> None:
    # A cookie would need its own attributes and its own threat entry
    # (T15): Secure, HttpOnly, SameSite=Strict and no Domain. Until one is
    # added on purpose, nothing sets one.
    for method, path, headers in REQUESTS:
        response, _ = send(running, method, path, headers)
        assert response.getheader("Set-Cookie") is None, (method, path)
