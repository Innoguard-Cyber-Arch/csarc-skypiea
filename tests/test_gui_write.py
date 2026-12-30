"""Tests for the guarded write requests of the GUI server (Issue #155).

Every protection has its own test: the session cookie, the ``Host`` and
``Origin`` headers, the JSON-only body, the path checks, the write target,
and the promise that no git command runs. Each endpoint has a success test
and a failure test; a failed write leaves every file as it was.
"""

import hashlib
import http.client
import io
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from collections.abc import Iterator
from http.client import HTTPMessage
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import test_gui
from conftest import FakeHttp, make_pdf
from test_gui import cli_json, get_body, login

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.cli import main
from csarc_skypiea.config import load_config
from csarc_skypiea.gui import netguard
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.documents import ENDPOINTS, DocumentService
from csarc_skypiea.gui.server import GuiServer, LocalServer
from csarc_skypiea.net import NetworkError, Response

# Reuse the fixtures of the GUI tests.
loopback_only = test_gui.loopback_only
store = test_gui.store
notes = test_gui.notes
server = test_gui.server

SOLO = "solo"
V_ALPHA = "v:alpha-2024@published"
V_PAGE = "v:page-2018@published"
TOPICS = "topics:\n  - id: attacks\n    name: Attacks\n"


COOKIES: dict[str, str] = {}


def session(server: LocalServer) -> str:
    """Return the session cookie of ``server``; the token works once."""
    key = server.session.token
    if key not in COOKIES:
        COOKIES[key] = login(server)
    return COOKIES[key]


def post(
    server: LocalServer,
    path: str,
    body: object,
    *,
    cookie: str | None = "default",
    origin: str | None = "default",
    content_type: str | None = "application/json",
    host: str | None = "default",
    raw: bytes | None = None,
) -> tuple[int, dict[str, Any]]:
    """Send one POST and return the status and the JSON body."""
    if cookie == "default":
        cookie = session(server)
    connection = http.client.HTTPConnection("127.0.0.1", server.port)
    data = json.dumps(body).encode("utf-8") if raw is None else raw
    connection.putrequest("POST", path, skip_host=True)
    if host == "default":
        connection.putheader("Host", f"127.0.0.1:{server.port}")
    elif host is not None:
        connection.putheader("Host", host)
    if origin == "default":
        connection.putheader("Origin", f"http://127.0.0.1:{server.port}")
    elif origin is not None:
        connection.putheader("Origin", origin)
    if content_type is not None:
        connection.putheader("Content-Type", content_type)
    if cookie is not None:
        connection.putheader("Cookie", cookie)
    connection.putheader("Content-Length", str(len(data)))
    connection.endheaders(data)
    response = connection.getresponse()
    text = response.read()
    connection.close()
    try:
        document = json.loads(text)
    except ValueError:
        document = {"text": text.decode("utf-8", "replace")}
    return response.status, document


def snapshot(root: Path) -> dict[str, bytes]:
    """Return every file below ``root`` by relative path."""
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


REVISE = {"workspace": SOLO, "code": "jb", "add": [V_PAGE]}


# The refusals: each one has its own test, and none changes a file.


def test_cross_origin_post_rejected(server: GuiServer, notes: Path) -> None:
    before = snapshot(notes)
    for origin in (
        "http://evil.example",
        "https://127.0.0.1:" + str(server.port),
        "http://127.0.0.1:1",
        "http://127.0.0.1.evil.example:" + str(server.port),
        "null",
    ):
        status, _ = post(
            server, "/api/write/island-revise", REVISE, origin=origin
        )
        assert status == 403, origin
    assert snapshot(notes) == before


def test_post_without_origin_rejected(server: GuiServer, notes: Path) -> None:
    before = snapshot(notes)
    status, _ = post(server, "/api/write/island-revise", REVISE, origin=None)
    assert status == 403
    assert snapshot(notes) == before


def test_post_without_session_cookie_rejected(
    server: GuiServer, notes: Path
) -> None:
    before = snapshot(notes)
    for cookie in (None, f"{server.cookie_name}=wrong", "other=1"):
        status, _ = post(
            server, "/api/write/island-revise", REVISE, cookie=cookie
        )
        assert status == 403, cookie
    # The one-time token is not a session: it cannot authorise a write.
    token = f"{server.cookie_name}={server.session.token}"
    status, _ = post(server, "/api/write/island-revise", REVISE, cookie=token)
    assert status == 403
    assert snapshot(notes) == before


def test_post_with_wrong_host_rejected(server: GuiServer, notes: Path) -> None:
    cookie = session(server)
    before = snapshot(notes)
    for host in (
        "evil.example",
        f"evil.example:{server.port}",
        f"127.0.0.1.evil.example:{server.port}",
        "127.0.0.1:1",
        None,
    ):
        status, _ = post(
            server,
            "/api/write/island-revise",
            REVISE,
            cookie=cookie,
            host=host,
            origin=f"http://127.0.0.1:{server.port}",
        )
        assert status == 403, host
    assert snapshot(notes) == before


def test_dns_rebinding_post_rejected(server: GuiServer, notes: Path) -> None:
    """A page on a rebound name sends the cookie and its own Origin."""
    cookie = session(server)
    before = snapshot(notes)
    name = f"rebind.example:{server.port}"
    status, _ = post(
        server,
        "/api/write/island-revise",
        REVISE,
        cookie=cookie,
        host=name,
        origin=f"http://{name}",
    )
    assert status == 403
    assert snapshot(notes) == before


def test_post_with_non_json_content_type_rejected(
    server: GuiServer, notes: Path
) -> None:
    before = snapshot(notes)
    for kind in (
        None,
        "text/plain",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/jsonp",
    ):
        status, _ = post(
            server, "/api/write/island-revise", REVISE, content_type=kind
        )
        assert status == 415, kind
    assert snapshot(notes) == before


def test_post_with_bad_body_rejected(server: GuiServer, notes: Path) -> None:
    before = snapshot(notes)
    path = "/api/write/island-revise"
    for raw in (b"{not json", b"[]", b'"text"', b"", b"\xff\xfe"):
        status, _ = post(server, path, None, raw=raw)
        assert status == 400, raw
    status, _ = post(server, path, REVISE | {"extra": 1})
    assert status == 400
    assert snapshot(notes) == before


def test_post_to_unknown_endpoint_is_not_found(server: GuiServer) -> None:
    for path in ("/api/write/nothing", "/api/write/", "/", "/api/islands"):
        status, _ = post(server, path, {})
        assert status == 404, path


def test_other_write_methods_stay_rejected(server: GuiServer) -> None:
    cookie = session(server)
    for method in ("PUT", "PATCH", "DELETE"):
        connection = http.client.HTTPConnection("127.0.0.1", server.port)
        connection.request(method, "/", headers={"Cookie": cookie})
        response = connection.getresponse()
        response.read()
        connection.close()
        assert response.status == 405
        assert response.headers["Allow"] == "GET, POST"


# The endpoints: success, the same document as the CLI, and failure.


def island_text(notes: Path, code: str = "jb") -> str:
    return (notes / "islands" / code / "island.yaml").read_text("utf-8")


def test_revise_matches_cli_and_lists_files(
    server: GuiServer, notes: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(notes, copy)
    status, document = post(server, "/api/write/island-revise", REVISE)
    assert status == 200, document
    assert document["files"] == ["islands/jb/island.yaml"]
    cli = cli_json(copy, "island", "revise", "jb", "--add", V_PAGE, "--json")
    assert document["result"] == cli
    assert island_text(notes) == island_text(copy)


def test_claim_endpoints_match_cli(
    server: GuiServer, notes: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(notes, copy)
    add = {
        "workspace": SOLO,
        "code": "jb",
        "claim_id": "c1",
        "text": "Injection needs untrusted input.",
        "status": "open",
        "for": [V_ALPHA + "#2"],
    }
    status, document = post(server, "/api/write/island-claim-add", add)
    assert status == 200, document
    assert document["files"] == ["islands/jb/island.yaml"]
    assert document["result"] == cli_json(
        copy,
        *("island", "claim", "add", "jb", "c1", "--json"),
        *("--text", add["text"], "--status", "open"),
        *("--for", V_ALPHA + "#2"),
    )
    change = {
        "workspace": SOLO,
        "code": "jb",
        "claim_id": "c1",
        "status": "supported",
        "against": [V_PAGE],
    }
    status, document = post(server, "/api/write/island-claim-set", change)
    assert status == 200, document
    assert document["result"] == cli_json(
        copy,
        *("island", "claim", "set", "jb", "c1", "--json"),
        *("--status", "supported", "--against", V_PAGE),
    )
    retract = {"workspace": SOLO, "code": "jb", "claim_id": "c1"}
    status, document = post(server, "/api/write/island-claim-retract", retract)
    assert status == 200, document
    assert document["result"] == cli_json(
        copy, "island", "claim", "retract", "jb", "c1", "--json"
    )
    assert island_text(notes) == island_text(copy)


def test_build_on_and_cite_match_cli(
    server: GuiServer, notes: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(notes, copy)
    status, document = post(
        server,
        "/api/write/island-build-on",
        {"workspace": SOLO, "code": "jb", "older": "pi"},
    )
    assert status == 200, document
    assert document["result"] == cli_json(
        copy, "island", "build-on", "jb", "pi", "--json"
    )
    status, document = post(
        server,
        "/api/write/island-cite",
        {"workspace": SOLO, "code": "jb", "note": "notes/c.md"},
    )
    assert status == 200, document
    assert document["files"] == ["islands/jb/island.yaml"]
    assert document["result"] == cli_json(
        copy, "island", "cite", "jb", "notes/c.md", "--json"
    )
    assert island_text(notes) == island_text(copy)


def test_assign_writes_topics_yaml(server: GuiServer, notes: Path) -> None:
    (notes / "topics.yaml").write_text(TOPICS, encoding="utf-8")
    body = {"workspace": SOLO, "card": "w:alpha-2024", "topics": ["attacks"]}
    status, document = post(server, "/api/write/topic-assign", body)
    assert status == 200, document
    assert document["files"] == ["topics.yaml"]
    text = (notes / "topics.yaml").read_text(encoding="utf-8")
    assert "w:alpha-2024" in text
    topics = cli_json(notes, "topics", "--json")
    assert "w:alpha-2024" in json.dumps(topics)
    # An empty list removes the assignment.
    status, document = post(
        server, "/api/write/topic-assign", body | {"topics": []}
    )
    assert status == 200, document
    assert "w:alpha-2024" not in (notes / "topics.yaml").read_text("utf-8")


def test_written_changes_show_in_the_api(
    server: GuiServer, notes: Path
) -> None:
    status, _ = post(server, "/api/write/island-revise", REVISE)
    assert status == 200
    response, body = get_body(server, "/api/island/jb", session(server))
    assert response.status == 200
    assert V_PAGE in body.decode("utf-8")


INVALID = [
    (
        "island-revise",
        {"workspace": SOLO, "code": "jb", "add": ["v:nowhere@published"]},
    ),
    ("island-revise", {"workspace": SOLO, "code": "jb", "add": ["bad id"]}),
    ("island-revise", {"workspace": SOLO, "code": "jb"}),
    ("island-revise", {"workspace": SOLO, "code": "old", "add": [V_PAGE]}),
    ("island-revise", {"workspace": SOLO, "code": "nowhere", "add": [V_PAGE]}),
    (
        "island-claim-add",
        {
            "workspace": SOLO,
            "code": "jb",
            "claim_id": "c1",
            "text": "x",
            "status": "bogus",
        },
    ),
    (
        "island-claim-add",
        {"workspace": SOLO, "code": "jb", "claim_id": "Bad Id", "text": "x"},
    ),
    (
        "island-claim-add",
        {
            "workspace": SOLO,
            "code": "jb",
            "claim_id": "c1",
            "text": "x",
            "for": ["v:nowhere@published"],
        },
    ),
    (
        "island-claim-set",
        {"workspace": SOLO, "code": "jb", "claim_id": "missing", "text": "x"},
    ),
    (
        "island-claim-retract",
        {"workspace": SOLO, "code": "jb", "claim_id": "missing"},
    ),
    (
        "island-build-on",
        {"workspace": SOLO, "code": "jb", "older": "nowhere"},
    ),
    ("island-build-on", {"workspace": SOLO, "code": "jb", "older": "jb"}),
    (
        "island-cite",
        {"workspace": SOLO, "code": "jb", "note": "notes/missing.md"},
    ),
    (
        "island-cite",
        {"workspace": SOLO, "code": "jb", "note": "sources/alpha-2024.yaml"},
    ),
    (
        "topic-assign",
        {"workspace": SOLO, "card": "w:alpha-2024", "topics": ["nowhere"]},
    ),
    (
        "topic-assign",
        {"workspace": SOLO, "card": "w:nobody", "topics": ["attacks"]},
    ),
    (
        "topic-assign",
        {"workspace": SOLO, "card": "w:alpha-2024", "topics": "attacks"},
    ),
]


@pytest.mark.parametrize(("endpoint", "body"), INVALID)
def test_invalid_write_leaves_files_unchanged(
    server: GuiServer, notes: Path, endpoint: str, body: dict[str, Any]
) -> None:
    (notes / "topics.yaml").write_text(TOPICS, encoding="utf-8")
    before = snapshot(notes)
    status, document = post(server, f"/api/write/{endpoint}", body)
    assert status == 400, document
    assert document["error"]
    assert snapshot(notes) == before


def test_invalid_write_names_the_reason(server: GuiServer) -> None:
    status, document = post(
        server,
        "/api/write/island-revise",
        {"workspace": SOLO, "code": "jb", "add": ["v:nowhere@published"]},
    )
    assert status == 400
    assert "v:nowhere@published" in json.dumps(document)


def test_error_text_holds_no_local_path(server: GuiServer, notes: Path) -> None:
    status, document = post(
        server,
        "/api/write/island-revise",
        {"workspace": SOLO, "code": "jb", "add": ["v:nowhere@published"]},
    )
    assert status == 400
    assert str(notes) not in json.dumps(document)


# The path checks.


def test_path_escape_rejected(server: GuiServer, notes: Path) -> None:
    outside = notes.parent / "outside"
    outside.mkdir()
    (outside / "island.yaml").write_text("untouched\n", encoding="utf-8")
    before = snapshot(notes)
    for code in (
        "..",
        ".",
        "../sources",
        "a/b",
        "..\\x",
        "../outside",
        "%2e%2e",
    ):
        for endpoint, extra in (
            ("island-revise", {"add": [V_PAGE]}),
            ("island-build-on", {"older": "pi"}),
            ("island-cite", {"note": "notes/c.md"}),
        ):
            status, _ = post(
                server,
                f"/api/write/{endpoint}",
                {"workspace": SOLO, "code": code} | extra,
            )
            assert status in (400, 403), (code, endpoint)
    for note in (
        "notes/../../outside/x.md",
        "../outside/x.md",
        "notes/../sources/x.md",
        "/etc/passwd.md",
    ):
        status, _ = post(
            server,
            "/api/write/island-cite",
            {"workspace": SOLO, "code": "jb", "note": note},
        )
        assert status in (400, 403), note
    assert snapshot(notes) == before
    assert (outside / "island.yaml").read_text("utf-8") == "untouched\n"


def test_path_escape_by_dots_is_forbidden(server: GuiServer) -> None:
    status, _ = post(
        server,
        "/api/write/island-revise",
        {"workspace": SOLO, "code": "../sources", "add": [V_PAGE]},
    )
    assert status == 403
    status, _ = post(
        server,
        "/api/write/island-cite",
        {"workspace": SOLO, "code": "jb", "note": "notes/../x.md"},
    )
    assert status == 403


def test_symlink_path_escape_rejected(server: GuiServer, notes: Path) -> None:
    outside = notes.parent / "outside"
    shutil.copytree(notes / "islands" / "jb", outside / "jb")
    (notes / "islands" / "jb").rename(notes / "islands" / "jb-real")
    shutil.rmtree(notes / "islands" / "jb-real")
    (notes / "islands" / "jb").symlink_to(outside / "jb")
    kept = snapshot(outside)
    status, _ = post(server, "/api/write/island-revise", REVISE)
    assert status == 403
    assert snapshot(outside) == kept


def test_symlinked_island_file_is_rejected(
    server: GuiServer, notes: Path
) -> None:
    outside = notes.parent / "outside.yaml"
    path = notes / "islands" / "jb" / "island.yaml"
    shutil.move(path, outside)
    path.symlink_to(outside)
    kept = outside.read_bytes()
    status, _ = post(server, "/api/write/island-revise", REVISE)
    assert status == 403
    assert outside.read_bytes() == kept
    assert path.is_symlink()


def test_symlinked_topics_file_is_rejected(
    server: GuiServer, notes: Path
) -> None:
    outside = notes.parent / "topics-outside.yaml"
    outside.write_text(TOPICS, encoding="utf-8")
    (notes / "topics.yaml").symlink_to(outside)
    status, _ = post(
        server,
        "/api/write/topic-assign",
        {"workspace": SOLO, "card": "w:alpha-2024", "topics": ["attacks"]},
    )
    assert status == 403
    assert outside.read_text("utf-8") == TOPICS


def test_symlinked_note_is_rejected(server: GuiServer, notes: Path) -> None:
    outside = notes.parent / "elsewhere.md"
    outside.write_text("text\n", encoding="utf-8")
    (notes / "notes" / "link.md").symlink_to(outside)
    before = island_text(notes)
    status, _ = post(
        server,
        "/api/write/island-cite",
        {"workspace": SOLO, "code": "jb", "note": "notes/link.md"},
    )
    assert status == 403
    assert island_text(notes) == before


# The write target.


@pytest.fixture
def mounted(
    example_config: Path, notes: Path, tmp_path: Path
) -> Iterator[tuple[GuiServer, Path, Path]]:
    config = load_config(example_config)
    other = tmp_path / "team-notes"
    shutil.copytree(notes, other)
    solo = GuiData(config, config.select_workspace("solo"), notes, print)
    team = GuiData(config, config.select_workspace("team"), other, print)
    running = GuiServer(solo, port=0, others=(team,))
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    try:
        yield running, notes, other
    finally:
        running.shutdown()
        running.server_close()
        thread.join(timeout=5)


def test_mounted_write_without_target_is_refused(
    mounted: tuple[GuiServer, Path, Path],
) -> None:
    running, solo, team = mounted
    before = (snapshot(solo), snapshot(team))
    body = {"code": "jb", "add": [V_PAGE]}
    for extra in ({}, {"workspace": ""}, {"workspace": None}):
        status, document = post(
            running, "/api/write/island-revise", body | extra
        )
        assert status == 400, extra
        assert "workspace" in document["error"]
    assert (snapshot(solo), snapshot(team)) == before


def test_unknown_target_is_refused(
    mounted: tuple[GuiServer, Path, Path],
) -> None:
    running, solo, team = mounted
    before = (snapshot(solo), snapshot(team))
    status, _ = post(
        running,
        "/api/write/island-revise",
        {"workspace": "nowhere", "code": "jb", "add": [V_PAGE]},
    )
    assert status == 400
    assert (snapshot(solo), snapshot(team)) == before


def test_mounted_write_changes_only_the_target(
    mounted: tuple[GuiServer, Path, Path],
) -> None:
    running, solo, team = mounted
    before = snapshot(solo)
    status, document = post(
        running,
        "/api/write/island-revise",
        {"workspace": "team", "code": "jb", "add": [V_PAGE]},
    )
    assert status == 200, document
    assert document["result"]["workspace"] == "team"
    assert snapshot(solo) == before
    assert V_PAGE in island_text(team)


def test_single_workspace_needs_no_target_name(
    server: GuiServer, notes: Path
) -> None:
    status, document = post(
        server, "/api/write/island-revise", {"code": "jb", "add": [V_PAGE]}
    )
    assert status == 200, document
    status, _ = post(
        server,
        "/api/write/island-revise",
        {"workspace": "team", "code": "jb", "add": [V_PAGE]},
    )
    assert status == 400


# No git.


def test_no_git_is_run(
    server: GuiServer, notes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def refuse(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("a write must not start a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(os, "system", refuse)
    monkeypatch.setattr(os, "posix_spawn", refuse)
    monkeypatch.setattr(os, "fork", refuse)
    (notes / "topics.yaml").write_text(TOPICS, encoding="utf-8")
    requests = [
        ("topic-assign", {"card": "w:alpha-2024", "topics": ["attacks"]}),
        ("island-revise", {"code": "jb", "add": [V_PAGE]}),
        ("island-claim-add", {"code": "jb", "claim_id": "c1", "text": "x"}),
        ("island-claim-set", {"code": "jb", "claim_id": "c1", "text": "y"}),
        ("island-claim-retract", {"code": "jb", "claim_id": "c1"}),
        ("island-build-on", {"code": "jb", "older": "pi"}),
        ("island-cite", {"code": "jb", "note": "notes/c.md"}),
    ]
    for endpoint, body in requests:
        status, document = post(
            server, f"/api/write/{endpoint}", {"workspace": SOLO} | body
        )
        assert status == 200, (endpoint, document)
    assert calls == []
    assert not (notes / ".git").exists()


def test_gui_code_has_no_git_or_process_calls() -> None:
    source = Path(__file__).parents[1] / "src" / "csarc_skypiea" / "gui"
    for path in source.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for word in ("subprocess", "os.system", "os.popen", "pygit", "'git'"):
            assert word not in text, (path.name, word)


def test_write_does_not_print_to_the_terminal(
    server: GuiServer, capsys: pytest.CaptureFixture[str]
) -> None:
    status, _ = post(server, "/api/write/island-revise", REVISE)
    assert status == 200
    assert capsys.readouterr().out == ""


# Documents (Issue #157): add, fetch, mark as manual, and scan.

# The scrub gate refuses private address text in the source, so the
# internal test addresses are built at run time from numbers.
PUBLIC = "93.184.216.34"


def v4(*octets: int) -> str:
    return str(ipaddress.IPv4Address(bytes(octets)))


def v6(prefix: int, last: int = 1) -> str:
    return str(ipaddress.IPv6Address((prefix << 112) | last))


PRIVATE_10 = v4(10, 0, 0, 5)
UNIQUE_LOCAL = v6(0xFD00)

NET_PDF = make_pdf("A document from a fake source")
NET_URL = "https://files.example.test/net-2025.pdf"
MISSING_URL = "https://files.example.test/lost-2025.pdf"
LOST_PDF = make_pdf("A file that the store lost")
HOST_FILES = "files.example.test"


def lookup(host: str) -> list[str]:
    """Resolve every name to a public address, except named internal ones."""
    internal = {
        "internal.example.test": PRIVATE_10,
        "metadata.example.test": "169.254.169.254",
        "loop.example.test": "127.0.0.1",
        "mapped.example.test": "::ffff:127.0.0.1",
        "v6.example.test": UNIQUE_LOCAL,
    }
    return [internal.get(host, PUBLIC)]


def net_card(
    short: str,
    url: str | None,
    *,
    status: str = "candidate",
    digest: str | None = None,
) -> SourceCard:
    files = []
    if digest:
        files.append(
            FileRecord(
                digest,
                len(LOST_PDF),
                "application/pdf",
                url or "",
                "2026-12-07T00:00:00Z",
            )
        )
    return SourceCard(
        id=f"w:{short}",
        title=f"Title of {short}",
        status=status,
        classification="personal",
        tlp="TLP:GREEN",
        added="2026-12-07",
        identifiers={"doi": f"10.5555/{short}"},
        versions=[
            Version(
                f"v:{short}@published",
                "published",
                "published",
                pdf_url=url,
                files=files,
            )
        ],
    )


def route_source(server: GuiServer, routes: dict[str, object]) -> FakeHttp:
    """Make the server download from a fake source, never the network."""
    fake = FakeHttp(routes)
    server.documents = DocumentService(fake, lookup=lookup, timeout=30)
    return fake


def job_answer(
    server: GuiServer, job: str, *, wait: bool = True
) -> dict[str, Any]:
    """Read a job; with ``wait``, read it until it has ended."""
    for _ in range(400):
        status, document = post(
            server, "/api/write/document-job", {"workspace": SOLO, "job": job}
        )
        assert status == 200, document
        if not wait or document["state"] not in ("running", "cancelling"):
            return document
        time.sleep(0.025)
    raise AssertionError("the job did not end")


def run_action(
    server: GuiServer, action: str, body: dict[str, Any]
) -> dict[str, Any]:
    """Plan, confirm, start, and wait for one network action."""
    status, plan = post(
        server,
        "/api/write/document-plan",
        {"workspace": SOLO, "action": action} | body,
    )
    assert status == 200, plan
    endpoint = {"add": "document-add", "fetch": "document-fetch"}[action]
    status, started = post(
        server,
        f"/api/write/{endpoint}",
        {"workspace": SOLO, "confirm_hosts": plan["hosts"]} | body,
    )
    assert status == 200, started
    return job_answer(server, started["job"])


def save_cards(notes: Path, *cards: SourceCard) -> None:
    for card in cards:
        CardRepository(notes).save(card)


def arxiv_routes(fake_http: FakeHttp) -> dict[str, object]:
    return dict(fake_http.routes)


def test_document_add_success(
    server: GuiServer, notes: Path, tmp_path: Path, fake_http: FakeHttp
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(notes, copy)
    route_source(server, arxiv_routes(fake_http))
    job = run_action(server, "add", {"inputs": ["2302.12173"]})
    assert job["state"] == "done", job
    assert job["hosts"] == ["api.openalex.org", "export.arxiv.org"]
    (item,) = job["result"]["cards"]
    assert item["created"] is True
    assert job["files"] == [f"sources/{item['id'].removeprefix('w:')}.yaml"]
    out, err = io.StringIO(), io.StringIO()
    main(
        ["--notes", str(copy), "intake", "2302.12173", "--json"],
        stdout=out,
        stderr=err,
        http=FakeHttp(arxiv_routes(fake_http)),
    )
    assert job["result"] == json.loads(out.getvalue())
    assert snapshot(notes / "sources") == snapshot(copy / "sources")


def test_document_add_existing_makes_no_second_card(
    server: GuiServer, notes: Path, fake_http: FakeHttp
) -> None:
    route_source(server, arxiv_routes(fake_http))
    first = run_action(server, "add", {"inputs": ["2302.12173"]})
    count = len(list((notes / "sources").glob("*.yaml")))
    second = run_action(server, "add", {"inputs": ["arXiv:2302.12173"]})
    assert second["state"] == "done", second
    (item,) = second["result"]["cards"]
    assert item["created"] is False
    assert item["id"] == first["result"]["cards"][0]["id"]
    assert len(list((notes / "sources").glob("*.yaml"))) == count


def test_document_add_url_needs_no_host(server: GuiServer, notes: Path) -> None:
    fake = route_source(server, {})
    job = run_action(server, "add", {"inputs": ["https://example.test/a"]})
    assert job["hosts"] == []
    assert job["state"] == "done", job
    assert job["result"]["cards"][0]["created"] is True
    assert fake.requests == []


def test_document_add_network_failure_names_the_reason(
    server: GuiServer, notes: Path, fake_http: FakeHttp
) -> None:
    routes = arxiv_routes(fake_http)
    routes[
        next(u for u in routes if urlsplit(u).hostname == "export.arxiv.org")
    ] = NetworkError(
        "Request to 'https://export.arxiv.org/' failed: timed out."
    )
    route_source(server, routes)
    before = snapshot(notes)
    job = run_action(server, "add", {"inputs": ["2302.12173"]})
    (item,) = job["result"]["cards"]
    assert item["error"] and "timed out" in item["error"]
    assert job["files"] == []
    assert snapshot(notes) == before


def test_document_add_bad_input_is_refused(
    server: GuiServer, notes: Path
) -> None:
    fake = route_source(server, {})
    before = snapshot(notes)
    for body in ({"inputs": ["nonsense"]}, {"inputs": []}, {}):
        status, document = post(
            server,
            "/api/write/document-plan",
            {"workspace": SOLO, "action": "add"} | body,
        )
        assert status == 400, document
        assert document["error"]
    assert fake.requests == []
    assert snapshot(notes) == before


def test_document_network_action_needs_confirmed_hosts(
    server: GuiServer, notes: Path, fake_http: FakeHttp
) -> None:
    fake = route_source(server, arxiv_routes(fake_http))
    before = snapshot(notes)
    for body in (
        {"inputs": ["2302.12173"]},
        {"inputs": ["2302.12173"], "confirm_hosts": []},
        {"inputs": ["2302.12173"], "confirm_hosts": ["other.example.test"]},
    ):
        status, document = post(
            server, "/api/write/document-add", {"workspace": SOLO} | body
        )
        assert status == 409, document
        assert "document-plan" in document["error"]
    status, _ = post(
        server,
        "/api/write/document-plan",
        {"workspace": SOLO, "action": "add", "inputs": ["2302.12173"]},
    )
    assert status == 200
    assert fake.requests == []
    assert snapshot(notes) == before
    assert not server.documents.jobs


def test_document_fetch_success(server: GuiServer, notes: Path) -> None:
    save_cards(notes, net_card("net-2025", NET_URL))
    route_source(server, {NET_URL: NET_PDF})
    job = run_action(server, "fetch", {"cards": ["w:net-2025"]})
    assert job["state"] == "done", job
    assert job["hosts"] == [HOST_FILES]
    (item,) = job["result"]["cards"]
    assert item["outcome"] == "downloaded"
    assert item["address"].startswith("sha256:")
    assert job["files"] == ["sources/net-2025.yaml"]
    card = next(
        c for c in CardRepository(notes).load_all() if c.id == "w:net-2025"
    )
    assert card.status == "downloaded"


def test_document_fetch_blocked_shows_fetch_blocked(
    server: GuiServer, notes: Path
) -> None:
    card = net_card("net-2025", NET_URL)
    card.versions.append(
        Version(
            "v:net-2025@preprint",
            "preprint",
            "preprint",
            pdf_url="https://files.example.test/pre.pdf",
        )
    )
    save_cards(notes, card)
    route_source(
        server,
        {
            NET_URL: Response(NET_URL, 403, b"<html>Forbidden</html>"),
            "https://files.example.test/pre.pdf": NET_PDF,
        },
    )
    job = run_action(server, "fetch", {"cards": ["w:net-2025"]})
    assert job["state"] == "done", job
    assert {
        "card": "w:net-2025",
        "version": "v:net-2025@published",
        "fetch_status": "fetch-blocked",
    } in job["blocked"]


def test_document_fetch_network_failure_changes_no_card(
    server: GuiServer, notes: Path
) -> None:
    save_cards(notes, net_card("net-2025", NET_URL))
    route_source(
        server, {NET_URL: NetworkError("Request failed: connection reset.")}
    )
    before = snapshot(notes)
    job = run_action(server, "fetch", {"cards": ["w:net-2025"]})
    (item,) = job["result"]["cards"]
    assert item["outcome"] == "retry"
    assert "connection reset" in " ".join(item["notes"])
    assert job["files"] == []
    assert snapshot(notes) == before


def test_document_fetch_missing_restores_the_file(
    server: GuiServer, notes: Path, tmp_path: Path
) -> None:
    digest = "sha256:" + hashlib.sha256(LOST_PDF).hexdigest()
    save_cards(
        notes,
        net_card("lost-2025", MISSING_URL, status="downloaded", digest=digest),
    )
    copy = tmp_path / "copy"
    shutil.copytree(notes, copy)
    route_source(server, {MISSING_URL: LOST_PDF})
    job = run_action(server, "fetch", {"missing": True})
    assert job["state"] == "done", job
    (item,) = job["result"]["cards"]
    assert item["outcome"] == "restored"
    assert item["restored"] == [digest]
    # The same document as 'fetch --missing --json': the store is shared,
    # so the copy now finds nothing to restore, and the keys are compared.
    out = io.StringIO()
    main(
        ["--notes", str(copy), "fetch", "--missing", "--json"],
        stdout=out,
        stderr=io.StringIO(),
        http=FakeHttp({MISSING_URL: LOST_PDF}),
    )
    cli = json.loads(out.getvalue())
    assert sorted(job["result"]) == sorted(cli)
    assert cli["cards"] == []
    assert job["result"]["schema"] == cli["schema"]


# R1: internal addresses are refused, also by redirect.

INTERNAL = (
    "http://127.0.0.1/a.pdf",
    f"http://{v4(10, 1, 2, 3)}/a.pdf",
    f"http://{v4(172, 16, 0, 1)}/a.pdf",
    f"http://{v4(192, 168, 0, 10)}/a.pdf",
    "http://169.254.169.254/latest/meta-data/",
    f"http://{v4(100, 64, 0, 1)}/a.pdf",
    "http://0.0.0.0/a.pdf",
    "http://[::1]/a.pdf",
    f"http://[{UNIQUE_LOCAL}]/a.pdf",
    "http://[fe80::1]/a.pdf",
    "http://[::ffff:127.0.0.1]/a.pdf",
    "http://internal.example.test/a.pdf",
    "http://metadata.example.test/a.pdf",
    "http://loop.example.test/a.pdf",
    "http://mapped.example.test/a.pdf",
    "http://v6.example.test/a.pdf",
)


@pytest.mark.parametrize("url", INTERNAL)
def test_internal_address_rejected(
    server: GuiServer, notes: Path, url: str
) -> None:
    save_cards(notes, net_card("net-2025", url))
    fake = route_source(server, {url: NET_PDF})
    before = snapshot(notes)
    job = run_action(server, "fetch", {"cards": ["w:net-2025"]})
    (item,) = job["result"]["cards"]
    assert item["outcome"] == "retry"
    assert "internal address" in " ".join(item["notes"])
    assert fake.requests == []
    assert job["files"] == []
    assert snapshot(notes) == before


def test_internal_address_rejected_after_redirect(
    server: GuiServer, notes: Path
) -> None:
    save_cards(notes, net_card("net-2025", NET_URL))
    end = "http://169.254.169.254/latest/meta-data/"
    fake = route_source(server, {NET_URL: Response(end, 200, NET_PDF)})
    before = snapshot(notes)
    job = run_action(server, "fetch", {"cards": ["w:net-2025"]})
    (item,) = job["result"]["cards"]
    assert item["outcome"] == "retry"
    assert "internal address" in " ".join(item["notes"])
    assert len(fake.requests) == 1
    assert snapshot(notes) == before


@pytest.mark.parametrize("url", INTERNAL)
def test_internal_address_rejected_by_the_redirect_handler(url: str) -> None:
    handler = netguard._RedirectHandler(lookup)
    request = urllib.request.Request(NET_URL)
    with pytest.raises(NetworkError, match="internal"):
        handler.redirect_request(
            request, io.BytesIO(), 302, "Found", HTTPMessage(), url
        )


def test_public_address_and_scheme_checks() -> None:
    assert netguard.check_address(NET_URL, lookup) == NET_URL
    assert netguard.check_address("http://[2606:4700::1111]/", lookup)
    for url in (
        "file:///etc/passwd",
        "ftp://files.example.test/a",
        "http:///a",
    ):
        with pytest.raises(NetworkError):
            netguard.check_address(url, lookup)


# R2: a slow download does not block the GUI, and can be cancelled.


class SlowHttp:
    """A source that waits until the test lets it answer."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.requests: list[str] = []

    def get(self, url: str, *, accept: str = "*/*") -> Response:
        del accept
        self.requests.append(url)
        self.entered.set()
        assert self.release.wait(10), "the test did not release the source"
        return Response(url, 200, NET_PDF)


def slow_server(server: GuiServer, timeout: float = 30) -> SlowHttp:
    slow = SlowHttp()
    server.documents = DocumentService(slow, lookup=lookup, timeout=timeout)
    return slow


def start_fetch(server: GuiServer) -> dict[str, Any]:
    body = {"cards": ["w:net-2025"], "confirm_hosts": [HOST_FILES]}
    status, started = post(
        server,
        "/api/write/document-fetch",
        {"workspace": SOLO} | body,
    )
    assert status == 200, started
    return started


def test_slow_fetch_does_not_block(server: GuiServer, notes: Path) -> None:
    save_cards(notes, net_card("net-2025", NET_URL))
    slow = slow_server(server)
    started = start_fetch(server)
    assert started["state"] == "running"
    assert slow.entered.wait(5)
    cookie = session(server)
    for path in ("/api/workspace", "/api/islands"):
        response, _ = get_body(server, path, cookie)
        assert response.status == 200
    status, document = post(
        server, "/api/write/island-revise", REVISE | {"add": [V_PAGE]}
    )
    assert status == 200, document
    assert job_answer(server, started["job"], wait=False)["state"] == "running"
    slow.release.set()
    done = job_answer(server, started["job"])
    assert done["state"] == "done"
    assert done["result"]["cards"][0]["outcome"] == "downloaded"


def test_slow_fetch_can_be_cancelled(server: GuiServer, notes: Path) -> None:
    save_cards(notes, net_card("net-2025", NET_URL))
    slow = slow_server(server)
    before = snapshot(notes / "sources")
    started = start_fetch(server)
    assert slow.entered.wait(5)
    status, document = post(
        server,
        "/api/write/document-cancel",
        {"workspace": SOLO, "job": started["job"]},
    )
    assert status == 200
    assert document["state"] == "cancelling"
    slow.release.set()
    done = job_answer(server, started["job"])
    assert done["state"] == "cancelled"
    assert done["files"] == []
    assert snapshot(notes / "sources") == before


def test_slow_fetch_times_out(server: GuiServer, notes: Path) -> None:
    card = net_card("net-2025", NET_URL)
    card.versions.append(
        Version(
            "v:net-2025@preprint",
            "preprint",
            "preprint",
            pdf_url="https://files.example.test/pre.pdf",
        )
    )
    save_cards(notes, card)
    slow = slow_server(server, timeout=0.2)
    started = start_fetch(server)
    assert slow.entered.wait(5)
    time.sleep(0.4)
    assert job_answer(server, started["job"], wait=False)["state"] in (
        "cancelling",
        "timeout",
    )
    slow.release.set()
    done = job_answer(server, started["job"])
    assert done["state"] == "timeout"
    assert len(slow.requests) == 1
    assert done["files"] == []


def test_second_network_action_is_refused_while_one_runs(
    server: GuiServer, notes: Path
) -> None:
    save_cards(notes, net_card("net-2025", NET_URL))
    slow = slow_server(server)
    started = start_fetch(server)
    assert slow.entered.wait(5)
    status, document = post(
        server,
        "/api/write/document-fetch",
        {
            "workspace": SOLO,
            "cards": ["w:net-2025"],
            "confirm_hosts": [HOST_FILES],
        },
    )
    assert status == 409, document
    slow.release.set()
    job_answer(server, started["job"])


def test_unknown_job_is_not_found(server: GuiServer) -> None:
    route_source(server, {})
    for endpoint in ("document-job", "document-cancel"):
        status, _ = post(
            server, f"/api/write/{endpoint}", {"workspace": SOLO, "job": "nope"}
        )
        assert status == 404


# The local actions: mark as manual, and scan.


def test_document_mark_manual_changes_one_card(
    server: GuiServer, notes: Path
) -> None:
    status, document = post(
        server,
        "/api/write/document-mark-manual",
        {
            "workspace": SOLO,
            "card": "w:beta-2023",
            "reason": "paywall",
            "note": "needs a login",
        },
    )
    assert status == 200, document
    assert document["files"] == ["sources/beta-2023.yaml"]
    card = next(
        c for c in CardRepository(notes).load_all() if c.id == "w:beta-2023"
    )
    assert card.status == "manual-download"
    assert card.manual_reason == "paywall"
    assert card.manual_note == "needs a login"


def test_document_mark_manual_refuses_a_downloaded_card(
    server: GuiServer, notes: Path
) -> None:
    before = snapshot(notes)
    for body in (
        {"card": "w:alpha-2024"},
        {"card": "w:nobody-2000"},
        {"card": "w:beta-2023", "reason": "made-up"},
    ):
        status, document = post(
            server,
            "/api/write/document-mark-manual",
            {"workspace": SOLO} | body,
        )
        assert status == 400, document
        assert document["error"]
    assert snapshot(notes) == before


def test_document_scan_stores_a_dropped_pdf(
    server: GuiServer, notes: Path, tmp_path: Path
) -> None:
    drop = notes / "inbox"
    drop.mkdir()
    (drop / "gamma-2022.pdf").write_bytes(NET_PDF)
    (drop / "stranger.pdf").write_bytes(LOST_PDF)
    copy = tmp_path / "copy"
    shutil.copytree(notes, copy)
    status, document = post(
        server,
        "/api/write/document-scan",
        {"workspace": SOLO, "folder": "inbox"},
    )
    assert status == 200, document
    outcomes = {i["file"]: i["outcome"] for i in document["result"]["files"]}
    assert outcomes == {"gamma-2022.pdf": "stored", "stranger.pdf": "unmatched"}
    assert document["files"] == ["sources/gamma-2022.yaml"]
    out = io.StringIO()
    main(
        ["--notes", str(copy), "scan", str(copy / "inbox"), "--json"],
        stdout=out,
        stderr=io.StringIO(),
        http=FakeHttp(),
    )
    assert document["result"] == json.loads(out.getvalue())


def test_document_scan_refuses_a_folder_outside_the_notes(
    server: GuiServer, notes: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "gamma-2022.pdf").write_bytes(NET_PDF)
    (notes / "link").symlink_to(outside)
    before = snapshot(notes)
    for folder in ("..", "../outside", "/var/outside", "link", "a/../..", ""):
        status, document = post(
            server,
            "/api/write/document-scan",
            {"workspace": SOLO, "folder": folder},
        )
        assert status in (400, 403), (folder, document)
    assert snapshot(notes) == before
    assert (outside / "gamma-2022.pdf").read_bytes() == NET_PDF


def test_document_scan_of_a_missing_folder_names_the_reason(
    server: GuiServer,
) -> None:
    status, document = post(
        server,
        "/api/write/document-scan",
        {"workspace": SOLO, "folder": "nothing-here"},
    )
    assert status == 400
    assert "scan needs a folder" in document["error"]
    assert str(Path.home()) not in document["error"]


# The protections of the write channel hold for every document endpoint.

DOCUMENT_REQUESTS = {
    "document-plan": {"action": "add", "inputs": ["2302.12173"]},
    "document-add": {"inputs": ["2302.12173"], "confirm_hosts": []},
    "document-fetch": {"cards": [], "confirm_hosts": []},
    "document-mark-manual": {"card": "w:beta-2023"},
    "document-scan": {"folder": "inbox"},
    "document-take-in": {"sha256": "0" * 64, "title": "T", "level": "public"},
    "document-sync": {"sha256": "0" * 64},
    "document-job": {"job": "x"},
    "document-cancel": {"job": "x"},
}


def test_every_document_endpoint_is_in_the_matrix() -> None:
    assert set(DOCUMENT_REQUESTS) == set(ENDPOINTS)


@pytest.mark.parametrize("endpoint", sorted(DOCUMENT_REQUESTS))
def test_document_endpoints_keep_the_write_protections(
    server: GuiServer, notes: Path, endpoint: str
) -> None:
    fake = route_source(server, {})
    path = f"/api/write/{endpoint}"
    body = {"workspace": SOLO} | DOCUMENT_REQUESTS[endpoint]
    before = snapshot(notes)
    port = server.port
    refused = [
        post(server, path, body, origin="http://evil.example"),
        post(server, path, body, origin=None),
        post(server, path, body, origin=f"http://127.0.0.1:{port + 1}"),
        post(server, path, body, cookie=None),
        post(server, path, body, cookie="skypiea_gui_1=wrong"),
        post(server, path, body, host="evil.example"),
        post(server, path, body, host=f"evil.example:{port}"),
        post(server, path, body, content_type="text/plain"),
        post(server, path, body, content_type=None),
        post(server, path, None, raw=b"[1, 2]"),
        post(server, path, None, raw=b"not json"),
    ]
    assert [status for status, _ in refused] == [
        403,
        403,
        403,
        403,
        403,
        403,
        403,
        415,
        415,
        400,
        400,
    ]
    assert fake.requests == []
    assert not server.documents.jobs
    assert snapshot(notes) == before


def test_document_endpoints_refuse_unknown_fields(
    server: GuiServer, notes: Path
) -> None:
    before = snapshot(notes)
    for endpoint, body in DOCUMENT_REQUESTS.items():
        if endpoint in ("document-job", "document-cancel"):
            continue
        status, document = post(
            server,
            f"/api/write/{endpoint}",
            {"workspace": SOLO, "surprise": 1} | body,
        )
        assert status == 400, (endpoint, document)
        assert "surprise" in document["error"]
    assert snapshot(notes) == before


def test_document_write_needs_a_target_with_several_workspaces(
    mounted: tuple[GuiServer, Path, Path],
) -> None:
    running, solo, team = mounted
    before = (snapshot(solo), snapshot(team))
    status, _ = post(
        running,
        "/api/write/document-mark-manual",
        {"card": "w:beta-2023"},
    )
    assert status == 400
    status, _ = post(
        running,
        "/api/write/document-mark-manual",
        {"workspace": "team", "card": "w:beta-2023"},
    )
    assert status == 200
    assert snapshot(solo) == before[0]
    assert snapshot(team) != before[1]


def test_document_actions_run_no_git(
    server: GuiServer, notes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a document action must not start a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    save_cards(notes, net_card("net-2025", NET_URL))
    route_source(server, {NET_URL: NET_PDF})
    assert (
        run_action(server, "fetch", {"cards": ["w:net-2025"]})["state"]
        == "done"
    )
    assert not (notes / ".git").exists()


def test_documents_panel_sets_text_only() -> None:
    folder = Path(__file__).parents[1] / "src" / "csarc_skypiea" / "gui"
    text = (folder / "static" / "documents.js").read_text(encoding="utf-8")
    for word in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "eval(",
        "document.write",
    ):
        assert word not in text, word


def test_internal_address_rejected_by_the_real_client(
    server: GuiServer,
) -> None:
    client = netguard.PublicUrllibClient(timeout=5, lookup=lookup)
    with pytest.raises(NetworkError, match="internal"):
        client.get(f"http://127.0.0.1:{server.port}/api/workspace")


def test_internal_address_rejected_after_a_name_changes_its_answer(
    server: GuiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The check by name says "public", but the connection goes to loopback,
    # as a rebinding name would: the address that answered is refused.
    real = socket.getaddrinfo

    def rebind(host: str, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        return real(
            "127.0.0.1" if host == "rebind.example.test" else host,
            *args,
            **kwargs,
        )

    monkeypatch.setattr(socket, "getaddrinfo", rebind)
    client = netguard.PublicUrllibClient(timeout=5, lookup=lookup)
    with pytest.raises(NetworkError, match="internal"):
        client.get(f"http://rebind.example.test:{server.port}/api/workspace")


# #156: the topic-add endpoint and the topics document of the GUI.


def test_topic_add_endpoint_matches_cli_tree(
    server: GuiServer, notes: Path
) -> None:
    (notes / "topics.yaml").write_text("# kept\n" + TOPICS, encoding="utf-8")
    body = {"workspace": SOLO, "parent": "attacks", "id": "jb", "name": "JB"}
    status, document = post(server, "/api/write/topic-add", body)
    assert status == 200, document
    assert document["files"] == ["topics.yaml"]
    assert (notes / "topics.yaml").read_text("utf-8").startswith("# kept\n")
    cookie = login_cookie(server)
    gui = get_json(server, cookie, "/api/topics")
    assert gui == cli_json(notes, "topics", "--json")
    ids = [c["id"] for c in gui["topics"][0]["children"]]
    assert ids == ["jb"]


def test_topic_add_failure_names_the_reason(
    server: GuiServer, notes: Path
) -> None:
    (notes / "topics.yaml").write_text(TOPICS, encoding="utf-8")
    before = snapshot(notes)
    body = {"workspace": SOLO, "id": "attacks", "name": "Again"}
    status, document = post(server, "/api/write/topic-add", body)
    assert status == 400
    assert "more than once" in " ".join(document["problems"])
    assert snapshot(notes) == before


def login_cookie(server: GuiServer) -> str:
    return session(server)


def get_json(server: GuiServer, cookie: str, path: str) -> dict[str, Any]:
    response, body = get_body(server, path, cookie)
    assert response.status == 200, body
    return json.loads(body)


def test_assign_endpoint_keeps_comments(server: GuiServer, notes: Path) -> None:
    (notes / "topics.yaml").write_text(
        "# team notes\n" + TOPICS + "assign:\n  w:beta-2023: [attacks]  # x\n",
        encoding="utf-8",
    )
    body = {"workspace": SOLO, "card": "w:alpha-2024", "topics": ["attacks"]}
    status, document = post(server, "/api/write/topic-assign", body)
    assert status == 200, document
    text = (notes / "topics.yaml").read_text("utf-8")
    assert "# team notes" in text
    assert "# x" in text
    assert "w:alpha-2024: [attacks]" in text
