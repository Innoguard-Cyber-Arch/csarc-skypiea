"""Content that cannot be read fully is hidden; Host values are checked.

Threats T5 and T6 of ``docs/threat-models/hosted-service.md``. Every test
uses temporary folders, invented names and the loopback address.
"""

import http.client
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_gui import loopback_only

from csarc_skypiea.config import (
    ConfigError,
    Workspace,
    load_config,
)
from csarc_skypiea.content_read import MAX_CONTENT_BYTES
from csarc_skypiea.service import ServiceServer, ServiceSettings
from csarc_skypiea.service_audit import AuditLog
from csarc_skypiea.service_policy import KIND_NOTE, PERSONAL
from csarc_skypiea.service_view import Catalog, Loaded, load

_ = loopback_only

WORKSPACE = Workspace("team", ("public", "private", "secret"))
PUBLIC = '---\nclassification: "public"\n---\n'
DEEP = "a: " + "[" * 20000 + "]" * 20000 + "\n"


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def level(loaded: Loaded, path: str) -> str:
    (found,) = [
        item.level
        for item in loaded.items
        if item.kind == KIND_NOTE and item.id == path
    ]
    return found


@pytest.mark.parametrize(
    "text",
    [
        PUBLIC + "See [@w:absent, page 3].\n",
        PUBLIC + "As @w:absent says.\n",
        PUBLIC + "See [@v:absent@published\n, p. 2].\n",
        PUBLIC + "See [@w:absent, p.1] and @v:other@published.\n",
        "---\nclassification: [public\n---\nText.\n",
        '---\nclassification: "public"\nText.\n',
        '\ufeff---\nclassification: "secret"\n---\nText.\n',
        "---\n" + DEEP + "---\nText.\n",
        PUBLIC + "x" * MAX_CONTENT_BYTES,
    ],
)
def test_a_note_that_was_not_fully_read_is_hidden(
    tmp_path: Path, text: str
) -> None:
    write(tmp_path, "notes/a.md", text)
    assert level(load(WORKSPACE, tmp_path), "notes/a.md") == PERSONAL


def test_a_note_that_is_read_keeps_its_level(tmp_path: Path) -> None:
    write(tmp_path, "notes/a.md", PUBLIC + "Text with a@b.example.\n")
    write(tmp_path, "notes/b.md", "---\n\nA rule first.\n")
    loaded = load(WORKSPACE, tmp_path)
    assert level(loaded, "notes/a.md") == "public"
    assert level(loaded, "notes/b.md") == "secret"


def test_a_note_that_is_not_text_or_not_a_file_is_hidden(
    tmp_path: Path,
) -> None:
    write(tmp_path, "notes/good.md", PUBLIC)
    (tmp_path / "notes/bytes.md").write_bytes(b"\xff\xfe\x00")
    (tmp_path / "notes/folder.md").mkdir()
    (tmp_path / "notes/gone.md").symlink_to(tmp_path / "nowhere")
    loaded = load(WORKSPACE, tmp_path)
    assert level(loaded, "notes/good.md") == "public"
    for name in ("bytes", "folder", "gone"):
        assert level(loaded, f"notes/{name}.md") == PERSONAL


@pytest.mark.parametrize(
    "relative", ["sources/bad.yaml", "islands/bad/island.yaml"]
)
@pytest.mark.parametrize(
    "text",
    [DEEP, "a: 2026-13-45\n", "x" * (MAX_CONTENT_BYTES + 1)],
    ids=["deep", "bad-date", "too-large"],
)
def test_one_bad_file_does_not_stop_the_catalog(
    tmp_path: Path, relative: str, text: str
) -> None:
    write(tmp_path, "notes/a.md", PUBLIC)
    write(tmp_path, relative, text)
    loaded = Catalog([(WORKSPACE, tmp_path)]).snapshot()["team"]
    assert level(loaded, "notes/a.md") == "public"


def test_a_deep_failure_keeps_the_last_good_read(tmp_path: Path) -> None:
    calls = []

    def loader(workspace: Workspace, root: Path) -> Loaded:
        calls.append(None)
        if len(calls) > 1:
            raise RecursionError
        return load(workspace, root)

    catalog = Catalog([(WORKSPACE, tmp_path)], loader=loader, cache_seconds=0)
    first = catalog.snapshot()
    assert catalog.snapshot() == first


@pytest.fixture
def audit_path(tmp_path: Path) -> Path:
    return tmp_path / "audit.jsonl"


def serve(audit: Path, hosts: tuple[str, ...]) -> Iterator[ServiceServer]:
    server = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "trusted-headers", hosts),
        AuditLog(audit),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def status(
    server: ServiceServer, hosts: list[str], path: str = "/health"
) -> int:
    address, port = server.server_address[:2]
    connection = http.client.HTTPConnection(str(address), port, timeout=5)
    try:
        connection.putrequest("GET", path, skip_host=True)
        for host in hosts:
            connection.putheader("Host", host)
        connection.putheader("X-CSARC-Email", "a@example.com")
        connection.putheader("X-CSARC-Role", "users")
        connection.endheaders()
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def test_without_hosts_only_loopback_names_are_answered(
    audit_path: Path,
) -> None:
    for server in serve(audit_path, ()):
        port = server.server_address[1]
        for host in (f"127.0.0.1:{port}", f"LocalHost:{port}"):
            assert status(server, [host]) == 200
        for hosts in (
            [f"rebound.example:{port}"],
            ["127.0.0.1"],
            [],
            [f"127.0.0.1:{port}", "rebound.example"],
        ):
            for path in ("/health", "/api/me"):
                assert status(server, hosts, path) == 421
    assert "host-not-allowed" in audit_path.read_text()


def test_configured_hosts_replace_the_defaults(audit_path: Path) -> None:
    for server in serve(audit_path, ("notes.example",)):
        port = server.server_address[1]
        assert status(server, ["notes.example"]) == 200
        assert status(server, [f"127.0.0.1:{port}"]) == 421


@pytest.mark.parametrize(
    "value", ['"notes.example"', "[]", '["a b"]', '["http://a.example"]', "[1]"]
)
def test_bad_hosts_are_a_configuration_problem(
    tmp_path: Path, value: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f"[service]\nhosts = {value}\n")
    with pytest.raises(ConfigError) as error:
        load_config(path)
    assert any(
        i.location.startswith("service.hosts") for i in error.value.issues
    )
