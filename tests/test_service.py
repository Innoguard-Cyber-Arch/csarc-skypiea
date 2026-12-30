"""Tests for the skeleton of the read-only login service (Issue #224).

The service answers only ``GET`` and ``HEAD``, does not start without the
gateway key, listens on loopback unless asked, and gives a credential-less
request nothing but ``/health``. Threats T1 and T13 of
``docs/threat-models/hosted-service.md``. Every test uses temporary folders.
"""

import http.client
import io
import json
import socket
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_gui import loopback_only

from csarc_skypiea.cli import main
from csarc_skypiea.commands.base import Context
from csarc_skypiea.config import (
    ConfigError,
    ServiceConfig,
    load_config,
    parse_config,
)
from csarc_skypiea.service import (
    ServiceError,
    ServiceServer,
    ServiceSettings,
    is_loopback,
    is_wildcard,
    settings,
)

# Connections to 127.0.0.1 are allowed; any other host still fails.
_ = loopback_only


@pytest.fixture
def key(tmp_path: Path) -> Path:
    path = tmp_path / "gateway.pub"
    path.write_text("not a real key, only a file that is not empty\n")
    return path


@pytest.fixture
def running(key: Path) -> Iterator[ServiceServer]:
    server = ServiceServer(ServiceSettings("127.0.0.1", 0, key))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def call(
    server: ServiceServer,
    method: str,
    path: str,
    body: bytes | None = None,
) -> tuple[http.client.HTTPResponse, bytes]:
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(str(host), port, timeout=5)
    try:
        connection.request(method, path, body=body)
        response = connection.getresponse()
        return response, response.read()
    finally:
        connection.close()


def config_with(tmp_path: Path, service: str) -> Path:
    """A valid configuration from ``init`` plus a ``[service]`` section."""
    path = tmp_path / "config" / "config.toml"
    status = main(
        [
            "--config",
            str(path),
            "init",
            "--notes",
            str(tmp_path / "notes"),
            "--sources",
            str(tmp_path / "files"),
        ],
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )
    assert status == 0
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n" + service)
    return path


def serve(config: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--config", str(config), "serve", *args],
        stdout=out,
        stderr=err,
        stdin=io.StringIO(),
    )
    return status, out.getvalue(), err.getvalue()


# The configuration.


def test_service_defaults_when_the_section_is_absent(tmp_path: Path) -> None:
    config = load_config(config_with(tmp_path, ""))
    assert config.service == ServiceConfig("127.0.0.1", 8080, None)


def test_service_section_is_read(tmp_path: Path) -> None:
    key = tmp_path / "gateway.pub"
    text = (
        '[service]\nlisten = "192.0.2.10"\nport = 9000\n'
        f'gateway_key = "{key}"\n'
    )
    config = load_config(config_with(tmp_path, text))
    assert config.service == ServiceConfig("192.0.2.10", 9000, key)


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("[service]\nport = 0\n", "service.port"),
        ("[service]\nport = 70000\n", "service.port"),
        ('[service]\nport = "80"\n', "service.port"),
        ('[service]\nlisten = ""\n', "service.listen"),
        ('[service]\ngateway_key = "relative.pub"\n', "service.gateway_key"),
        ('[service]\nsecret = "x"\n', "service"),
    ],
)
def test_service_section_rejects_a_bad_value(
    tmp_path: Path, text: str, where: str
) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(config_with(tmp_path, text))
    assert any(
        issue.location.startswith(where) for issue in caught.value.issues
    )


def test_service_section_must_be_a_table(tmp_path: Path) -> None:
    data = {"workspaces": {}, "service": "x"}
    with pytest.raises(ConfigError):
        parse_config(data, tmp_path / "config.toml")


# The checks before it starts.


def test_refuses_to_start_without_a_gateway_key(tmp_path: Path) -> None:
    config = config_with(tmp_path, "")
    status, out, err = serve(config, "--port", "0")
    assert status == 1
    assert "No gateway key is set" in err
    assert "gateway_key" in err
    assert "answers at" not in out


@pytest.mark.parametrize("kind", ["missing", "folder", "empty"])
def test_refuses_to_start_with_a_key_that_cannot_be_used(
    tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "gateway.pub"
    if kind == "folder":
        path.mkdir()
    elif kind == "empty":
        path.write_text("")
    config = config_with(tmp_path, f'[service]\ngateway_key = "{path}"\n')
    status, _, err = serve(config, "--port", "0")
    assert status == 1
    assert str(path) in err
    assert "does not start" in err


@pytest.mark.parametrize("host", ["0.0.0.0", "::", ""])  # noqa: S104
def test_never_listens_on_every_address(key: Path, host: str) -> None:
    for allow in (False, True):
        with pytest.raises(ServiceError, match="never listens on every"):
            settings(
                ServiceConfig(gateway_key=key),
                listen=host,
                allow_non_loopback=allow,
            )


def test_another_address_needs_the_explicit_flag(key: Path) -> None:
    config = ServiceConfig(listen="192.0.2.10", gateway_key=key)
    with pytest.raises(ServiceError, match="allow-non-loopback"):
        settings(config)
    checked = settings(config, allow_non_loopback=True)
    assert checked.host == "192.0.2.10"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.9.9.9", "::1", "localhost"])
def test_loopback_needs_no_flag(key: Path, host: str) -> None:
    assert is_loopback(host)
    assert settings(ServiceConfig(gateway_key=key), listen=host).host == host


@pytest.mark.parametrize("host", ["192.0.2.10", "198.51.100.5", "example.test"])
def test_a_name_is_not_resolved_into_loopback(host: str) -> None:
    assert not is_loopback(host)
    assert not is_wildcard(host)


def test_the_address_defaults_to_loopback(key: Path) -> None:
    assert settings(ServiceConfig(gateway_key=key)).host == "127.0.0.1"


def test_a_port_out_of_range_is_refused(key: Path) -> None:
    with pytest.raises(ServiceError, match="port"):
        settings(ServiceConfig(gateway_key=key), port=70000)


def test_a_busy_port_is_an_error_not_a_crash(
    tmp_path: Path, key: Path, running: ServiceServer
) -> None:
    busy = running.server_address[1]
    config = config_with(tmp_path, f'[service]\ngateway_key = "{key}"\n')
    status, _, err = serve(config, "--port", str(busy))
    assert status == 1
    assert "Cannot listen on" in err


def test_the_command_starts_and_stops(
    tmp_path: Path,
    key: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def stop(self: ServiceServer, *args: object, **kwargs: object) -> None:
        seen.append(self.url)
        raise KeyboardInterrupt

    monkeypatch.setattr(ServiceServer, "serve_forever", stop)
    config = config_with(tmp_path, f'[service]\ngateway_key = "{key}"\n')
    status, out, _ = serve(config, "--port", "0")
    assert status == 0
    assert seen[0].startswith("http://127.0.0.1:")
    assert out.startswith("workspace: ")
    assert "Only '/health' answers" in out
    assert "OK: Stopped the service." in out


# What it answers.


def test_health_answers_without_a_credential(running: ServiceServer) -> None:
    response, body = call(running, "GET", "/health")
    assert response.status == 200
    assert json.loads(body) == {"status": "ok"}
    assert response.getheader("Cache-Control") == "no-store"
    assert response.getheader("X-Content-Type-Options") == "nosniff"


def test_head_has_the_headers_and_no_body(running: ServiceServer) -> None:
    response, body = call(running, "HEAD", "/health")
    assert response.status == 200
    assert body == b""
    assert int(response.getheader("Content-Length") or 0) > 0


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/api/layout",
        "/api/documents",
        "/api/file/abc",
        "/health/",
        "/healthz",
        "/static/app.js",
        "/../../etc/passwd",
    ],
)
def test_every_other_path_asks_for_a_credential(
    running: ServiceServer, path: str
) -> None:
    for method in ("GET", "HEAD"):
        response, _ = call(running, method, path)
        assert response.status == 401
        assert response.getheader("WWW-Authenticate") == "Bearer"


def test_a_credential_like_header_is_not_enough(running: ServiceServer) -> None:
    host, port = running.server_address[:2]
    connection = http.client.HTTPConnection(str(host), port, timeout=5)
    try:
        connection.request(
            "GET",
            "/api/layout",
            headers={
                "Authorization": "Bearer anything",
                "X-Forwarded-User": "someone",
                "X-Remote-User": "someone",
            },
        )
        assert connection.getresponse().status == 401
    finally:
        connection.close()


def test_only_get_and_head_are_accepted(running: ServiceServer) -> None:
    for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "FOO"):
        response, body = call(running, method, "/health", b"{}")
        assert response.status == 405, method
        assert response.getheader("Allow") == "GET, HEAD"
        assert "reads" in json.loads(body)["error"]


def test_a_write_to_a_path_is_still_refused(running: ServiceServer) -> None:
    response, _ = call(running, "POST", "/api/write/topics", b"{}")
    assert response.status == 405


def test_the_server_names_no_python_version(running: ServiceServer) -> None:
    response, _ = call(running, "GET", "/health")
    assert response.getheader("Server") == "csarc-skypiea"


# Nothing in a request makes the service connect anywhere (T13).


def test_an_address_in_the_request_is_ignored(
    running: ServiceServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = running.server_address[:2]
    real = socket.create_connection

    def only_the_client(
        address: tuple[str, int], *args: object, **kwargs: object
    ) -> socket.socket:
        if tuple(address) != tuple(served):
            pytest.fail(f"the service opened a connection to {address}")
        return real(address, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(socket, "create_connection", only_the_client)
    for path in (
        "/health?url=http://127.0.0.1:9/&target=http://203.0.113.1/",
        "/?next=http://127.0.0.1:9/",
        "http://127.0.0.1:9/health",
        "//127.0.0.1:9/health",
    ):
        response, body = call(running, "GET", path)
        assert response.status in (200, 401)
        if response.status == 200:
            assert json.loads(body) == {"status": "ok"}


def test_the_log_has_the_path_but_not_the_query(
    running: ServiceServer, capsys: pytest.CaptureFixture[str]
) -> None:
    call(running, "GET", "/health?secret=abcdef")
    call(running, "GET", "/api/x?link=https://store.invalid/obj?sig=zzz")
    logged = capsys.readouterr().err
    assert "GET /health 200" in logged
    assert "GET /api/x 401" in logged
    assert "abcdef" not in logged
    assert "sig=zzz" not in logged


def test_a_request_that_does_not_parse_logs_no_query(
    running: ServiceServer, capsys: pytest.CaptureFixture[str]
) -> None:
    host, port = running.server_address[:2]
    for line in (
        b"GARBAGE?secret=abcdef\r\n\r\n",
        b"GET /x?secret=abcdef HTTP/9.9\r\n\r\n",
    ):
        with socket.create_connection((str(host), port), timeout=5) as sock:
            sock.sendall(line)
            reply = sock.recv(4096)
        assert reply.startswith(b"HTTP/1.")
    logged = capsys.readouterr().err
    assert "abcdef" not in logged
    assert "refused 400" in logged
    assert "refused 505" in logged
    assert "GARBAGE" not in logged


def test_no_store_or_workspace_is_read(
    tmp_path: Path, key: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Starting the service asks for no store and no workspace content."""

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("the service skeleton must not read a store")

    monkeypatch.setattr(Context, "stores", forbidden)
    monkeypatch.setattr(Context, "router", forbidden)
    monkeypatch.setattr(
        ServiceServer,
        "serve_forever",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt),
    )
    config = config_with(tmp_path, f'[service]\ngateway_key = "{key}"\n')
    status, _, _ = serve(config, "--port", "0")
    assert status == 0
