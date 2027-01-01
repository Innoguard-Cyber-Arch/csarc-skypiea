"""Tests for the local web GUI (Issue #62).

The server tests send real HTTP requests to a server on port 0 that reads
a synthetic notes repository and store. The autouse ``no_network`` fixture
blocks every connection; ``loopback_only`` lets connections to 127.0.0.1
through and still blocks the rest.
"""

import base64
import dataclasses
import errno
import hashlib
import http.client
import io
import json
import re
import shutil
import socket
import subprocess
import threading
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import FakeHttp, NetworkBlockedError, make_pages_pdf
from test_export_public import card_yaml, fill
from test_export_public import export as export_public_run
from test_layout import make_card, write, write_island

from csarc_skypiea import public_export
from csarc_skypiea.cards import CardRepository, FileRecord
from csarc_skypiea.cli import main
from csarc_skypiea.commands import gui as gui_command
from csarc_skypiea.config import CONFIG_ENV, load_config
from csarc_skypiea.gui import data as gui_data
from csarc_skypiea.gui import server as gui_server
from csarc_skypiea.gui.data import FileRef, GuiData
from csarc_skypiea.gui.server import (
    FILE_POLICY,
    SERVER_ERROR,
    GuiHandler,
    GuiServer,
    LocalServer,
    UnsatisfiableRangeError,
    byte_range,
)
from csarc_skypiea.sky import build_sky
from csarc_skypiea.store import Classification, ContentStore, LocalBackend

# Taken at import time, before the autouse fixture replaces them.
REAL_CONNECT = socket.socket.connect
REAL_CREATE_CONNECTION = socket.create_connection

STATIC = Path(gui_server.__file__).with_name("static")
VENDOR = STATIC / "vendor" / "three"
LEVELS = ("public", "personal", "private", "secret")
PDF = make_pages_pdf(["first page", "second page", "third page"])
HTML = b"<script>alert(1)</script>"
ZETA = b"%PDF-1.4 a file of a card above the levels\n"
LABELS = '---\nclassification: "secret"\ntlp: "TLP:RED"\n---\n'
ISLAND = {
    "title": "Prompt injection",
    "question": "How does indirect prompt injection happen?",
    "kind": "once",
    "status": "active",
    "created": "2026-12-01",
}


@pytest.fixture(autouse=True)
def loopback_only(no_network: None, monkeypatch: pytest.MonkeyPatch) -> None:
    del no_network

    def connect(sock: socket.socket, address: object) -> None:
        if not isinstance(address, tuple) or address[0] != "127.0.0.1":
            raise NetworkBlockedError("tests may connect only to 127.0.0.1")
        REAL_CONNECT(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", REAL_CREATE_CONNECTION)


@pytest.fixture
def store(isolated_home: Path) -> ContentStore:
    """The 'solo-local' store of the example configuration."""
    root = isolated_home / "stores" / "solo"
    return ContentStore(
        "solo-local", LocalBackend(root), Classification(LEVELS), "secret"
    )


@pytest.fixture
def notes(tmp_path: Path, store: ContentStore) -> Path:
    """A notes repository with three islands, every house state, and notes.

    It has a stored PDF, a stored HTML file, a manual download, a blocked
    version, a secret card, a card whose level the workspace does not
    know, and a card ID that has no card.
    """
    root = tmp_path / "notes-repo"
    root.mkdir()
    pdf = store.put_bytes(PDF, level="personal").address
    html = store.put_bytes(HTML, level="personal").address
    zeta = store.put_bytes(ZETA, level="secret").address
    cards = [
        make_card("alpha-2024", "Alpha work", digest=pdf),
        make_card("beta-2023", "Beta work"),
        make_card(
            "gamma-2022",
            "Gamma work",
            status="manual-download",
            manual_reason="paywall",
        ),
        make_card(
            "delta-2021",
            "Delta work",
            digest=pdf,
            fetch_status="fetch-blocked",
        ),
        make_card("eps-2020", "Secret work", level="secret"),
        make_card(
            "zeta-2019", "Unknown level work", level="unknown", digest=zeta
        ),
        make_card("page-2018", "Saved web page"),
    ]
    cards[-1].versions[0].files = [
        FileRecord(
            html,
            len(HTML),
            "text/html",
            "scan:page.html",
            "2026-12-07T00:00:00Z",
        )
    ]
    for card in cards:
        CardRepository(root).save(card)
    write_island(
        root,
        "pi",
        ISLAND
        | {
            "kind": "long",
            "review_every": 30,
            "topics": [{"attacks": ["injection"]}, "defenses"],
            "sources": [
                {"id": "w:alpha-2024", "topic": "attacks/injection"},
                {"id": "w:beta-2023", "topic": "attacks"},
                "w:gamma-2022",
                {"id": "w:delta-2021", "topic": "defenses"},
                {"id": "w:eps-2020", "topic": "defenses"},
                "w:zeta-2019",
                "w:renamed-2024",
            ],
        },
    )
    write_island(
        root,
        "jb",
        ISLAND
        | {
            "title": "Jailbreaks",
            "sources": ["w:alpha-2024", "w:page-2018"],
        },
    )
    write_island(
        root,
        "old",
        ISLAND
        | {
            "title": "Old survey",
            "status": "archived",
            "sources": ["w:beta-2023", "w:gamma-2022"],
        },
    )
    write(
        root,
        "islands/pi/a.md",
        LABELS + "Claim [@w:alpha-2024; @v:alpha-2024@published, p.2].\n",
    )
    write(root, "notes/c.md", LABELS + "Elsewhere [@w:delta-2021, p.3].\n")
    return root


@pytest.fixture
def server(example_config: Path, notes: Path) -> Iterator[GuiServer]:
    config = load_config(example_config)
    workspace = config.select_workspace(None)
    data = GuiData(config, workspace, notes, lambda line: None)
    running = GuiServer(data, port=0)
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    try:
        yield running
    finally:
        running.shutdown()
        running.server_close()
        thread.join(timeout=5)


def request(
    server: LocalServer,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    host: str | None = "default",
) -> http.client.HTTPResponse:
    connection = http.client.HTTPConnection("127.0.0.1", server.port)
    connection.putrequest(method, path, skip_host=True)
    if host == "default":
        connection.putheader("Host", f"127.0.0.1:{server.port}")
    elif host is not None:
        connection.putheader("Host", host)
    for name, value in (headers or {}).items():
        connection.putheader(name, value)
    connection.endheaders()
    response = connection.getresponse()
    response.read()
    connection.close()
    return response


def get_body(
    server: LocalServer, path: str, cookie: str
) -> tuple[http.client.HTTPResponse, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", server.port)
    connection.request("GET", path, headers={"Cookie": cookie})
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response, body


def login(server: LocalServer) -> str:
    """Spend the token and return the Cookie header value."""
    response = request(server, f"/?token={server.session.token}")
    assert response.status == 303
    set_cookie = response.headers["Set-Cookie"]
    return set_cookie.split(";", 1)[0]


# AC2 and R2: the vendored Three.js files match the manifest.


def manifest() -> dict:
    return json.loads((VENDOR / "manifest.json").read_text(encoding="utf-8"))


def test_vendor_manifest_names_the_pinned_release() -> None:
    data = manifest()
    assert data["name"] == "three"
    assert data["version"] == "0.187.0"
    assert data["license"] == "MIT"
    assert data["source"] == (
        "https://registry.npmjs.org/three/-/three-0.187.0.tgz"
    )


def test_vendored_files_match_manifest_sha256() -> None:
    for entry in manifest()["files"]:
        data = (VENDOR / entry["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry


def test_vendor_folder_has_only_listed_files() -> None:
    listed = {entry["path"] for entry in manifest()["files"]}
    present = {
        path.relative_to(VENDOR).as_posix()
        for path in VENDOR.rglob("*")
        if path.is_file()
    }
    assert present == listed | {"manifest.json"}


def test_vendored_license_is_mit() -> None:
    text = (VENDOR / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("The MIT License")


def test_front_end_has_no_external_url() -> None:
    for path in STATIC.glob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"https?://|//cdn|wss?://", text), path


# AC1: the command binds 127.0.0.1 and opens the browser.


def test_server_binds_loopback_on_a_random_port(server: GuiServer) -> None:
    host, port = server.server_address[:2]
    assert host == "127.0.0.1"
    assert port == server.port
    assert port != 0
    assert server.url.startswith(f"http://127.0.0.1:{port}/?token=")


def gui_cli(
    monkeypatch: pytest.MonkeyPatch, notes: Path, *argv: str
) -> tuple[int, str, list[str], list[tuple[str, int]]]:
    opened: list[str] = []
    bound: list[tuple[str, int]] = []

    def serve(self: GuiServer, poll_interval: float = 0.5) -> None:
        del poll_interval
        bound.append((str(self.server_address[0]), self.port))
        raise KeyboardInterrupt

    monkeypatch.setattr(GuiServer, "serve_forever", serve)
    monkeypatch.setattr(gui_command.webbrowser, "open", opened.append)
    out, err = io.StringIO(), io.StringIO()
    status = main(["--notes", str(notes), "gui", *argv], stdout=out, stderr=err)
    assert "ERROR" not in err.getvalue()
    return status, out.getvalue(), opened, bound


@pytest.mark.usefixtures("example_config")
def test_gui_command_opens_the_browser(
    monkeypatch: pytest.MonkeyPatch, notes: Path
) -> None:
    status, out, opened, bound = gui_cli(monkeypatch, notes)
    assert status == 0
    lines = out.splitlines()
    assert lines[0] == "workspace: solo"
    assert bound[0][0] == "127.0.0.1"
    url = f"http://127.0.0.1:{bound[0][1]}/?token="
    assert len(opened) == 1
    assert opened[0].startswith(url)
    assert f"'{opened[0]}'" in lines[1]
    assert lines[-1] == "OK: Stopped the GUI."


@pytest.mark.usefixtures("example_config")
def test_gui_command_no_browser(
    monkeypatch: pytest.MonkeyPatch, notes: Path
) -> None:
    status, out, opened, _ = gui_cli(monkeypatch, notes, "--no-browser")
    assert status == 0
    assert opened == []
    assert "/?token=" in out


@pytest.mark.usefixtures("example_config")
def test_gui_command_uses_the_given_port(
    monkeypatch: pytest.MonkeyPatch, notes: Path
) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    _, _, _, bound = gui_cli(
        monkeypatch, notes, "--no-browser", "--port", str(port)
    )
    assert bound == [("127.0.0.1", port)]


# AC3 and R1: token, cookie, and Host checks.


def test_request_without_token_is_rejected(server: GuiServer) -> None:
    for path in ("/", "/api/layout", "/api/workspace", "/static/app.js"):
        response = request(server, path)
        assert response.status == 403, path
        assert "Set-Cookie" not in response.headers


def test_invalid_token_is_rejected(server: GuiServer) -> None:
    response = request(server, "/?token=not-the-token")
    assert response.status == 403
    assert "Set-Cookie" not in response.headers


def test_valid_token_sets_strict_cookie_and_drops_token(
    server: GuiServer,
) -> None:
    response = request(server, f"/api/layout?token={server.session.token}")
    assert response.status == 303
    assert response.headers["Location"] == "/"
    parts = [p.strip() for p in response.headers["Set-Cookie"].split(";")]
    name, value = parts[0].split("=", 1)
    assert name == f"skypiea_gui_{server.port}"
    assert value == server.session.cookie
    assert value != server.session.token
    flags = {p.lower() for p in parts[1:]}
    assert {"httponly", "samesite=strict", "path=/"} <= flags


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("/api/layout", "/api/layout"),
        ("/api/queue?island=alpha", "/api/queue?island=alpha"),
        ("/files/abc#page=2", "/files/abc#page=2"),
        ("", "/"),
        ("//evil.example/", "/"),
        ("/\\evil.example/", "/"),
        ("https://evil.example/", "/"),
        ("/a\r\nSet-Cookie: x=1", "/"),
        ("/caf\u00e9", "/"),
    ],
)
def test_redirects_stay_on_this_server(location: str, expected: str) -> None:
    assert gui_server._same_origin_path(location) == expected


def test_token_redirect_never_leaves_the_server(server: GuiServer) -> None:
    response = request(server, f"//evil.example/?token={server.session.token}")
    assert response.status == 303
    location = response.headers["Location"]
    assert gui_server._same_origin_path(location) == location
    assert not location.startswith(("//", "/\\"))


def test_token_works_once(server: GuiServer) -> None:
    login(server)
    response = request(server, f"/?token={server.session.token}")
    assert response.status == 403
    assert "Set-Cookie" not in response.headers


def test_cookie_opens_pages(server: GuiServer) -> None:
    cookie = login(server)
    for path in ("/", "/api/layout", "/api/workspace", "/static/app.js"):
        response = request(server, path, headers={"Cookie": cookie})
        assert response.status == 200, path


def test_cookie_with_token_redirects_without_token(
    server: GuiServer,
) -> None:
    cookie = login(server)
    response = request(server, "/?token=anything", headers={"Cookie": cookie})
    assert response.status == 303
    assert response.headers["Location"] == "/"


def test_wrong_cookie_is_rejected(server: GuiServer) -> None:
    name = f"skypiea_gui_{server.port}"
    for cookie in (f"{name}=wrong", f"{name}={server.session.token}", "x="):
        response = request(server, "/", headers={"Cookie": cookie})
        assert response.status == 403, cookie


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:{port}",
        "127.0.0.1",
        "127.0.0.1:1",
        "localhost.evil.example:{port}",
        "0.0.0.0:{port}",
        None,
    ],
)
def test_bad_host_is_rejected(server: GuiServer, host: str | None) -> None:
    cookie = login(server)
    value = None if host is None else host.format(port=server.port)
    response = request(server, "/", headers={"Cookie": cookie}, host=value)
    assert response.status == 403
    response = request(server, f"/?token={server.session.token}", host=value)
    assert response.status == 403


def test_localhost_host_is_allowed(server: GuiServer) -> None:
    cookie = login(server)
    response = request(
        server,
        "/",
        headers={"Cookie": cookie},
        host=f"localhost:{server.port}",
    )
    assert response.status == 200


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_write_methods_are_rejected(server: GuiServer, method: str) -> None:
    cookie = login(server)
    response = request(server, "/", method=method, headers={"Cookie": cookie})
    assert response.status == 405
    assert response.headers["Allow"] == "GET, POST"


def test_post_without_origin_or_json_is_forbidden(server: GuiServer) -> None:
    """POST is guarded; the full checks are in ``test_gui_write.py``."""
    cookie = login(server)
    response = request(server, "/", method="POST", headers={"Cookie": cookie})
    assert response.status == 403


@pytest.mark.parametrize(
    "path",
    [
        "/static/../server.py",
        "/static/%2e%2e/server.py",
        "/static/vendor/three/LICENSE",
        "/static/vendor//three/three.module.js",
        "/static/missing.js",
        "/server.py",
    ],
)
def test_static_paths_stay_in_folder(server: GuiServer, path: str) -> None:
    cookie = login(server)
    response = request(server, path, headers={"Cookie": cookie})
    assert response.status == 404


# AC2: Content-Security-Policy without external origins.


def test_csp_allows_only_same_origin(server: GuiServer) -> None:
    for path in ("/", "/api/layout"):
        response = request(server, path)
        policy = response.headers["Content-Security-Policy"]
        assert "default-src 'self'" in policy
        assert "http" not in policy
        assert "*" not in policy
        assert "'unsafe-inline'" not in policy
        assert "'unsafe-eval'" not in policy
        for directive in policy.split(";"):
            for source in directive.split()[1:]:
                assert (
                    source == "'self'"
                    or source == "'none'"
                    or (source.startswith("'sha256-"))
                ), source


def test_csp_hash_matches_the_import_map(server: GuiServer) -> None:
    cookie = login(server)
    response, body = get_body(server, "/", cookie)
    assert response.status == 200
    found = re.search(
        rb'<script type="importmap">(.*?)</script>', body, re.DOTALL
    )
    assert found is not None
    digest = base64.b64encode(hashlib.sha256(found.group(1)).digest())
    policy = response.headers["Content-Security-Policy"]
    assert f"script-src 'self' 'sha256-{digest.decode()}'" in policy
    imports = json.loads(found.group(1))["imports"]
    assert all(target.startswith("/static/") for target in imports.values())
    assert body.count(b"<script") == 2


def test_security_headers_on_every_response(server: GuiServer) -> None:
    for response in (request(server, "/"), request(server, "/", host=None)):
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Frame-Options"] == "DENY"


def test_token_redirect_goes_to_the_home_page(
    server: GuiServer,
) -> None:
    response = request(
        server, f"/api/queue?island=pi&token={server.session.token}"
    )
    assert response.status == 303
    assert response.headers["Location"] == "/"


# AC6: each API document equals the --json document of the same command.


def cli_json(notes: Path, *argv: str) -> dict[str, Any]:
    out, err = io.StringIO(), io.StringIO()
    main(
        ["--notes", str(notes), *argv], stdout=out, stderr=err, http=FakeHttp()
    )
    assert "ERROR" not in err.getvalue(), err.getvalue()
    return json.loads(out.getvalue())


def api_json(server: GuiServer, cookie: str, path: str) -> dict[str, Any]:
    response, body = get_body(server, path, cookie)
    assert response.status == 200, body
    assert response.headers["Content-Type"] == "application/json"
    return json.loads(body)


def assert_same_fields(gui: Any, cli: Any, where: str = "$") -> None:  # noqa: ANN401
    """Compare two JSON values key by key, naming the first difference."""
    assert type(gui) is type(cli), where
    if isinstance(cli, dict):
        assert sorted(gui) == sorted(cli), where
        for key in cli:
            assert_same_fields(gui[key], cli[key], f"{where}.{key}")
    elif isinstance(cli, list):
        assert len(gui) == len(cli), where
        for index, (left, right) in enumerate(zip(gui, cli, strict=True)):
            assert_same_fields(left, right, f"{where}[{index}]")
    else:
        assert gui == cli, where


PARITY = [
    ("/api/workspace", ["workspace", "--json"]),
    ("/api/islands", ["island", "list", "--all", "--json"]),
    ("/api/stale", ["island", "stale", "--json"]),
    ("/api/island/pi", ["island", "show", "pi", "--json"]),
    ("/api/island/old", ["island", "show", "old", "--json"]),
    ("/api/inventory", ["inventory", "--json"]),
    ("/api/inventory?island=jb", ["inventory", "--island", "jb", "--json"]),
    ("/api/queue", ["queue", "--json"]),
    ("/api/queue?island=old", ["queue", "--island", "old", "--json"]),
    ("/api/check", ["check", "--json"]),
    ("/api/layout", ["layout", "--all"]),
    ("/api/topics", ["topics", "--json"]),
    ("/api/land", ["layout", "--land"]),
]


@pytest.mark.parametrize(("path", "argv"), PARITY, ids=[p for p, _ in PARITY])
def test_api_equals_cli_json(
    server: GuiServer, notes: Path, path: str, argv: list[str]
) -> None:
    cookie = login(server)
    gui = api_json(server, cookie, path)
    cli = cli_json(notes, *argv)
    assert_same_fields(gui, cli)
    assert gui["workspace"] == "solo"


def test_unknown_island_is_not_found(server: GuiServer) -> None:
    cookie = login(server)
    for path in ("/api/island/nowhere", "/api/island/..%2Fsources"):
        response, _ = get_body(server, path, cookie)
        assert response.status == 404, path


# R3: the GUI applies the level rules of the library, as the CLI does.


def test_levels_follow_the_library_rules(
    server: GuiServer, notes: Path
) -> None:
    cookie = login(server)
    workspace = api_json(server, cookie, "/api/workspace")
    layout = api_json(server, cookie, "/api/layout")
    assert layout == cli_json(notes, "layout", "--all")
    cap = workspace["classification"][-1]
    assert layout["max_level"] == cap
    levels = workspace["classification"]
    houses = {
        h["id"]: h for island in layout["islands"] for h in island["houses"]
    }
    assert all(
        levels.index(h["level"]) <= levels.index(cap) for h in houses.values()
    )
    # A card with a level that the workspace does not know, and a card ID
    # with no card, count as the highest level, like a note without one.
    assert houses["w:zeta-2019"]["level"] == cap
    assert houses["w:renamed-2024"]["level"] == cap
    assert layout["level"] == cap
    assert "Secret work" not in json.dumps(layout)


# AC5: the card detail has versions, files, and citing notes.


def test_card_detail_lists_versions_files_and_citations(
    server: GuiServer,
) -> None:
    cookie = login(server)
    card = api_json(server, cookie, "/api/card/w%3Adelta-2021")
    assert card["title"] == "Delta work"
    versions = {v["id"]: v for v in card["versions"]}
    published = versions["v:delta-2021@published"]
    assert published["files"][0]["stored"] is True
    assert published["files"][0]["sha256"].startswith("sha256:")
    assert versions["v:delta-2021@preprint"]["fetch_status"] == "fetch-blocked"
    assert card["cited_by"] == [
        {
            "note": "notes/c.md",
            "line": 5,
            "id": "w:delta-2021",
            "first_page": 3,
            "last_page": 3,
        }
    ]
    response, _ = get_body(server, "/api/card/w%3Arenamed-2024", cookie)
    assert response.status == 404


# AC6: stored files stream with Range; citations open at their page.


def pdf_digest() -> str:
    return hashlib.sha256(PDF).hexdigest()


def test_pdf_opens_inline_with_its_own_policy(server: GuiServer) -> None:
    cookie = login(server)
    response, body = get_body(server, f"/files/{pdf_digest()}", cookie)
    assert response.status == 200
    assert body == PDF
    assert response.headers["Content-Type"] == "application/pdf"
    assert response.headers["Content-Disposition"].startswith("inline;")
    assert response.headers["Accept-Ranges"] == "bytes"
    assert response.headers["Content-Length"] == str(len(PDF))
    assert response.headers["Content-Security-Policy"] == FILE_POLICY
    assert response.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    ("header", "start", "end"),
    [("bytes=0-9", 0, 9), ("bytes=10-", 10, None), ("bytes=-5", -5, None)],
)
def test_pdf_range_request(
    server: GuiServer, header: str, start: int, end: int | None
) -> None:
    cookie = login(server)
    connection = http.client.HTTPConnection("127.0.0.1", server.port)
    connection.request(
        "GET",
        f"/files/{pdf_digest()}",
        headers={"Cookie": cookie, "Range": header},
    )
    response = connection.getresponse()
    body = response.read()
    connection.close()
    expected = PDF[start : None if end is None else end + 1]
    assert response.status == 206
    assert body == expected
    first = start % len(PDF)
    last = first + len(expected) - 1
    assert response.headers["Content-Range"] == (
        f"bytes {first}-{last}/{len(PDF)}"
    )


def test_range_past_the_end_is_not_satisfiable(server: GuiServer) -> None:
    cookie = login(server)
    response = request(
        server,
        f"/files/{pdf_digest()}",
        headers={"Cookie": cookie, "Range": f"bytes={len(PDF)}-"},
    )
    assert response.status == 416
    assert response.headers["Content-Range"] == f"bytes */{len(PDF)}"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("bytes=0-0", (0, 0)),
        ("bytes=5-2", None),
        ("bytes=0-1,4-5", None),
        ("items=0-1", None),
        ("bytes=-", None),
        ("bytes=-500", (0, 99)),
        ("bytes=90-500", (90, 99)),
        ("bytes=\u0660-\u0663", None),
        ("bytes=" + "9" * 19 + "-", None),
    ],
)
def test_byte_range(header: str | None, expected: tuple | None) -> None:
    assert byte_range(header, 100) == expected


@pytest.mark.parametrize("header", ["bytes=100-", "bytes=-0"])
def test_byte_range_unsatisfiable(header: str) -> None:
    with pytest.raises(UnsatisfiableRangeError):
        byte_range(header, 100)


def test_other_files_download_and_never_render(server: GuiServer) -> None:
    cookie = login(server)
    digest = hashlib.sha256(HTML).hexdigest()
    response, body = get_body(server, f"/files/{digest}", cookie)
    assert response.status == 200
    assert body == HTML
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["Content-Disposition"].startswith("attachment;")


def test_only_files_that_a_card_lists_are_served(
    server: GuiServer, store: ContentStore
) -> None:
    loose = store.put_bytes(b"not on any card", level="public").address
    cookie = login(server)
    for path in (
        f"/files/{loose.removeprefix('sha256:')}",
        "/files/" + "0" * 64,
        "/files/not-a-digest",
    ):
        response, _ = get_body(server, path, cookie)
        assert response.status == 404, path


def test_citation_opens_the_pdf_at_its_page(server: GuiServer) -> None:
    cookie = login(server)
    response, _ = get_body(
        server, "/cite?ref=v%3Aalpha-2024%40published&page=2", cookie
    )
    assert response.status == 303
    assert response.headers["Location"] == f"/files/{pdf_digest()}#page=2"
    response, _ = get_body(server, "/cite?ref=w%3Aalpha-2024", cookie)
    assert response.headers["Location"] == f"/files/{pdf_digest()}"
    response, _ = get_body(server, "/cite?ref=w%3Abeta-2023&page=1", cookie)
    assert response.status == 404


# AC6: the GUI writes nothing and runs no git.


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_gui_writes_nothing_and_runs_no_git(
    server: GuiServer,
    notes: Path,
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the GUI must not run a program")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    before = snapshot(notes), snapshot(isolated_home / "stores")
    cookie = login(server)
    paths = [path for path, _ in PARITY] + [
        "/",
        "/api/card/w%3Aalpha-2024",
        f"/files/{pdf_digest()}",
        "/cite?ref=w%3Aalpha-2024&page=1",
    ]
    for path in paths:
        response, _ = get_body(server, path, cookie)
        assert response.status in (200, 303), path
    assert (snapshot(notes), snapshot(isolated_home / "stores")) == before


# Security review of #62.


def fetch(
    server: GuiServer, path: str, cookie: str, **headers: str
) -> tuple[http.client.HTTPResponse, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", server.port)
    connection.request("GET", path, headers={"Cookie": cookie, **headers})
    response = connection.getresponse()
    try:
        body = response.read()
    except http.client.IncompleteRead as error:
        body = error.partial
    connection.close()
    return response, body


def test_card_outside_the_levels_matches_cli(
    server: GuiServer, notes: Path
) -> None:
    """Finding 1: the CLI lists such a card, so the GUI shows it too.

    'inventory' and 'island show' list a card whose level the workspace
    does not know, with its title, and 'store get' reads its file; only
    'check' reports it. The GUI shows the same and hides no more.
    """
    inventory = cli_json(notes, "inventory", "--json")
    row = next(c for c in inventory["cards"] if c["id"] == "w:zeta-2019")
    assert row["classification"] == "unknown"
    shown = cli_json(notes, "island", "show", "pi", "--json")
    titles = {c["id"]: c["title"] for c in shown["cards"]}
    assert titles["w:zeta-2019"] == "Unknown level work"
    check = cli_json(notes, "check", "--json")
    assert any("zeta-2019" in line for line in check["errors"])
    cookie = login(server)
    card = api_json(server, cookie, "/api/card/w%3Azeta-2019")
    assert card["classification"] == "unknown"
    digest = hashlib.sha256(ZETA).hexdigest()
    response, body = fetch(server, f"/files/{digest}", cookie)
    assert response.status == 200
    assert body == ZETA


def test_vanished_copy_is_fetched_again(
    server: GuiServer, tmp_path: Path
) -> None:
    """Finding 2: a cached path that is gone is looked up again."""
    cookie = login(server)
    response, _ = fetch(server, f"/files/{pdf_digest()}", cookie)
    assert response.status == 200
    server.data._copies[pdf_digest()] = tmp_path / "evicted"
    response, body = fetch(server, f"/files/{pdf_digest()}", cookie)
    assert response.status == 200
    assert body == PDF
    assert server.data._copies[pdf_digest()].is_file()


def test_parallel_file_requests(server: GuiServer) -> None:
    """Finding 2: threads share the copy memo under its lock."""
    cookie = login(server)
    results: list[bytes] = []

    def get() -> None:
        results.append(fetch(server, f"/files/{pdf_digest()}", cookie)[1])

    threads = [threading.Thread(target=get) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert results == [PDF] * 8


class BrokenHandle(io.BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        del size
        raise OSError(errno.EIO, "Input/output error", "/secret/place/blob")


class BrokenPath:
    def open(self, mode: str) -> BrokenHandle:
        del mode
        return BrokenHandle()


def test_read_error_mid_stream_cuts_the_connection(
    server: GuiServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Finding 3: an OS error while sending ends the response early."""
    ref = FileRef(
        "0" * 64, cast(Path, BrokenPath()), 100, "application/pdf", "w:x"
    )
    monkeypatch.setattr(server.data, "file", lambda digest: ref)
    cookie = login(server)
    response, body = fetch(server, "/files/" + "0" * 64, cookie)
    assert response.status == 200
    assert len(body) < 100
    err = capsys.readouterr().err
    assert "WARNING: Stored file 'sha256:" in err
    assert "/secret/place" not in err


@pytest.mark.parametrize(
    ("header", "status"),
    [
        ("bytes=999999999999999999-", 416),
        ("bytes=" + "9" * 40 + "-", 200),
        ("bytes=0-" + "9" * 40, 200),
    ],
)
def test_oversize_or_non_ascii_range(
    server: GuiServer, header: str, status: int
) -> None:
    """Finding 4: odd values give 416 or the whole file, never 500."""
    cookie = login(server)
    response, body = fetch(
        server, f"/files/{pdf_digest()}", cookie, Range=header
    )
    assert response.status == status
    if status == 200:
        assert body == PDF


def test_server_error_hides_details(
    server: GuiServer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Finding 5: a 500 body is generic; the details go to stderr."""

    def fail(code: str | None) -> dict[str, Any]:
        del code
        raise OSError(errno.ENOENT, "No such file", "/secret/place/notes")

    monkeypatch.setattr(server.data, "inventory", fail)
    token = server.session.token
    cookie = login(server)
    response, body = fetch(server, "/api/inventory", cookie)
    assert response.status == 500
    assert body.decode() == SERVER_ERROR
    err = capsys.readouterr().err
    assert "WARNING: GUI request '/api/inventory' failed" in err
    assert token not in err


def test_idle_connection_times_out(
    server: GuiServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 6: a client that sends nothing is cut off."""
    assert GuiHandler.timeout == 30
    monkeypatch.setattr(GuiHandler, "timeout", 0.5)
    with socket.create_connection(("127.0.0.1", server.port)) as client:
        client.settimeout(5)
        assert client.recv(1) == b""


@pytest.mark.parametrize(
    "path",
    [
        "/api/island/..%2Fsources",
        "/api/island/a%2Fb",
        "/api/island/a/b",
        "/api/island/..",
        "/api/island/%2e%2e",
        "/api/inventory?island=..%2Fx",
        "/api/queue?island=a%2Fb",
    ],
)
def test_island_code_is_checked_before_any_path(
    server: GuiServer, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Finding 7: a code that is not a short code never reaches a path."""
    opened: list[str] = []
    load = gui_data.IslandRepository.load

    def spy(self: gui_data.IslandRepository, code: str) -> Any:  # noqa: ANN401
        opened.append(code)
        return load(self, code)

    monkeypatch.setattr(gui_data.IslandRepository, "load", spy)
    cookie = login(server)
    response, _ = fetch(server, path, cookie)
    assert response.status == 404
    assert opened == []


@pytest.mark.parametrize("media_type", ["application/pdf", "text/html"])
def test_content_disposition_is_safe(
    server: GuiServer, monkeypatch: pytest.MonkeyPatch, media_type: str
) -> None:
    """Finding 8: a hostile card ID never reaches the header."""
    real = server.data.file(pdf_digest())
    assert real is not None
    hostile = dataclasses.replace(
        real, card='w:x"\r\nSet-Cookie: a=b', media_type=media_type
    )
    monkeypatch.setattr(server.data, "file", lambda digest: hostile)
    cookie = login(server)
    response, _ = fetch(server, f"/files/{pdf_digest()}", cookie)
    disposition = response.headers["Content-Disposition"]
    assert pdf_digest() in disposition
    assert "Set-Cookie" not in response.headers
    assert not re.search(r'[\r\n]|x"', disposition)


# Issue #161 (land in the 3D scene): the scene input and its labels run in
# node without WebGL. The scene.js file itself needs a browser.

needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

SCENE_INPUT = STATIC / "scene_input.js"


def run_node(body: str, payload: Any) -> Any:  # noqa: ANN401
    """Run ``body`` as a module that imports scene_input.js; return its JSON."""
    script = (
        f"import * as m from {json.dumps(SCENE_INPUT.as_uri())};\n"
        "import { readFileSync } from 'node:fs';\n"
        "const data = JSON.parse(readFileSync(0, 'utf8'));\n"
        f"const out = await (async () => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    done = subprocess.run(  # noqa: S603
        [
            cast("str", shutil.which("node")),
            "--input-type=module",
            "-e",
            script,
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


def land_doc(count: int, title_marker: str = "") -> dict[str, Any]:
    """A land document of ``count`` houses on a spiral, with fake data."""
    states = ["stored", "empty", "queued", "warning"]
    houses = []
    for n in range(count):
        angle = n * 0.7
        radius = 6 + n * 0.05
        houses.append(
            {
                "id": f"w:card-{n}",
                "topic": n % 12 if n % 5 else None,
                "x": radius * 0.9 * (n % 7 + 1) / 7 + 0.123456789 * n,
                "z": radius * (n % 3 - 1) + 0.987654321,
                "angle": angle,
                "level": "personal",
                "state": states[n % 4],
                "missing": False,
                "files": 1,
                "stored": 1,
                "queue": None,
                "warnings": 0,
                "citing_notes": n % 9,
                "rooms": [
                    {"id": f"v:card-{n}@a", "state": "stored", "reason": None}
                ],
                "order": n,
            }
        )
    topics = [
        {"id": f"topic-{k}{title_marker}", "parent": None if k < 3 else k % 3}
        for k in range(12)
    ]
    roads = [
        {
            "topic": k,
            "parent": None,
            "points": [[0.0, 0.0], [3.0 + k, 1.5], [6.0 + k, -2.25]],
        }
        for k in range(12)
    ]
    return {
        "schema": 2,
        "kind": "land",
        "workspace": "solo",
        "max_level": "personal",
        "level": "personal",
        "sizes": {"cell": 2.0, "house": 1.2, "road": 1.0, "town_hall": 2.0},
        "radius": 80.0,
        "ring_road": 5.0,
        "topics": topics,
        "roads": roads,
        "houses": houses,
    }


@needs_node
def test_land_scene_input_keeps_positions_exact() -> None:
    doc = land_doc(40)
    out = run_node(
        """
        const input = m.landInput(data);
        return {
          houses: input.houses.map((g) => ({
            state: g.state, ids: g.ids,
            x: Array.from(g.x), z: Array.from(g.z), angle: Array.from(g.angle),
          })),
          count: input.houseCount, radius: input.radius, ring: input.ringRoad,
        };
        """,
        doc,
    )
    by_id = {h["id"]: h for h in doc["houses"]}
    seen = 0
    for group in out["houses"]:
        for i, house_id in enumerate(group["ids"]):
            house = by_id[house_id]
            assert house["state"] == group["state"]
            assert (house["x"], house["z"], house["angle"]) == (
                group["x"][i],
                group["z"][i],
                group["angle"][i],
            )
            seen += 1
    assert seen == out["count"] == 40
    assert (out["radius"], out["ring"]) == (80, 5)


@needs_node
def test_scene_input_districts_roads_and_ring() -> None:
    doc = land_doc(30)
    out = run_node(
        """
        const input = m.landInput(data);
        return {
          roadVertices: input.roads.length / 2,
          labels: input.labels,
          ring: input.ringRoad,
        };
        """,
        doc,
    )
    # Two triangles of three vertices per road segment, all in one buffer.
    assert out["roadVertices"] == 12 * 2 * 6
    assert [label["text"] for label in out["labels"]] == [
        topic["id"] for topic in doc["topics"]
    ]
    last = doc["roads"][4]["points"][-1]
    assert (out["labels"][4]["x"], out["labels"][4]["z"]) == tuple(last)
    assert out["ring"] == doc["ring_road"]


@needs_node
def test_old_layout_data_has_no_land_input() -> None:
    old = {"schema": 1, "islands": [], "bridges": []}
    out = run_node("return [m.landInput(data), m.isLand(data)];", old)
    assert out == [None, False]


@needs_node
def test_scene_input_is_deterministic() -> None:
    doc = land_doc(60)
    body = (
        "const i = m.landInput(data);"
        "return [i.houses.map((g) => [g.state, g.ids, Array.from(g.x)]),"
        " Array.from(i.roads), Array.from(i.marks)];"
    )
    assert run_node(body, doc) == run_node(body, doc)


@needs_node
def test_scene_labels_are_text() -> None:
    evil = "<script>alert(1)</script>"
    doc = land_doc(3)
    doc["topics"][0]["id"] = evil
    out = run_node(
        """
        const touched = [];
        const create = (tag) => new Proxy({ tag, children: [] }, {
          set(target, key, value) {
            touched.push(String(key));
            target[key] = value;
            return true;
          },
        });
        const nodes = m.labelNodes(m.landInput(data).labels, create);
        return {
          touched: [...new Set(touched)].sort(),
          texts: nodes.map((n) => n.textContent),
          tags: nodes.map((n) => n.tag),
        };
        """,
        doc,
    )
    assert out["texts"][0] == evil
    assert set(out["tags"]) == {"span"}
    assert "innerHTML" not in out["touched"]
    assert "outerHTML" not in out["touched"]
    assert "textContent" in out["touched"]
    for name in ("scene.js", "scene_input.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", text)


@needs_node
def test_large_workspace_scene_input_is_bounded() -> None:
    doc = land_doc(1000)
    out = run_node(
        """
        const t0 = performance.now();
        const input = m.landInput(data);
        const ms = performance.now() - t0;
        return { ms, groups: input.houses.length,
                 total: input.houses.reduce((n, g) => n + g.count, 0),
                 labels: input.labels.length,
                 roadBuffers: input.roads instanceof Float64Array ? 1 : 0 };
        """,
        doc,
    )
    # One instanced mesh per state, one road buffer, no work per house beyond
    # filling the arrays.
    assert out["groups"] <= 4
    assert out["total"] == 1000
    assert out["roadBuffers"] == 1
    assert out["labels"] <= 200
    assert out["ms"] < 1000


def test_scene_draws_houses_as_instanced_meshes() -> None:
    text = (STATIC / "scene.js").read_text(encoding="utf-8")
    assert "landInput" in text
    assert "InstancedMesh" in text


@needs_node
def test_house_click_opens_the_card() -> None:
    """The real click path asks for the card and draws it with text nodes."""
    doc = land_doc(3)
    evil = "<img src=x onerror=alert(1)>"
    card = {
        "id": "w:card-1",
        "title": evil,
        "authors": ["A. Author"],
        "year": 2024,
        "status": "stored",
        "classification": "personal",
        "tlp": "clear",
        "manual_reason": None,
        "versions": [],
        "cited_by": [
            {
                "note": "notes/a.md",
                "line": 3,
                "id": "w:card-1",
                "first_page": 2,
                "last_page": 2,
            }
        ],
    }
    click = json.dumps((STATIC / "land_click.js").as_uri())
    script = f"""
    globalThis.Node = class {{}};
    class Page extends Node {{
      constructor(tag) {{
        super();
        this.tag = tag; this.children = []; this.attrs = {{}}; this._text = '';
      }}
      set textContent(v) {{ this._text = String(v); this.children = []; }}
      get textContent() {{ return this._text; }}
      set innerHTML(v) {{ throw new Error('innerHTML used'); }}
      append(...kids) {{ this.children.push(...kids); }}
      replaceChildren(...kids) {{ this.children = kids; }}
      setAttribute(k, v) {{ this.attrs[k] = v; }}
      addEventListener() {{}}
    }}
    const page = (tag) => new Page(tag);
    const pane = page('div');
    globalThis.document = {{
      createElement: page,
      getElementById: () => pane,
    }};
    const seen = [];
    const flown = [];
    const {{ selectLandHouse }} = await import({click});
    await selectLandHouse(data.land.houses[1].id, {{
      land: data.land,
      scene: {{ showLandHouse: (id) => flown.push(id) }},
      fetchJson: async (url) => {{
        seen.push(url);
        return {{ ok: true, status: 200, json: async () => data.card }};
      }},
    }});
    const texts = [];
    const walk = (n) => {{
      if (typeof n === 'string') {{ texts.push(n); return; }}
      if (n._text) texts.push(n._text);
      n.children.forEach(walk);
    }};
    walk(pane);
    return {{ seen, flown, texts }};
    """
    out = run_node(
        script.replace("return {", "return {", 1), {"land": doc, "card": card}
    )
    assert out["seen"] == ["/api/card/w%3Acard-1"]
    assert out["flown"] == ["w:card-1"]
    assert evil in out["texts"]
    assert "A. Author" in " ".join(out["texts"])


# #153: island reports, revisions, and claims (read only).

XSS = "<script>alert(1)</script>"
REPORT_ISLAND = ISLAND | {
    "title": "Report island",
    "sources": ["w:alpha-2024", "w:beta-2023"],
    "as_of": "2026-12-20",
    "builds-on": ["jb"],
    "claims": [
        {
            "id": "c1",
            "text": f"Retrieved text carries {XSS} commands.",
            "status": "supported",
            "evidence": [
                {"id": "v:alpha-2024@published", "page": 2, "stance": "for"}
            ],
        },
        {"id": "c2", "text": "Filters are enough.", "status": "contested"},
    ],
    "revisions": [
        {
            "date": "2026-12-10",
            "added": [{"id": "v:alpha-2024@published", "page": 2}],
            "claims": {"added": ["c1"]},
        },
        {
            "date": "2026-12-20",
            "added": [{"id": "v:beta-2023@published"}],
            "removed": [{"id": "v:alpha-2024@published", "page": 2}],
            "claims": {"added": ["c2"], "withdrawn": ["c0"]},
        },
    ],
}


@pytest.fixture
def report_notes(notes: Path) -> Path:
    write_island(notes, "rp", REPORT_ISLAND)
    return notes


@pytest.fixture
def report_server(
    example_config: Path, report_notes: Path
) -> Iterator[GuiServer]:
    config = load_config(example_config)
    data = GuiData(
        config, config.select_workspace(None), report_notes, lambda line: None
    )
    running = GuiServer(data, port=0)
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    try:
        yield running
    finally:
        running.shutdown()
        running.server_close()
        thread.join(timeout=5)


HARNESS = """
class FakeNode {
  constructor(tag) {
    this.tag = tag; this.attrs = {}; this.children = []; this.listeners = {};
    this.text = '';
  }
  set className(v) { this.attrs.class = v; }
  set textContent(v) { this.text = String(v); this.children = []; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(k, f) { this.listeners[k] = f; }
  append(...items) {
    for (const i of items) {
      this.children.push(typeof i === 'string' ? { textNode: i } : i);
    }
  }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  get value() { return this._value ?? this.attrs.value ?? ''; }
  set value(v) { this._value = String(v); }
}
globalThis.Node = FakeNode;
globalThis.document = { createElement: (tag) => new FakeNode(tag) };
const dump = (n) => n.textNode !== undefined
  ? { text: n.textNode }
  : { tag: n.tag, attrs: n.attrs, text: n.text,
      children: n.children.map(dump) };
globalThis.dump = dump;
globalThis.FakeNode = FakeNode;
"""


def run_js(body: str) -> Any:  # noqa: ANN401
    """Run ``body`` in node against the static modules and parse its JSON."""
    panels = json.dumps((STATIC / "panels.js").as_uri())
    reports = json.dumps((STATIC / "reports.js").as_uri())
    edit = json.dumps((STATIC / "edit.js").as_uri())
    script = (
        HARNESS
        + f"const panels = await import({panels});\n"
        + f"const reports = await import({reports});\n"
        + f"const edit = await import({edit});\n"
        + body
    )
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    done = subprocess.run(  # noqa: S603
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


COOKIES: dict[GuiServer, str] = {}


def session_cookie(server: GuiServer) -> str:
    """Log in once per server: the token works once."""
    if server not in COOKIES:
        COOKIES[server] = login(server)
    return COOKIES[server]


def island_view(server: GuiServer, code: str) -> dict[str, Any]:
    return api_json(server, session_cookie(server), f"/api/island/{code}")


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def all_text(node: dict[str, Any]) -> str:
    return " ".join(
        n.get("text", "") for n in walk(node) if n.get("text") is not None
    )


def render(view: dict[str, Any], tab: str, extra: str = "{}") -> dict[str, Any]:
    """Draw the town hall of ``view`` on ``tab`` and return the tree."""
    return run_js(
        f"""
        const panel = new FakeNode('section');
        panels.renderTownHall(panel, Object.assign({{
          view: {json.dumps(view)}, houses: new Map(), queue: null,
          inventory: null, check: null, tab: {json.dumps(tab)}, house: null,
          filter: '', stateFilter: '', replay: null, replayLayout: undefined,
          knownIslands: new Set(['jb']), onTab() {{}}, onReplay() {{}},
          onSelectHouse() {{}}, onSelectIsland() {{}},
        }}, {extra}));
        console.log(JSON.stringify(dump(panel)));
        """
    )


def tab_labels(tree: dict[str, Any]) -> list[str]:
    bar = next(
        n for n in walk(tree) if n.get("attrs", {}).get("role") == "tablist"
    )
    return [c["text"] for c in bar["children"]]


def test_report_api_equals_cli_json(
    report_server: GuiServer, report_notes: Path
) -> None:
    cookie = session_cookie(report_server)
    for path, argv in [
        ("/api/island/rp", ["island", "show", "rp", "--json"]),
        ("/api/islands", ["island", "list", "--all", "--json"]),
        ("/api/layout", ["layout", "--all"]),
        ("/api/check", ["check", "--json"]),
    ]:
        gui = api_json(report_server, cookie, path)
        cli = cli_json(report_notes, *argv)
        assert_same_fields(gui, cli, path)
    island = api_json(report_server, cookie, "/api/island/rp")["island"]
    assert island["as_of"] == "2026-12-20"
    assert island["builds_on"] == ["jb"]
    assert [c["id"] for c in island["claims"]] == ["c1", "c2"]
    assert [r["date"] for r in island["revisions"]] == [
        "2026-12-10",
        "2026-12-20",
    ]


def test_header_shows_as_of_status_and_clickable_builds_on(
    report_server: GuiServer,
) -> None:
    view = island_view(report_server, "rp")
    tree = render(
        view,
        "sources",
        "{ onSelectIsland: (c) => { globalThis.picked = c; } }",
    )
    text = all_text(tree)
    assert "2026-12-20" in text
    assert "進行中" in text
    button = next(
        n
        for n in walk(tree)
        if n.get("attrs", {}).get("data-builds-on") == "jb"
    )
    assert button["text"] == "jb"
    assert "disabled" not in button["attrs"]


def test_missing_builds_on_island_is_not_clickable(
    report_server: GuiServer,
) -> None:
    view = island_view(report_server, "rp")
    tree = render(view, "sources", "{ knownIslands: new Set() }")
    button = next(
        n
        for n in walk(tree)
        if n.get("attrs", {}).get("data-builds-on") == "jb"
    )
    assert "disabled" in button["attrs"]


def test_revisions_tab_lists_changes_and_claim_ids(
    report_server: GuiServer,
) -> None:
    view = island_view(report_server, "rp")
    tree = render(view, "revisions")
    assert tab_labels(tree) == [
        "來源",
        "筆記",
        "佇列",
        "引用",
        "進度",
        "修訂",
        "主張",
    ]
    text = all_text(tree)
    assert text.index("2026-12-10") < text.rindex("2026-12-20")
    assert "v:alpha-2024@published p.2" in text
    assert "v:beta-2023@published" in text
    assert "新增 c1" in text
    assert "新增 c2 · 撤回 c0" in text
    pressed = [
        n
        for n in walk(tree)
        if n.get("attrs", {}).get("data-revision") is not None
    ]
    assert [n["attrs"]["data-revision"] for n in pressed] == [
        "2026-12-10",
        "2026-12-20",
    ]


def test_revision_replay_shows_evidence_of_that_revision(
    report_server: GuiServer,
) -> None:
    view = island_view(report_server, "rp")
    first = render(view, "revisions", "{ replay: '2026-12-10' }")
    box = next(n for n in walk(first) if n.get("attrs", {}).get("data-replay"))
    assert "v:alpha-2024@published p.2" in all_text(box)
    assert "v:beta-2023" not in all_text(box)
    second = render(view, "revisions", "{ replay: '2026-12-20' }")
    box = next(n for n in walk(second) if n.get("attrs", {}).get("data-replay"))
    assert "v:beta-2023@published" in all_text(box)
    assert "v:alpha-2024" not in all_text(box)


def test_revision_replay_falls_back_without_layout_as_of(
    report_server: GuiServer,
) -> None:
    cookie = session_cookie(report_server)
    response, _ = get_body(
        report_server, "/api/layout?as_of=rp%402026-12-10", cookie
    )
    assert response.status == 404
    view = island_view(report_server, "rp")
    tree = render(
        view, "revisions", "{ replay: '2026-12-10', replayLayout: null }"
    )
    assert "還不能用" in all_text(tree)


def test_claims_tab_lists_status_and_evidence_links(
    report_server: GuiServer,
) -> None:
    view = island_view(report_server, "rp")
    tree = render(
        view,
        "claims",
        "{ onSelectHouse: (id) => { globalThis.opened = id; } }",
    )
    text = all_text(tree)
    assert "c1 · 有支持" in text
    assert "c2 · 有爭議" in text
    link = next(
        n
        for n in walk(tree)
        if n.get("tag") == "a" and n["attrs"]["href"].startswith("/cite?")
    )
    assert (
        link["attrs"]["href"] == "/cite?ref=v%3Aalpha-2024%40published&page=2"
    )
    button = next(
        n
        for n in walk(tree)
        if n.get("attrs", {}).get("data-evidence") == "v:alpha-2024@published"
    )
    assert "p.2" in button["text"]


def test_claim_evidence_opens_the_card_in_the_right_column(
    report_server: GuiServer,
) -> None:
    view = island_view(report_server, "rp")
    opened = run_js(
        f"""
        const panel = new FakeNode('section');
        let opened = null;
        panels.renderTownHall(panel, {{
          view: {json.dumps(view)}, houses: new Map(), tab: 'claims',
          knownIslands: new Set(), onSelectHouse: (id) => {{ opened = id; }},
          onTab() {{}}, onReplay() {{}}, onSelectIsland() {{}},
        }});
        const stack = [panel];
        while (stack.length) {{
          const n = stack.pop();
          if (n.attrs?.['data-evidence']) {{ n.listeners.click(); break; }}
          stack.push(...(n.children ?? []).filter((c) => c.tag));
        }}
        console.log(JSON.stringify(opened));
        """
    )
    assert opened == "w:alpha-2024"
    card = api_json(
        report_server, session_cookie(report_server), "/api/card/w:alpha-2024"
    )
    assert card["versions"][0]["id"] == "v:alpha-2024@published"


def test_claims_are_rendered_as_text(report_server: GuiServer) -> None:
    view = island_view(report_server, "rp")
    assert XSS in view["island"]["claims"][0]["text"]
    for tab in ("claims", "revisions", "sources"):
        tree = render(view, tab)
        nodes = list(walk(tree))
        assert not any(n.get("tag") in {"script", "img"} for n in nodes)
        assert not any(
            key.lower().startswith("on")
            for n in nodes
            for key in n.get("attrs", {})
        )
    claims = render(view, "claims")
    assert XSS in all_text(claims)
    for path in STATIC.glob("*.js"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(
            r"\.innerHTML|\.outerHTML|insertAdjacentHTML|document\.write",
            source,
        ), path


def test_old_island_still_renders(report_server: GuiServer) -> None:
    for code in ("pi", "jb", "old"):
        view = island_view(report_server, code)
        assert view["island"]["claims"] == []
        assert view["island"]["revisions"] == []
        assert view["island"]["as_of"] is None
        # A tab picked on a report island falls back to the first tab.
        for tab in ("sources", "revisions", "claims"):
            tree = render(view, tab)
            assert tab_labels(tree) == ["來源", "筆記", "佇列", "引用", "進度"]
            assert "報告時間點" not in all_text(tree)
            assert not any(
                n.get("attrs", {}).get("data-builds-on") for n in walk(tree)
            )


def test_report_front_end_adds_no_dependency(report_server: GuiServer) -> None:
    cookie = session_cookie(report_server)
    response, body = get_body(report_server, "/static/reports.js", cookie)
    assert response.status == 200
    assert b"import { el } from './panels.js'" in body
    assert not re.search(rb"https?://", body)


# Issue #154: several workspaces and a topic tree in the GUI.

TEAM_TOPICS = (
    "topics:\n"
    "  - id: attacks\n    name: Attacks\n"
    "  - id: defenses\n    name: Defenses\n"
    "assign:\n  w:team-one-2024: [attacks]\n"
)
ME_TOPICS = (
    "uses: team\n"
    "topics:\n  - id: mine\n    name: Mine\n"
    "assign:\n  w:me-one-2024: [attacks]\n  w:me-two-2023: [mine]\n"
)
POLICY = (
    '\n[policy.me.allow]\nread_manifest_from = ["team"]\n'
    '\n[policy.team.allow]\nsend_manifest_to = ["me"]\n'
)


def mount_toml(root: Path, *, allowed: bool, extra: str = "") -> Path:
    """Write a configuration that mounts 'me' and 'team'."""
    path = root / "mount.toml"
    path.write_text(
        'default_workspaces = ["me", "team"]\n'
        f"[workspaces.me]\nclassification = {list(LEVELS)!r}\n"
        f'path = "{root / "me"}"\n'
        f"[workspaces.team]\nclassification = {list(LEVELS)!r}\n"
        f'path = "{root / "team"}"\n' + (POLICY if allowed else "") + extra,
        encoding="utf-8",
    )
    return path


def mount_notes(root: Path) -> None:
    for name, topics, cards in (
        ("me", ME_TOPICS, ("me-one-2024", "me-two-2023")),
        ("team", TEAM_TOPICS, ("team-one-2024",)),
    ):
        folder = root / name
        folder.mkdir()
        for short in cards:
            CardRepository(folder).save(make_card(short, short.title()))
        write(folder, "topics.yaml", topics)
    write_island(root / "me", "pi", ISLAND | {"sources": ["w:me-one-2024"]})


@pytest.fixture
def mounted_servers(
    tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[bool], GuiServer]]:
    """Start a server over 'me' and 'team'; the flag sets the policy."""
    del isolated_home
    mount_notes(tmp_path)
    running: list[GuiServer] = []

    def start(allowed: bool) -> GuiServer:
        path = mount_toml(tmp_path, allowed=allowed)
        monkeypatch.setenv(CONFIG_ENV, str(path))
        config = load_config(path)
        me, team = config.select_workspaces(None)
        data = [
            GuiData(config, me, tmp_path / "me", lambda line: None),
            GuiData(config, team, tmp_path / "team", lambda line: None),
        ]
        server = GuiServer(data[0], port=0, others=data[1:])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return server

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def test_mounted_workspaces_are_labelled(
    mounted_servers: Callable[[bool], GuiServer],
) -> None:
    server = mounted_servers(True)
    cookie = login(server)
    doc = api_json(server, cookie, "/api/workspaces")
    assert [w["name"] for w in doc["mounted"]] == ["me", "team"]
    assert all("path" not in w for w in doc["mounted"])
    assert api_json(server, cookie, "/api/islands")["workspace"] == "me"
    team = api_json(server, cookie, "/api/islands?workspace=team")
    assert team["workspace"] == "team"
    assert team["islands"] == []
    response, _ = get_body(server, "/api/islands?workspace=nope", cookie)
    assert response.status == 404


def test_switch_tree_reorders_the_land(
    mounted_servers: Callable[[bool], GuiServer], tmp_path: Path
) -> None:
    server = mounted_servers(True)
    cookie = login(server)
    own = api_json(server, cookie, "/api/land?tree=team")
    shared = api_json(server, cookie, "/api/land?tree=me")
    assert own["workspace"] == "team"
    assert shared["workspace"] == "me"
    assert own != shared
    topics = {t["id"] for t in shared["topics"]}
    assert {"attacks", "defenses", "mine"} <= topics
    cli = cli_json(tmp_path / "team", "--workspace", "team", "layout", "--land")
    assert_same_fields(own, cli)
    again = api_json(server, cookie, "/api/land?tree=team")
    assert json.dumps(again, sort_keys=True) == json.dumps(own, sort_keys=True)


def test_mount_denied_by_policy(
    mounted_servers: Callable[[bool], GuiServer],
) -> None:
    server = mounted_servers(False)
    cookie = login(server)
    doc = api_json(server, cookie, "/api/workspaces")
    options = {t["id"]: t for t in doc["trees"]}
    assert options["team"]["allowed"] is True
    assert options["me"]["allowed"] is False
    assert "'team'" in options["me"]["reason"]
    response, body = get_body(server, "/api/land?tree=me", cookie)
    assert response.status == 403
    assert json.loads(body)["error"] == options["me"]["reason"]
    # The default tree is never a denied one.
    assert doc["active_tree"]["id"] == "team"


def test_mount_policy_needs_both_sides(
    mounted_servers: Callable[[bool], GuiServer],
) -> None:
    server = mounted_servers(True)
    config = server.data.config
    assert config.allows_manifest_read("me", "team")
    cookie = login(server)
    options = api_json(server, cookie, "/api/workspaces")["trees"]
    assert all(t["allowed"] for t in options)


def test_mount_policy_one_side_is_not_enough(
    tmp_path: Path, mounted_servers: Callable[[bool], GuiServer]
) -> None:
    server = mounted_servers(False)
    path = tmp_path / "mount.toml"
    path.write_text(
        path.read_text(encoding="utf-8")
        + '\n[policy.me.allow]\nread_manifest_from = ["team"]\n',
        encoding="utf-8",
    )
    config = load_config(path)
    assert not config.allows_manifest_read("me", "team")
    cookie = login(server)
    response, _ = get_body(server, "/api/land?tree=me", cookie)
    assert response.status == 403


def test_active_tree_is_reported(
    mounted_servers: Callable[[bool], GuiServer],
) -> None:
    server = mounted_servers(True)
    cookie = login(server)
    doc = api_json(server, cookie, "/api/workspaces")
    active = doc["active_tree"]
    assert (active["id"], active["uses"]) == ("me", "team")
    assert active["name"] == "me + team"
    picked = api_json(server, cookie, "/api/workspaces?tree=team")
    assert picked["active_tree"]["id"] == "team"
    assert picked["active_tree"]["name"] == "team"
    missing, _ = get_body(server, "/api/workspaces?tree=nope", cookie)
    assert missing.status == 404


def test_write_target_must_be_chosen(
    mounted_servers: Callable[[bool], GuiServer],
) -> None:
    server = mounted_servers(True)
    cookie = login(server)
    none = api_json(server, cookie, "/api/workspaces")["write"]
    assert none["target"] is None
    assert none["writable"] is False
    assert "one of them" in none["reason"]
    chosen = api_json(server, cookie, "/api/workspaces?write=team")["write"]
    assert chosen == {"target": "team", "writable": True, "reason": None}
    unknown = api_json(server, cookie, "/api/workspaces?write=nope")["write"]
    assert unknown["writable"] is False


def test_single_workspace_is_its_own_write_target(server: GuiServer) -> None:
    cookie = login(server)
    doc = api_json(server, cookie, "/api/workspaces")
    assert doc["write"] == {"target": "solo", "writable": True, "reason": None}
    assert [t["id"] for t in doc["trees"]] == []
    assert doc["active_tree"] is None


def test_gui_command_mounts_repeated_workspaces(
    mounted_servers: Callable[[bool], GuiServer],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del mounted_servers  # only for the notes folders and the home
    path = mount_toml(tmp_path, allowed=True)
    seen: list[list[str]] = []

    def serve(self: GuiServer, poll_interval: float = 0.5) -> None:
        del poll_interval
        seen.append([d.workspace.name for d in self.mounted])
        raise KeyboardInterrupt

    monkeypatch.setattr(GuiServer, "serve_forever", serve)
    monkeypatch.setattr(gui_command.webbrowser, "open", lambda url: True)
    for argv in (
        ["--config", str(path), "gui", "--no-browser"],
        [
            "--config",
            str(path),
            "--workspace",
            "team",
            "--workspace",
            "me",
            "gui",
            "--no-browser",
        ],
    ):
        out, err = io.StringIO(), io.StringIO()
        assert main(argv, stdout=out, stderr=err) == 0, err.getvalue()
        assert out.getvalue().splitlines()[0].startswith("workspaces: ")
    assert seen == [["me", "team"], ["team", "me"]]


def test_front_end_shows_mounts_as_text() -> None:
    source = (STATIC / "workspaces.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="mounts"' in index


# Issue #162 (floating islands in the 3D scene): the sky input runs in node
# without WebGL; scene.js and app.js need a browser, so the wiring is checked
# by reading their text.

SKY_INPUT = STATIC / "sky_input.js"


def run_sky(body: str, payload: Any) -> Any:  # noqa: ANN401
    """Run ``body`` as a module that imports sky_input.js; return its JSON."""
    script = (
        f"import * as m from {json.dumps(SKY_INPUT.as_uri())};\n"
        "import { readFileSync } from 'node:fs';\n"
        "const data = JSON.parse(readFileSync(0, 'utf8'));\n"
        f"const out = await (async () => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    done = subprocess.run(  # noqa: S603
        [
            cast("str", shutil.which("node")),
            "--input-type=module",
            "-e",
            script,
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


def sky_doc(count: int, links: int = 3, label: str = "") -> dict[str, Any]:
    """A sky document of ``count`` islands over ``land_doc``, fake data."""
    islands = []
    for n in range(count):
        islands.append(
            {
                "code": f"isle-{n}{label}",
                "kind": "once",
                "status": "active",
                "revision": 0,
                "revisions": 0,
                "date": "2026-12-01",
                "anchored": True,
                "center": [float(n), float(-n)],
                "radius": 3.0,
                "height": 4.0 + 3.0 * (n % 2),
                "builds_on": [f"isle-{n - 1}{label}"] if n else [],
                "notes": 0,
                "cards": [
                    {
                        "id": f"w:card-{(n + k) % 40}",
                        "weight": 1,
                        "missing": False,
                    }
                    for k in range(links)
                ]
                + [{"id": "w:gone", "weight": 1, "missing": True}],
            }
        )
    bridges = [
        {
            "newer": f"isle-{n}{label}",
            "older": f"isle-{n - 1}{label}",
            "from": [float(n), float(-n)],
            "to": [float(n - 1), float(1 - n)],
        }
        for n in range(1, count)
    ]
    return {
        "schema": 3,
        "kind": "sky",
        "workspace": "solo",
        "as_of": None,
        "islands": islands,
        "bridges": bridges,
    }


@needs_node
def test_island_scene_maps_islands_links_and_bridges() -> None:
    land = land_doc(40)
    out = run_sky(
        """
        const i = m.skyInput(data.sky, data.land);
        return { islands: i.islands, links: Array.from(i.links),
          count: i.linkCount, bridges: i.bridges.length,
          bridgeList: i.bridgeList,
          cited: i.cited, missing: i.missing };
        """,
        {"sky": sky_doc(3), "land": land},
    )
    assert [i["code"] for i in out["islands"]] == ["isle-0", "isle-1", "isle-2"]
    first = out["islands"][0]
    assert (first["x"], first["y"], first["z"]) == (0.0, 4.0, -0.0)
    assert out["islands"][1]["y"] == 7.0
    # Each island links to each cited house at the position of the land.
    assert out["count"] == 9
    assert len(out["links"]) == 9 * 6
    house = land["houses"][0]
    assert out["links"][3] == pytest.approx(house["x"], rel=1e-6)
    assert out["links"][5] == pytest.approx(house["z"], rel=1e-6)
    assert out["links"][:3] == [0.0, 4.0, -0.0]
    # A missing card does not draw a link; a bridge joins builds-on islands.
    assert out["missing"] == 3
    assert out["bridgeList"] == [
        {"newer": "isle-1", "older": "isle-0"},
        {"newer": "isle-2", "older": "isle-1"},
    ]
    assert out["bridges"] == 2 * 18


@needs_node
def test_island_links_are_one_buffer() -> None:
    out = run_sky(
        """
        const i = m.skyInput(data.sky, data.land);
        return [i.links.constructor.name, i.bridges.constructor.name,
          i.links.length % 6, i.bridges.length % 18];
        """,
        {"sky": sky_doc(5), "land": land_doc(40)},
    )
    assert out == ["Float32Array", "Float32Array", 0, 0]
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    assert scene.count("new THREE.LineSegments(") == 1
    assert "input.links" in scene
    assert "input.bridges" in scene


@needs_node
def test_island_scene_input_is_bounded() -> None:
    out = run_sky(
        """
        const i = m.skyInput(data.sky, data.land);
        return { islands: i.islands.length, links: i.linkCount,
          bridges: i.bridges.length / 18,
          limits: [m.MAX_ISLANDS, m.MAX_LINKS] };
        """,
        {"sky": sky_doc(2000, links=60), "land": land_doc(40)},
    )
    max_islands, max_links = out["limits"]
    assert out["islands"] == max_islands <= 500
    assert out["links"] == max_links <= 20000
    assert out["bridges"] <= max_islands - 1


@needs_node
def test_island_scene_input_is_deterministic_and_old_data_is_none() -> None:
    body = (
        "const i = m.skyInput(data.sky, data.land);"
        "return i && [i.islands, Array.from(i.links), Array.from(i.bridges)];"
    )
    payload = {"sky": sky_doc(8), "land": land_doc(40)}
    assert run_sky(body, payload) == run_sky(body, payload)
    old = {"sky": {"schema": 1, "islands": [], "bridges": []}, "land": None}
    assert run_sky(body, old) is None


@needs_node
def test_overview_faces_away_from_the_islands() -> None:
    # The three islands of the real notes (issue #190): the nearest one stood
    # in front of the land from the old +z camera.
    real = [
        {"x": -12.3, "z": -14.8},
        {"x": -18.4, "z": 4.7},
        {"x": 1.8, "z": 19.4},
    ]
    out = run_sky(
        """
        const behind = (islands, dir) => Math.max(...islands.map((i) => {
          const length = Math.hypot(i.x, i.z);
          return (i.x * dir[0] + i.z * dir[1]) / length;
        }));
        const ring = Array.from({ length: 8 }, (_, n) => {
          const a = (n * Math.PI) / 4;
          return { x: 20 * Math.cos(a), z: 20 * Math.sin(a) };
        });
        return {
          real: m.overviewDirection(data.real),
          realFront: behind(data.real, m.overviewDirection(data.real)),
          oldFront: behind(data.real, [0, 1]),
          none: m.overviewDirection([]),
          missing: m.overviewDirection(undefined),
          centre: m.overviewDirection([{ x: 0, z: 0 }]),
          ring: m.overviewDirection(ring),
          back: m.overviewDirection([{ x: 0, z: -20 }]),
          front: m.overviewDirection([{ x: 0, z: 20 }]),
          again: m.overviewDirection(data.real),
        };
        """,
        {"real": real},
    )
    assert out["oldFront"] > 0.9  # the old camera had an island in front
    assert out["realFront"] < -0.2  # every island is now behind the land
    assert out["real"][0] > 0 > out["real"][1]  # camera at the +x, -z side
    assert out["again"] == out["real"]
    assert (
        out["none"] == out["missing"] == out["centre"] == out["ring"] == [0, 1]
    )
    assert out["back"] == [0, 1]  # an island at the back needs no change
    assert out["front"][1] < 0  # an island at the front moves the camera round


@needs_node
def test_island_labels_are_text() -> None:
    evil = "<script>alert(1)</script>"
    out = run_sky(
        """
        const touched = [];
        const create = (tag) => new Proxy({ tag, children: [] }, {
          set(target, key, value) {
            touched.push(String(key));
            target[key] = value;
            return true;
          },
        });
        const input = m.skyInput(data.sky, data.land);
        input.islands[0].label = data.evil;
        const nodes = m.islandLabelNodes(input.islands, create);
        return {
          touched: [...new Set(touched)].sort(),
          texts: nodes.map((n) => n.textContent),
          tags: nodes.map((n) => n.tag),
        };
        """,
        {"sky": sky_doc(2), "land": land_doc(5), "evil": evil},
    )
    assert out["texts"][0] == evil
    assert set(out["tags"]) == {"span"}
    assert "innerHTML" not in out["touched"]
    assert "textContent" in out["touched"]
    for name in ("scene.js", "sky_input.js", "app.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", text)


def test_island_front_end_adds_no_build_step_or_dependency() -> None:
    for name in ("sky_input.js", "scene.js", "app.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://|require\(", text)
    assert not re.search(
        r"^import .* from '(?!\.|three)",
        (STATIC / "scene.js").read_text(),
        re.M,
    )


def test_island_click_opens_the_report_panel() -> None:
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "handlers.onSelectSkyIsland(skyCode)" in scene
    # The click selects the island with the existing report panel, then flies.
    handler = app.split("onSelectSkyIsland(code) {", 1)[1].split("},", 1)[0]
    assert "selectIsland(code, { fly: false })" in handler
    assert "showSkyIsland(code)" in handler


def test_api_sky_equals_cli_json(
    report_server: GuiServer, report_notes: Path
) -> None:
    cookie = session_cookie(report_server)
    gui = api_json(report_server, cookie, "/api/sky")
    cli = cli_json(report_notes, "layout", "--sky")
    assert_same_fields(gui, cli)
    assert gui["kind"] == "sky"
    assert [i["code"] for i in gui["islands"]] == sorted(
        i["code"] for i in gui["islands"]
    )


def test_api_sky_as_of_equals_cli_json_and_land_is_unchanged(
    report_server: GuiServer, report_notes: Path
) -> None:
    cookie = session_cookie(report_server)
    land_before = api_json(report_server, cookie, "/api/land")
    latest = api_json(report_server, cookie, "/api/sky")
    early = api_json(report_server, cookie, "/api/sky?as_of=rp%402026-12-10")
    cli = cli_json(report_notes, "layout", "--as-of", "rp@2026-12-10")
    assert_same_fields(early, cli)
    assert early["as_of"]["island"] == "rp"
    # The sky replaces the cited cards; the land does not move.
    cards = lambda doc: {  # noqa: E731
        c["id"] for i in doc["islands"] if i["code"] == "rp" for c in i["cards"]
    }
    assert cards(early) != cards(latest)
    assert api_json(report_server, cookie, "/api/land") == land_before


@needs_node
def test_island_replay_marks_cited_houses_and_land_input_is_unchanged(
    report_server: GuiServer,
) -> None:
    cookie = session_cookie(report_server)
    land = api_json(report_server, cookie, "/api/land")
    latest = api_json(report_server, cookie, "/api/sky")
    early = api_json(report_server, cookie, "/api/sky?as_of=rp%402026-12-10")
    for doc in (latest, early):
        doc["islands"] = [i for i in doc["islands"] if i["code"] == "rp"]
    out = run_sky(
        """
        const a = m.skyInput(data.latest, data.land);
        const b = m.skyInput(data.early, data.land);
        return { latest: a.cited, early: b.cited, asOf: b.asOf };
        """,
        {"latest": latest, "early": early, "land": land},
    )
    assert out["latest"] != out["early"]
    assert out["asOf"]["island"] == "rp"
    # Every marked house is a house of the land, at its own place.
    ids = {h["id"] for h in land["houses"]}
    assert set(out["early"]) <= ids
    assert api_json(report_server, cookie, "/api/land") == land


def test_api_sky_unknown_revision_is_not_found(
    report_server: GuiServer,
) -> None:
    cookie = session_cookie(report_server)
    for query in ("nowhere%401", "rp%40nope", "bad"):
        response, _ = get_body(report_server, f"/api/sky?as_of={query}", cookie)
        assert response.status == 404


# #172: smoke plumes from cited houses up to each island. smoke.js runs in
# node without WebGL; scene.js and app.js are checked by reading their text.

SMOKE = STATIC / "smoke.js"


def run_smoke(body: str, payload: Any) -> Any:  # noqa: ANN401
    """Run ``body`` as a module that imports smoke.js; return its JSON."""
    script = (
        f"import * as m from {json.dumps(SMOKE.as_uri())};\n"
        "import { readFileSync } from 'node:fs';\n"
        "const data = JSON.parse(readFileSync(0, 'utf8'));\n"
        f"const out = await (async () => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    done = subprocess.run(  # noqa: S603
        [
            cast("str", shutil.which("node")),
            "--input-type=module",
            "-e",
            script,
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


def weighted_sky() -> dict[str, Any]:
    sky = sky_doc(2, links=0)
    sky["islands"][0]["cards"] = [
        {"id": "w:card-1", "weight": 1, "missing": False},
        {"id": "w:card-2", "weight": 9, "missing": False},
        {"id": "w:gone", "weight": 1, "missing": True},
    ]
    sky["islands"][1]["cards"] = [
        {"id": "w:card-2", "weight": 2, "missing": False}
    ]
    return sky


@needs_node
def test_smoke_rises_from_cited_houses_to_the_island() -> None:
    land = land_doc(40)
    out = run_smoke(
        """
        const s = m.smokeInput(data.sky, data.land);
        return { plumes: s.plumes, count: s.puffCount,
          pos: Array.from(s.positions), plumeOf: Array.from(s.plumeOf) };
        """,
        {"sky": weighted_sky(), "land": land},
    )
    # One plume per cited house of each island; a missing card has none.
    assert [(p["code"], p["id"]) for p in out["plumes"]] == [
        ("isle-0", "w:card-1"),
        ("isle-0", "w:card-2"),
        ("isle-1", "w:card-2"),
    ]
    # More evidence gives a thicker plume (more puffs).
    puffs = [p["puffs"] for p in out["plumes"]]
    assert puffs[1] > puffs[0]
    assert puffs[1] > puffs[2] >= puffs[0]
    assert out["count"] == sum(puffs) == len(out["plumeOf"])
    # Every puff of a plume lies between the house and the island bottom.
    house = next(h for h in land["houses"] if h["id"] == "w:card-1")
    first = out["pos"][:3]
    assert first[1] > 0.5
    last = out["pos"][3 * (puffs[0] - 1) : 3 * puffs[0]]
    assert last[1] < 4.0
    assert abs(last[0] - 0.0) < abs(first[0] - 0.0) + abs(house["x"])


@needs_node
def test_smoke_focus_brightens_island_and_house_plumes() -> None:
    out = run_smoke(
        """
        const s = m.smokeInput(data.sky, data.land);
        const per = (focus) => {
          const strength = Array.from(m.smokeStrength(s, focus));
          return s.plumes.map((_, i) => Array.from(s.plumeOf)
            .map((p, k) => (p === i ? strength[k] : null))
            .filter((v) => v !== null)[0]);
        };
        return { none: per(null), island: per({ island: 'isle-1' }),
          house: per({ house: 'w:card-2' }),
          levels: [m.SMOKE_BRIGHT, m.SMOKE_NORMAL, m.SMOKE_DIM] };
        """,
        {"sky": weighted_sky(), "land": land_doc(40)},
    )
    bright, normal, dim = out["levels"]
    assert dim < normal < bright
    assert out["none"] == pytest.approx([normal] * 3)
    # Island focus: only that island's plume is bright, the rest are faint.
    assert out["island"] == pytest.approx([dim, dim, bright])
    # House focus: the plumes of every island that cites the house.
    assert out["house"] == pytest.approx([dim, bright, bright])


@needs_node
def test_smoke_replay_only_cited_at_that_revision(
    report_server: GuiServer,
) -> None:
    cookie = session_cookie(report_server)
    land = api_json(report_server, cookie, "/api/land")
    latest = api_json(report_server, cookie, "/api/sky")
    early = api_json(report_server, cookie, "/api/sky?as_of=rp%402026-12-10")
    out = run_smoke(
        """
        const ids = (sky) => m.smokeInput(sky, data.land).plumes
          .filter((p) => p.code === 'rp').map((p) => p.id).sort();
        return { latest: ids(data.latest), early: ids(data.early) };
        """,
        {"latest": latest, "early": early, "land": land},
    )

    def cited(doc: dict[str, Any]) -> list[str]:
        placed = {h["id"] for h in land["houses"]}
        return sorted(
            c["id"]
            for i in doc["islands"]
            if i["code"] == "rp"
            for c in i["cards"]
            if not c["missing"] and c["id"] in placed
        )

    # Only the houses cited at that revision smoke; later ones do not.
    assert out["early"] == cited(early)
    assert out["latest"] == cited(latest)
    assert out["early"] != out["latest"]


@needs_node
def test_smoke_input_is_bounded_and_deterministic() -> None:
    body = (
        "const s = m.smokeInput(data.sky, data.land);"
        "return { plumes: s.plumes.length, puffs: s.puffCount,"
        " limits: [m.MAX_PLUMES, m.MAX_PUFFS], pos: Array.from(s.positions) };"
    )
    payload = {"sky": sky_doc(2000, links=60), "land": land_doc(40)}
    out = run_smoke(body, payload)
    max_plumes, max_puffs = out["limits"]
    assert out["plumes"] == max_plumes <= 4000
    assert out["puffs"] <= max_plumes * max_puffs
    assert run_smoke(body, payload) == out
    # No sky, an old document, or no land gives no smoke.
    none = "return m.smokeInput(data.sky, data.land);"
    assert run_smoke(none, {"sky": None, "land": land_doc(3)}) is None
    assert run_smoke(none, {"sky": {"schema": 1}, "land": land_doc(3)}) is None
    assert run_smoke(none, {"sky": sky_doc(2), "land": None}) is None


def test_smoke_input_is_bounded() -> None:
    """R1: the plumes are few buffers, whatever the number of houses."""
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    assert scene.count("new THREE.Points(") == 1
    assert scene.count("smokeInput(") == 1
    smoke = (STATIC / "smoke.js").read_text(encoding="utf-8")
    assert "MAX_PLUMES" in smoke
    assert "new Float32Array(total * 3)" in smoke


def test_smoke_is_decoration_without_html_or_dependency() -> None:
    for name in ("smoke.js", "scene.js", "app.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", text)
        assert not re.search(r"https?://|require\(", text)
    smoke = (STATIC / "smoke.js").read_text(encoding="utf-8")
    assert not re.search(r"^import ", smoke, re.M)
    # The API is not changed: smoke is built from the sky JSON already loaded.
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    assert "smokeInput(doc, land)" in scene
    assert "smokeStrength(smoke, focus)" in scene


def test_smoke_switch_falls_back_to_link_lines() -> None:
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="toggle-smoke"' in page
    assert "關閉煙霧" in page
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    # Smoke on hides the lines; off shows them again (the #162 look).
    assert "lines.visible = !smoking" in scene
    assert "puffs.visible = smoking" in scene
    assert "state.scene?.setSmoke(state.smoke)" in app
    assert (
        "setSmoke(state.smoke)"
        in app.split("async function saved", 1)[1].split("async function", 1)[0]
    )


def test_smoke_selection_sets_the_focus() -> None:
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "setSmokeFocus({ island: code })" in app
    assert "setSmokeFocus({ house: id })" in app
    assert "setSmokeFocus(null)" in app
    readme = (Path(__file__).parent.parent / "README.md").read_text(
        encoding="utf-8"
    )
    assert "手動驗證煙霧" in readme


@needs_node
def test_smoke_follows_the_island_filter() -> None:
    """A filtered island has no smoke: smoke is built from the filtered sky."""
    out = run_labels(
        f"""
        const s = await import({json.dumps(SMOKE.as_uri())});
        const f = m.defaultFilter();
        f.statuses.delete('archived');
        const codes = (sky) => [...new Set(
          s.smokeInput(sky, data.land).plumes.map((p) => p.code))];
        return {{ all: codes(data.sky),
          shown: codes(m.filterSky(data.sky, f, data.land)) }};
        """,
        {"sky": filter_sky(), "land": land_doc(40)},
    )
    assert "isle-1" in out["all"]
    assert out["shown"] == ["isle-0", "isle-2", "isle-3"]
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    # The scene is always given the filtered sky, never the raw one.
    assert "state.scene?.setSky(visibleSky(state.sky))" in app
    assert "smokeInput(doc, land)" in scene


# #156: edit topics, revisions, and claims from the GUI panels.

JS_FIND = """
const kids = (n) => (n.children ?? []).filter((c) => c.tag);
const all = (n) => [n, ...kids(n).flatMap(all)];
const byTag = (n, tag) => all(n).filter((x) => x.tag === tag);
const calls = [];
const tree = {
  topics: [{ id: 'attacks', name: 'Attacks', cards: ['w:a'],
             children: [{ id: 'injection', name: 'Injection', cards: [],
                          children: [] }] }],
  unclassified: [],
};
const sink = (extra = {}) => Object.assign({
  canWrite: true,
  async write(endpoint, body) {
    calls.push([endpoint, body]);
    return { files: ['topics.yaml'] };
  },
  async onSaved(doc) { calls.push(['saved', doc.files]); },
}, extra);
const submit = async (form) => {
  await form.listeners.submit({ preventDefault() {} });
};
const isResult = (d) => d.attrs.class === 'save-result';
const set = (form, name, value) => {
  byTag(form, 'select').concat(byTag(form, 'input'), byTag(form, 'textarea'))
    .find((x) => x.attrs.name === name).value = value;
};
"""


def js(body: str) -> Any:  # noqa: ANN401
    return run_js(JS_FIND + body)


def test_card_topic_dropdown_and_new_subtopic() -> None:
    result = js(
        """
        const box = edit.topicForms(sink(), tree, 'w:a');
        const forms = byTag(box, 'form');
        const select = byTag(forms[0], 'select')[0];
        const options = byTag(select, 'option').map((o) => o.attrs.value);
        const current = select.value;
        set(forms[0], 'topic', 'injection');
        await submit(forms[0]);
        set(forms[1], 'parent', 'attacks');
        set(forms[1], 'id', 'jb');
        set(forms[1], 'name', 'Jailbreak');
        await submit(forms[1]);
        console.log(JSON.stringify({ options, current, calls }));
        """
    )
    assert result["options"] == ["", "attacks", "injection"]
    assert result["current"] == "attacks"
    assert result["calls"][0] == [
        "topic-assign",
        {"card": "w:a", "topics": ["injection"]},
    ]
    assert result["calls"][2] == [
        "topic-add",
        {"parent": "attacks", "id": "jb", "name": "Jailbreak"},
    ]
    assert ["saved", ["topics.yaml"]] in result["calls"]


def test_revision_form_sends_evidence() -> None:
    result = js(
        """
        const form = edit.reviseForm(sink(), 'jb');
        const a = 'v:alpha-2024@published#2';
        set(form, 'add', a + '\\n\\n v:beta-2023@published ');
        set(form, 'remove', '');
        await submit(form);
        const date = byTag(form, 'input')[0].value;
        console.log(JSON.stringify({ calls, date }));
        """
    )
    assert result["calls"][0] == [
        "island-revise",
        {
            "code": "jb",
            "add": ["v:alpha-2024@published#2", "v:beta-2023@published"],
            "remove": [],
        },
    ]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", result["date"])


def test_claim_forms_add_set_and_retract() -> None:
    result = js(
        """
        const claim = { id: 'c1', text: 't', status: 'open', evidence: [] };
        const add = edit.claimAddForm(sink(), 'jb', [claim]);
        const named = (x) => x.attrs.name === 'claim_id';
        const idField = byTag(add, 'input').find(named);
        set(add, 'text', 'Filters help');
        set(add, 'for', 'v:alpha-2024@published#3');
        await submit(add);
        const box = edit.claimControls(sink(), 'jb', claim);
        const forms = byTag(box, 'form');
        set(forms[0], 'status', 'contested');
        await submit(forms[0]);
        set(forms[1], 'against', 'v:beta-2023@published#1');
        await submit(forms[1]);
        await submit(forms[2]);
        console.log(JSON.stringify({ calls, next: idField.value }));
        """
    )
    assert result["next"] == "c2"
    sent = [c for c in result["calls"] if c[0] != "saved"]
    assert sent[0] == [
        "island-claim-add",
        {
            "code": "jb",
            "claim_id": "c2",
            "text": "Filters help",
            "status": "open",
            "for": ["v:alpha-2024@published#3"],
            "against": [],
        },
    ]
    assert sent[1][0:2] == [
        "island-claim-set",
        {"code": "jb", "claim_id": "c1", "status": "contested"},
    ]
    assert sent[2][1]["against"] == ["v:beta-2023@published#1"]
    assert sent[3] == ["island-claim-retract", {"code": "jb", "claim_id": "c1"}]


def test_build_on_form_lists_other_islands_only() -> None:
    result = js(
        """
        const islands = [{ code: 'jb', title: 'JB' },
                         { code: 'pi', title: 'PI' },
                         { code: 'old', title: 'Old' }];
        const form = edit.buildOnForm(sink(), 'jb', islands, ['old']);
        const values = byTag(form, 'option').map((o) => o.attrs.value);
        set(form, 'older', 'pi');
        await submit(form);
        console.log(JSON.stringify({ values, calls }));
        """
    )
    assert result["values"] == ["pi"]
    assert result["calls"][0] == [
        "island-build-on",
        {"code": "jb", "older": "pi"},
    ]


def test_build_on_cycle_shows_error(server: GuiServer, notes: Path) -> None:
    from test_gui_write import post

    ok, _ = post(
        server,
        "/api/write/island-build-on",
        {"workspace": "solo", "code": "jb", "older": "pi"},
    )
    assert ok == 200
    status, document = post(
        server,
        "/api/write/island-build-on",
        {"workspace": "solo", "code": "pi", "older": "jb"},
    )
    assert status == 400
    assert "cycle" in (document["error"] + " ".join(document["problems"]))
    shown = js(
        f"""
        const form = edit.buildOnForm(
          sink({{ async write() {{
            const e = new Error({json.dumps(document["error"])});
            e.problems = {json.dumps(document["problems"])};
            throw e;
          }} }}),
          'pi', [{{ code: 'jb', title: 'JB' }}], []);
        await submit(form);
        const out = byTag(form, 'div').find(isResult);
        console.log(JSON.stringify(dump(out)));
        """
    )
    assert "cycle" in all_text(shown).lower()


def test_failed_write_shows_server_reason_and_keeps_data() -> None:
    result = js(
        """
        const failing = sink({ async write() {
          const e = new Error('Claim c1 was not added: it is in use.');
          e.problems = ['islands/jb/island.yaml: claims: c1 twice'];
          throw e;
        } });
        const form = edit.reviseForm(failing, 'jb');
        set(form, 'add', 'v:alpha-2024@published');
        await submit(form);
        const out = byTag(form, 'div').find(isResult);
        console.log(JSON.stringify({ tree: dump(out), calls,
          typed: byTag(form, 'textarea')[0].value }));
        """
    )
    text = all_text(result["tree"])
    assert "Claim c1 was not added: it is in use." in text
    assert "claims: c1 twice" in text
    assert result["calls"] == []  # onSaved never ran: the data is unchanged
    assert result["typed"] == "v:alpha-2024@published"


def test_write_buttons_disabled_without_workspace() -> None:
    result = js(
        """
        const off = sink({ canWrite: false });
        const claim = { id: 'c1', status: 'open' };
        const forms = [
          ...byTag(edit.topicForms(off, tree, 'w:a'), 'form'),
          edit.reviseForm(off, 'jb'),
          edit.claimAddForm(off, 'jb', []),
          ...byTag(edit.claimControls(off, 'jb', claim), 'form'),
        ];
        const buttons = forms.flatMap((f) => byTag(f, 'button'));
        for (const f of forms) await submit(f);
        console.log(JSON.stringify({
          disabled: buttons.map((b) => 'disabled' in b.attrs),
          calls,
        }));
        """
    )
    assert result["disabled"] and all(result["disabled"])
    assert result["calls"] == []


def test_write_response_lists_changed_files(
    server: GuiServer, notes: Path
) -> None:
    from test_gui_write import post

    status, document = post(
        server,
        "/api/write/island-revise",
        {"workspace": "solo", "code": "jb", "add": ["v:page-2018@published"]},
    )
    assert status == 200, document
    assert document["files"] == ["islands/jb/island.yaml"]
    shown = js(
        f"""
        console.log(JSON.stringify(dump(edit.savedNotice({json.dumps(document)}))));
        """
    )
    text = all_text(shown)
    assert "islands/jb/island.yaml" in text
    assert "git" in text
    assert "還沒有提交" in text
    assert "PR" in text
    # No form or panel has a button that commits, pushes or opens a PR.
    forms = js(
        """
        const off = sink();
        const claim = { id: 'c1', status: 'open' };
        const boxes = [edit.reviseForm(off, 'jb'),
          edit.claimAddForm(off, 'jb', []),
          edit.topicForms(off, tree, 'w:a'),
          edit.claimControls(off, 'jb', { id: 'c1', status: 'open' })];
        const buttons = boxes.flatMap((b) => byTag(b, 'button'));
        console.log(JSON.stringify(buttons.map((b) => b.text)));
        """
    )
    assert forms
    for label in forms:
        assert not any(w in label for w in ("提交", "commit", "推送", "PR"))


def test_form_input_is_text_only(server: GuiServer, notes: Path) -> None:
    from test_gui_write import post

    evil = "<img src=x onerror=alert(1)> & <script>alert(2)</script>"
    errors_before = cli_json(notes, "check", "--json")["errors"]
    status, document = post(
        server,
        "/api/write/island-claim-add",
        {
            "workspace": "solo",
            "code": "jb",
            "claim_id": "c1",
            "text": evil,
            "status": "open",
        },
    )
    assert status == 200, document
    from test_gui_write import session

    cookie = session(server)
    shown = api_json(server, cookie, "/api/island/jb")
    assert shown["island"]["claims"][0]["text"] == evil
    # The file keeps it as data, and the notes repository still checks.
    assert cli_json(notes, "check", "--json")["errors"] == errors_before
    tree = render(
        shown,
        "claims",
        "{ edit: { canWrite: true, write() {}, onSaved() {} } }",
    )
    assert evil in all_text(tree)
    assert not any(
        "<" in str(n.get("tag", "")) or n.get("tag") == "script"
        for n in walk(tree)
    )
    assert all(n.get("tag") != "img" for n in walk(tree))
    assert cookie
    for name in ("edit.js", "reports.js", "panels.js", "app.js"):
        assert ".innerHTML" not in (STATIC / name).read_text(encoding="utf-8")
        assert ".outerHTML" not in (STATIC / name).read_text(encoding="utf-8")
        assert "insertAdjacentHTML" not in (STATIC / name).read_text(
            encoding="utf-8"
        )


def test_revisions_and_claims_tabs_show_forms_for_a_new_island() -> None:
    view = {
        "island": {
            "code": "jb",
            "title": "JB",
            "question": "q",
            "kind": "once",
            "status": "active",
            "created": "2026-12-01",
            "claims": [],
            "revisions": [],
            "builds_on": [],
        },
        "cards": [],
        "citations": [],
        "progress": {
            "cards": 0,
            "stored": 0,
            "notes": 0,
            "uncited_paragraphs": 0,
        },
    }
    for tab, form in (
        ("revisions", "island-revise"),
        ("claims", "island-claim-add"),
    ):
        tree = render(
            view,
            tab,
            "{ edit: { canWrite: true, write() {}, onSaved() {} },"
            " islands: [] }",
        )
        assert form in json.dumps(tree)
        assert tab_labels(tree)[-2:] == ["修訂", "主張"]
    # Old-format islands still show neither tab without the forms.
    assert "修訂" not in tab_labels(render(view, "sources"))


# Issue #173 (land zoom, land-first labels, island filters): labels.js runs in
# node without WebGL; scene.js and app.js need a browser, so their wiring is
# checked by reading their text.

LABELS_JS = STATIC / "labels.js"


def run_labels(body: str, payload: Any) -> Any:  # noqa: ANN401
    """Run ``body`` as a module that imports labels.js; return its JSON."""
    script = (
        f"import * as m from {json.dumps(LABELS_JS.as_uri())};\n"
        "import { readFileSync } from 'node:fs';\n"
        "const data = JSON.parse(readFileSync(0, 'utf8'));\n"
        f"const out = await (async () => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    done = subprocess.run(  # noqa: S603
        [
            cast("str", shutil.which("node")),
            "--input-type=module",
            "-e",
            script,
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


ORTHO = """
  const project = (x, y, z) => ({ sx: 400 + x * 20, sy: 300 + z * 20,
    visible: Math.abs(x) < 20 && Math.abs(z) < 15 });
"""


@needs_node
def test_labels_fade_with_distance() -> None:
    out = run_labels(
        """
        return { near: m.labelOpacity(1), edge: m.labelOpacity(m.NEAR),
          far: m.labelOpacity(500), mid: m.labelOpacity(m.NEAR - m.FADE / 2),
          text: m.houseLabelText(data.card, 'w:x'),
          bare: m.houseLabelText(null, 'w:x') };
        """,
        {
            "card": {
                "title": "A very long title about reading research notes",
                "authors": ["Ng", "Lee"],
                "year": 2024,
            }
        },
    )
    assert out["near"] == 1
    assert out["edge"] == 0
    assert out["far"] == 0
    assert 0 < out["mid"] < 1
    assert out["text"].startswith("Ng 2024 A very long title")
    assert len(out["text"]) <= len("Ng 2024 ") + 24
    assert out["bare"] == "w:x"


@needs_node
def test_far_view_shows_no_house_labels() -> None:
    houses = [
        {"id": f"w:c{n}", "x": float(n % 10), "z": float(n // 10), "h": 1.0}
        for n in range(100)
    ]
    out = run_labels(
        ORTHO
        + """
        const far = m.planHouseLabels(data, { x: 0, y: 300, z: 0 }, project);
        const close = m.planHouseLabels(data, { x: 3, y: 4, z: 3 }, project);
        return { far: far.length, close: close.length };
        """,
        houses,
    )
    assert out["far"] == 0
    assert out["close"] > 0


@needs_node
def test_district_and_island_labels_do_not_overlap() -> None:
    out = run_labels(
        """
        const entries = [
          { id: 'district:a', sx: 300, sy: 200, w: 80, depth: 0.5 },
          { id: 'district:b', sx: 330, sy: 205, w: 80, depth: 0.4 },
          { id: 'island:x', sx: 600, sy: 100, w: 60, depth: 0.9 },
        ];
        const view = { bounds: { w: 800, h: 600 } };
        const { placed, boxes } = m.planRegionLabels(entries, view);
        let overlaps = 0;
        boxes.forEach((a, i) => boxes.forEach((b, j) => {
          if (i < j && m.boxesOverlap(a, b)) overlaps += 1;
        }));
        return { ids: placed.map((p) => p.id), overlaps };
        """,
        None,
    )
    # b is nearer, so it wins the clash with a; the far island is apart.
    assert out["ids"] == ["district:b", "island:x"]
    assert out["overlaps"] == 0


@needs_node
def test_a_focused_label_wins_a_clash_before_a_nearer_one() -> None:
    out = run_labels(
        """
        const entries = [
          { id: 'island:near', sx: 300, sy: 200, w: 80, depth: 0.1 },
          { id: 'island:chosen', sx: 310, sy: 200, w: 80, depth: 0.9 },
        ];
        const plain = m.planRegionLabels(entries, {}).placed.map((p) => p.id);
        const chosen = m.planRegionLabels(entries,
          { first: new Set(['island:chosen']) }).placed.map((p) => p.id);
        return { plain, chosen };
        """,
        None,
    )
    assert out["plain"] == ["island:near"]
    assert out["chosen"] == ["island:chosen"]


@needs_node
def test_labels_without_a_clash_all_stay() -> None:
    out = run_labels(
        """
        const entries = [0, 1, 2, 3].map((n) =>
          ({ id: `district:${n}`, sx: 100 + n * 150, sy: 300, w: 80,
             depth: n }));
        const view = { bounds: { w: 800, h: 600 } };
        return m.planRegionLabels(entries, view).placed.length;
        """,
        None,
    )
    assert out == 4


@needs_node
def test_labels_near_the_edge_move_inward_and_never_leave_the_view() -> None:
    out = run_labels(
        """
        const entries = [
          { id: 'left', sx: 2, sy: 300, w: 80, depth: 1 },
          { id: 'right', sx: 799, sy: 300, w: 80, depth: 2 },
          { id: 'top', sx: 400, sy: 3, w: 80, depth: 3 },
          { id: 'low', sx: 400, sy: 700, w: 80, depth: 4 },
        ];
        const view = { bounds: { w: 800, h: 600 } };
        return m.planRegionLabels(entries, view).placed;
        """,
        None,
    )
    assert out
    for item in out:
        assert 40 <= item["sx"] <= 760
        assert 20 <= item["sy"] <= 600


@needs_node
def test_a_label_wider_than_the_view_is_dropped_not_cut() -> None:
    out = run_labels(
        """
        const entries = [{ id: 'wide', sx: 100, sy: 100, w: 300, depth: 1 },
                         { id: 'fits', sx: 100, sy: 200, w: 60, depth: 2 }];
        const view = { bounds: { w: 200, h: 400 } };
        return m.planRegionLabels(entries, view).placed.map((p) => p.id);
        """,
        None,
    )
    assert out == ["fits"]


@needs_node
def test_house_labels_keep_clear_of_the_names_placed_before_them() -> None:
    houses = [{"id": "w:c1", "x": 0.0, "z": 0.0, "h": 1.0}]
    out = run_labels(
        ORTHO
        + """
        const free = m.planHouseLabels(data, { x: 0, y: 6, z: 0 }, project,
          { bounds: { w: 800, h: 600 } });
        const name = { id: 'district:d', sx: free[0].sx, sy: free[0].sy,
                       w: 80, depth: 0.1 };
        const names = m.planRegionLabels([name],
          { bounds: { w: 800, h: 600 } });
        const after = m.planHouseLabels(data, { x: 0, y: 6, z: 0 }, project,
          { bounds: { w: 800, h: 600 }, taken: names.boxes });
        return { free: free.length, after: after.length };
        """,
        houses,
    )
    assert out == {"free": 1, "after": 0}


@needs_node
def test_label_text_width_counts_wide_characters_twice() -> None:
    out = run_labels(
        """
        return { latin: m.textWidth('abcd'), wide: m.textWidth('提示注入'),
                 empty: m.textWidth('') };
        """,
        None,
    )
    assert out["wide"] > out["latin"] > out["empty"]


@needs_node
def test_label_visibility_is_bounded() -> None:
    houses = [
        {
            "id": f"w:c{n}",
            "x": (n % 40) * 0.6 - 12,
            "z": (n // 40) * 0.6 - 6,
            "h": 1.0,
        }
        for n in range(1000)
    ]
    out = run_labels(
        ORTHO
        + """
        const plan = m.planHouseLabels(data, { x: 0, y: 6, z: 0 }, project);
        const boxes = plan.map((p) => [p.sx - 72, p.sy - 16, p.sx + 72, p.sy]);
        let overlaps = 0;
        boxes.forEach((a, i) => boxes.forEach((b, j) => {
          const hit = a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
          if (i < j && hit) overlaps += 1;
        }));
        const again = m.planHouseLabels(data, { x: 0, y: 6, z: 0 }, project);
        return { count: plan.length, overlaps,
          same: JSON.stringify(plan) === JSON.stringify(again),
          inView: plan.every((p) => p.sx >= 0 && p.sx <= 800) };
        """,
        houses,
    )
    assert 0 < out["count"] <= 40
    assert out["overlaps"] == 0
    assert out["same"]
    assert out["inView"]


@needs_node
def test_land_labels_are_text() -> None:
    evil = "<script>alert(1)</script>"
    out = run_labels(
        "return m.houseLabelText(data, 'w:x');",
        {"title": evil, "authors": [evil], "year": 2020},
    )
    assert evil[:20] in out  # kept as plain text, never parsed
    for name in ("scene.js", "labels.js", "island_filter.js", "app.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        banned = r"innerHTML|outerHTML|insertAdjacentHTML"
        assert not re.search(banned, text), name
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    assert "node.textContent = known ?? item.id" in scene
    assert "createElement('span')" in scene


def filter_sky() -> dict[str, Any]:
    sky = sky_doc(4)
    sky["islands"][1]["status"] = "archived"
    sky["islands"][2]["kind"] = "long"
    sky["islands"][3]["status"] = "concluded"
    return sky


@needs_node
def test_island_filters_hide_islands() -> None:
    land = land_doc(40)
    sky = filter_sky()
    out = run_labels(
        """
        const f = () => m.defaultFilter();
        const codes = (s) => s.islands.map((i) => i.code);
        const landBefore = JSON.stringify(data.land);
        const all = m.filterSky(data.sky, f(), data.land);
        const noArchived = f(); noArchived.statuses.delete('archived');
        const noLong = f(); noLong.kinds.delete('long');
        const onlyConcluded = f(); onlyConcluded.statuses.delete('active');
        onlyConcluded.statuses.delete('archived');
        const topic = f(); topic.topic = m.filterTopics(data.sky, data.land)[0];
        const byTopic = m.filterSky(data.sky, topic, data.land);
        const none = f(); none.statuses.clear();
        const hidden = m.filterSky(data.sky, noArchived, data.land);
        return {
          all: codes(all), noArchived: codes(hidden), noLong:
            codes(m.filterSky(data.sky, noLong, data.land)),
          concluded: codes(m.filterSky(data.sky, onlyConcluded, data.land)),
          none: codes(m.filterSky(data.sky, none, data.land)),
          topics: m.filterTopics(data.sky, data.land),
          byTopic: codes(byTopic).length,
          bridges: hidden.bridges.map((b) => [b.newer, b.older]),
          source: data.sky.islands.length,
          landSame: JSON.stringify(data.land) === landBefore,
        };
        """,
        {"sky": sky, "land": land},
    )
    assert out["all"] == ["isle-0", "isle-1", "isle-2", "isle-3"]
    assert out["noArchived"] == ["isle-0", "isle-2", "isle-3"]
    assert out["noLong"] == ["isle-0", "isle-1", "isle-3"]
    assert out["concluded"] == ["isle-3"]
    assert out["none"] == []
    assert out["topics"] == sorted(out["topics"])
    assert out["byTopic"] >= 1
    # A bridge to a hidden island goes with it; the source is not changed.
    assert all("isle-1" not in pair for pair in out["bridges"])
    assert out["source"] == 4
    assert out["landSame"]


@needs_node
def test_hidden_islands_leave_no_links() -> None:
    land = land_doc(40)
    sky = filter_sky()
    out = run_sky(
        """
        const shown = m.skyInput(data.sky, data.land);
        const fewer = { ...data.sky, islands: data.sky.islands.slice(0, 1),
          bridges: [] };
        const one = m.skyInput(fewer, data.land);
        return { all: shown.linkCount, one: one.linkCount,
          islands: one.islands.length, bridges: one.bridges.length };
        """,
        {"sky": sky, "land": land},
    )
    assert out["islands"] == 1
    assert out["bridges"] == 0
    assert 0 < out["one"] < out["all"]


@needs_node
def test_label_click_selects() -> None:
    land = land_doc(40)
    out = run_labels(
        """
        return { focus: m.topicFocus(data, data.topics[1].id),
          missing: m.topicFocus(data, 'no-such-topic') };
        """,
        land,
    )
    assert out["missing"] is None
    assert out["focus"]["houses"] > 0
    assert out["focus"]["radius"] >= 4
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "handlers.onSelectLandHouse(node.dataset.id)" in scene
    assert "handlers.onFocusTopic?.(name)" in scene
    assert "onFocusTopic: (name) => focusTopic(name)" in app
    assert "state.scene?.focusTopic(name)" in app


def test_land_can_zoom_and_filter_is_wired() -> None:
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    assert "controls.minDistance" in scene
    assert "controls.maxDistance" in scene
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="island-filter"' in page
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "visibleSky(state.sky)" in app
    root = Path(__file__).parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "手動驗證大地的縮放、標籤與島的篩選" in readme


# Issue #184: the sky islands must float over the land, not cover it. The data
# is the real shape (three islands, eleven cards, one island builds on one),
# with fake cards.


def fixture_sky() -> tuple[
    dict[str, Any], dict[str, tuple[float, float]], float
]:
    import test_layout as lay

    layout = lay.lay_out_land(lay.SKY_CARDS, lay.SKY_TREE)
    land = lay.spots(layout)
    document = build_sky(
        [
            lay.sky_island("alpha", [0, 1, 2, 3]),
            lay.sky_island("beta", [10, 11, 12, 13, 14]),
            lay.sky_island("gamma", [20, 30], builds_on=("alpha",)),
        ],
        [],
        land,
        workspace="solo",
        radius=layout["radius"],
    )
    return document, land, layout["radius"]


def test_sky_islands_do_not_cover_the_land() -> None:
    import math

    document, land, edge = fixture_sky()
    islands = document["islands"]
    assert len(islands) == 3
    for island in islands:
        cx, cz = island["center"]
        # Clearly smaller than the land, and high above it.
        assert island["radius"] <= 0.4 * edge
        assert island["height"] >= 8.0
        # No house lies under the footprint of any island.
        assert all(
            math.hypot(x - cx, z - cz) > island["radius"]
            for x, z in land.values()
        )
    # Together the islands cover a small part of the land's area.
    area = sum(i["radius"] ** 2 for i in islands)
    assert area <= 0.3 * edge**2
    # Islands do not touch each other: they do not merge into one plate.
    for n, one in enumerate(islands):
        for other in islands[n + 1 :]:
            gap = math.dist(one["center"], other["center"])
            assert gap > one["radius"] + other["radius"]


def test_sky_island_size_follows_the_cited_cards() -> None:
    document, _, _ = fixture_sky()
    size = {i["code"]: i["radius"] for i in document["islands"]}
    assert size["beta"] > size["alpha"] > size["gamma"]
    assert min(size.values()) >= 2.0


def test_sky_bridge_joins_islands_that_are_apart() -> None:
    import math

    document, _, _ = fixture_sky()
    (bridge,) = document["bridges"]
    assert (bridge["newer"], bridge["older"]) == ("gamma", "alpha")
    by_code = {i["code"]: i for i in document["islands"]}
    # The bridge has a visible length, and the new island is higher.
    assert math.dist(bridge["from"], bridge["to"]) > 1.0
    assert by_code["gamma"]["height"] > by_code["alpha"]["height"]


def test_scene_draws_no_old_document_islands_over_the_land() -> None:
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    body = scene.split("  if (!input) {\n    layout.islands.forEach", 1)[1]
    assert "for (const link of layout.bridges)" in body.split("setSky(sky)")[0]
    assert "oldIslands" not in scene


def test_show_island_falls_back_to_the_sky_island() -> None:
    scene = (STATIC / "scene.js").read_text(encoding="utf-8")
    body = scene.split("function showIsland(code) {", 1)[1].split(
        "function showSkyIsland", 1
    )[0]
    # The old island is absent when a land is drawn: fly to the sky island.
    assert "if (!built) {\n      showSkyIsland(code);\n      return;" in body


# Issue #168 (relayout on a topic tree change): the links are made from the
# land that the chosen tree gives, so a new tree gives new link ends.


def sky_citing(ids: list[str]) -> dict[str, Any]:
    """A sky with two islands that cite every id in ``ids``; fake data."""
    doc = sky_doc(2, links=0)
    for island in doc["islands"]:
        island["cards"] = [
            {"id": card, "weight": 1, "missing": False} for card in ids
        ]
    return doc


LINK_BODY = (
    "const i = m.skyInput(data.sky, data.land);"
    "return { links: Array.from(i.links), count: i.linkCount,"
    " cited: i.cited, missing: i.missing };"
)


@needs_node
def test_relayout_updates_island_links(
    mounted_servers: Callable[[bool], GuiServer],
) -> None:
    server = mounted_servers(True)
    cookie = login(server)
    lands = {
        tree: api_json(server, cookie, f"/api/land?tree={tree}")
        for tree in ("team", "me")
    }
    assert lands["team"]["houses"] != lands["me"]["houses"]
    ids = sorted({h["id"] for land in lands.values() for h in land["houses"]})
    sky = sky_citing(ids)
    seen = {}
    for tree, land in lands.items():
        out = run_sky(LINK_BODY, {"sky": sky, "land": land})
        places = {h["id"]: h for h in land["houses"]}
        # Every link ends at the house of this land, never at the old tree's,
        # in the order of the data.
        want = [
            (places[c]["x"], places[c]["z"])
            for _island in range(2)
            for c in ids
            if c in places
        ]
        ends = [
            (out["links"][n + 3], out["links"][n + 5])
            for n in range(0, len(out["links"]), 6)
        ]
        assert out["count"] == len(want) == 2 * len(places)
        assert out["cited"] == sorted(places)
        assert ends == [
            (pytest.approx(x, rel=1e-6), pytest.approx(z, rel=1e-6))
            for x, z in want
        ]
        # A card that only the other tree has is a missing house here.
        assert out["missing"] == 2 * (len(ids) - len(places))
        seen[tree] = out
    assert seen["team"]["links"] != seen["me"]["links"]
    again = run_sky(LINK_BODY, {"sky": sky, "land": lands["me"]})
    assert again == seen["me"]


def test_relayout_on_tree_change_without_reload() -> None:
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "async function changeTree" in app
    assert "onTree:" in app
    # The tree choice builds the scene again from the new land and redraws
    # the sky; only the other choices still reload the page.
    body = app.split("async function changeTree", 1)[1].split("\n}\n", 1)[0]
    assert "state.makeScene(" in body
    assert "await showSky(null)" in body  # draws the sky of the new tree
    assert "location.reload" not in body
    mounts = (STATIC / "workspaces.js").read_text(encoding="utf-8")
    assert "onTree" in mounts
    root = Path(__file__).parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "手動驗證換主題樹後的重排" in readme


def test_change_tree_places_the_sky_over_the_new_land() -> None:
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    body = app.split("async function changeTree() {", 1)[1].split("\n}\n", 1)[0]
    # The sky is asked again with the new tree: the islands float over the
    # rim of the land that is drawn, not over the land of the default tree.
    assert "await showSky(null)" in body
    skypath = app.split("function skyPath(", 1)[1].split("\n}\n", 1)[0]
    assert "tree=${encodeURIComponent(state.tree)}" in skypath
    assert "getJson(skyPath())" in app


# Issue #182 (read-only static front end): the bundle that export-public
# writes runs in node with a small fake document. A write to innerHTML throws
# in the fake, so a label that reached markup would fail the test.

PUBLIC_BUNDLE = {"index.html", "public.js", "public.css"}
SCRIPT_TEXT = "<script>alert(1)</script>"
FAKE_DOM = """
import { readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
class Text {
  constructor(t) {
    this.tag = '#text'; this.text = String(t);
    this.attrs = {}; this.children = [];
  }
}
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attrs = {}; this.listeners = {};
    this.hidden = false;
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  addEventListener(t, f) { this.listeners[t] = f; }
  set innerHTML(v) { throw new Error('innerHTML is not allowed'); }
  set textContent(v) { this.children = [new Text(v)]; }
}
const all = (n) => [n, ...(n.children ?? []).flatMap(all)];
const texts = (n) => all(n).filter((x) => x.tag === '#text').map((x) => x.text);
const text = (n) => texts(n).join('');
const ids = {};
const doc = {
  createElement: (t) => new Node(t),
  createElementNS: (ns, t) => new Node(t),
  createTextNode: (t) => new Text(t),
  getElementById: (id) => (ids[id] ??= new Node(id)),
};
const fetchFrom = (dir, calls) => async (path) => {
  calls.push(path);
  const file = join(dir, path);
  if (!existsSync(file)) return { ok: false, json: async () => ({}) };
  const body = readFileSync(file, 'utf8');
  return { ok: true, json: async () => JSON.parse(body) };
};
"""


def run_public(out: Path, body: str) -> Any:  # noqa: ANN401
    """Run ``body`` in node with public.js of ``out`` as ``m``, fake DOM."""
    script = (
        f"import * as m from {json.dumps((out / 'public.js').as_uri())};\n"
        f"{FAKE_DOM}\n"
        f"const dir = {json.dumps(str(out))};\n"
        f"const out = await (async () => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    done = subprocess.run(  # noqa: S603
        [
            cast("str", shutil.which("node")),
            "--input-type=module",
            "-e",
            script,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


@pytest.fixture
def demo(tmp_path: Path, example_config: Path) -> Path:
    """An exported public folder of fake data, one title holding script text."""
    del example_config
    root = tmp_path / "notes-repo"
    fill(root)
    write(
        root,
        "sources/tag.yaml",
        card_yaml("tag", f"Tag {SCRIPT_TEXT}", added="2026-12-05"),
    )
    out = tmp_path / "site"
    status, _, err = export_public_run(root, out)
    assert status == 0, err
    return out


def shipped(out: Path) -> dict[str, str]:
    return {
        n: (out / n).read_text("utf-8")
        for n in PUBLIC_BUNDLE
        if (out / n).is_file()
    }


def test_static_export_is_read_only(demo: Path) -> None:
    names = {p.name for p in demo.iterdir() if p.is_file()}
    assert names >= PUBLIC_BUNDLE
    # No GUI file is copied: none of the write code can be in the output.
    assert not (demo / "vendor").exists()
    for old in ("app.js", "edit.js", "documents.js", "panels.js", "reports.js"):
        assert not (demo / old).exists()
    for name, body in shipped(demo).items():
        assert not re.search(r"/api/", body), name
        assert not re.search(
            r"\bPOST\b|\bPUT\b|\bDELETE\b|\bPATCH\b", body, re.I
        )
        assert not re.search(r"method\s*:", body), name
        assert not re.search(r"<(form|input|textarea|select)\b", body, re.I)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", body)
        # The SVG namespace is a name, not an address that is called.
        plain = body.replace("http://www.w3.org/2000/svg", "")
        assert not re.search(r"https?://|wss?://", plain), name
    # Every fetch has one argument: a relative path, so it is a plain GET.
    for call in re.findall(r"fetchFn\(([^)]*)\)", shipped(demo)["public.js"]):
        assert "," not in call
    # The page loads only its own relative files.
    html = shipped(demo)["index.html"]
    assert re.findall(r'(?:src|href)="([^"]+)"', html) == [
        "public.css",
        "public.js",
    ]
    if shutil.which("node") is None:
        return
    seen = run_public(
        demo,
        """
        const calls = [];
        await m.start(doc, fetchFrom(dir, calls));
        const tags = all(doc.getElementById('list'))
          .concat(all(doc.getElementById('map')))
          .map((n) => n.tag);
        return { calls, tags };
        """,
    )
    assert seen["calls"][:3] == [
        "data/index.json",
        "data/land.json",
        "data/sky.json",
    ]
    assert all(c.startswith("data/") for c in seen["calls"])
    assert not {"form", "input", "textarea", "select"} & set(seen["tags"])


@needs_node
def test_static_labels_are_text(demo: Path) -> None:
    seen = run_public(
        demo,
        """
        await m.start(doc, fetchFrom(dir, []));
        const card = JSON.parse(
          readFileSync(join(dir, 'data/cards/w_tag.json'), 'utf8'));
        const detail = m.renderCard(doc, card);
        const nodes = [
          ...all(doc.getElementById('list')),
          ...all(doc.getElementById('map')),
          ...detail.flatMap(all),
        ];
        return {
          tags: nodes.map((n) => n.tag),
          texts: nodes.filter((n) => n.tag === '#text').map((n) => n.text),
          attrs: nodes.flatMap((n) => Object.values(n.attrs)),
        };
        """,
    )
    assert "script" not in seen["tags"]
    assert any(SCRIPT_TEXT in t for t in seen["texts"])
    # The label is a text node only; no attribute carries it.
    assert not any("<script" in str(a) for a in seen["attrs"])
    source = shipped(demo)["public.js"]
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", source)
    assert not re.search(r"document\.write|\beval\s*\(|new\s+Function", source)


@needs_node
def test_static_export_shows_mark_date_and_login_note(demo: Path) -> None:
    index = json.loads((demo / "data" / "index.json").read_text("utf-8"))
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", index["generated"])
    seen = run_public(
        demo,
        """
        await m.start(doc, fetchFrom(dir, []));
        return ['mark', 'generated', 'login-note', 'error'].map(
          (id) => [text(doc.getElementById(id)), doc.getElementById(id).hidden],
        );
        """,
    )
    assert seen[0][0] == "唯讀 demo"
    assert seen[1][0] == f"資料產生日期\uff1a{index['generated']}"
    assert seen[2][0] == "完整內容在登入服務"
    assert seen[3][0] == ""


@needs_node
def test_static_export_missing_data_shows_error(demo: Path) -> None:
    (demo / "data" / "land.json").unlink()
    seen = run_public(
        demo,
        """
        await m.start(doc, fetchFrom(dir, []));
        const box = doc.getElementById('error');
        return [text(box), box.hidden, text(doc.getElementById('mark'))];
        """,
    )
    assert "data/land.json" in seen[0]
    assert seen[0].startswith("找不到資料")
    assert seen[1] is False
    assert seen[2] == "唯讀 demo"


@needs_node
def test_static_export_original_needs_login(demo: Path) -> None:
    seen = run_public(
        demo,
        """
        const read = (n) => JSON.parse(
          readFileSync(join(dir, `data/cards/${n}.json`), 'utf8'));
        const shown = (n) => {
          const nodes = m.renderCard(doc, read(n)).flatMap(all);
          return {
            text: nodes.filter((x) => x.tag === '#text')
              .map((x) => x.text).join('|'),
            links: nodes.filter((x) => x.tag === 'a').map((x) => x.attrs.href),
            attrs: nodes.flatMap((x) => Object.values(x.attrs)),
          };
        };
        return {
          locked: shown('w_two'),
          open: shown('w_ok'),
          unsafe: m.safeLink('javascript:alert(1)'),
        };
        """,
    )
    assert "原文在登入服務" in seen["locked"]["text"]
    assert seen["locked"]["links"] == []
    assert "sha256" not in seen["locked"]["text"]
    assert not any("pdf" in str(a) for a in seen["locked"]["attrs"])
    assert seen["open"]["links"] == ["https://example.org/ok.pdf"]
    assert "原文在登入服務" not in seen["open"]["text"]
    assert seen["unsafe"] is None


def test_static_export_refuses_a_front_end_with_a_write_call(
    tmp_path: Path, example_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del example_config
    root = tmp_path / "notes-repo"
    fill(root)
    bundle = public_export.front_end()
    bundle["public.js"] += b"\nfetch('/api/write/x', { method: 'POST' });\n"
    monkeypatch.setattr(public_export, "front_end", lambda: bundle)
    out = tmp_path / "site"
    status, _, err = export_public_run(root, out)
    assert status == 1
    assert "read-only" in err
    assert not out.exists()


def test_static_export_date_is_the_day_of_the_export(demo: Path) -> None:
    index = json.loads((demo / "data" / "index.json").read_text("utf-8"))
    assert index["generated"] in {
        date.today().isoformat(),
        (date.today() - timedelta(days=1)).isoformat(),
    }


@pytest.mark.usefixtures("example_config")
def test_static_export_generated_date_flag(tmp_path: Path) -> None:
    root = tmp_path / "notes-repo"
    fill(root)
    first, second = tmp_path / "one", tmp_path / "two"
    for out in (first, second):
        status, _, err = export_public_run(
            root, out, "--generated-date", "2026-01-02"
        )
        assert status == 0, err
    index = json.loads((first / "data" / "index.json").read_text("utf-8"))
    assert index["generated"] == "2026-01-02"
    # The same date gives byte-identical exports, manifest included.
    names = sorted(
        p.relative_to(first) for p in first.rglob("*") if p.is_file()
    )
    assert names == sorted(
        p.relative_to(second) for p in second.rglob("*") if p.is_file()
    )
    for name in names:
        assert (first / name).read_bytes() == (second / name).read_bytes()


@pytest.mark.usefixtures("example_config")
@pytest.mark.parametrize("bad", ["2026-1-2", "yesterday", "2026-02-30", ""])
def test_static_export_generated_date_is_checked(
    tmp_path: Path, bad: str
) -> None:
    root = tmp_path / "notes-repo"
    fill(root)
    out = tmp_path / "site"
    status, _, err = export_public_run(root, out, "--generated-date", bad)
    assert status == 1
    assert "--generated-date" in err
    assert not out.exists()


def test_locations_panel_hides_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The panel names where data lives and never a credential (#193)."""
    from test_gui_locations import SECRET_ITEM, build

    from csarc_skypiea.gui.locations import locations_document

    data = build(tmp_path, monkeypatch)
    text = json.dumps(locations_document(data))
    assert SECRET_ITEM not in text
    assert "hunter2" not in text
    assert "secret-value" not in text
    assert '"credentials": "keychain"' in text


def test_narrow_window_keeps_the_center_column_visible() -> None:
    """Below the width the side columns need, the page stacks (#208).

    The side columns are 260 and 320 px; the middle column needs room for
    the scene. Without a narrow rule the middle column shrank to nothing at
    about 520 px and the scene disappeared.
    """
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    wide = "grid-template-columns: 260px minmax(0, 1fr) 320px;"
    assert css.count(wide) == 1
    block = re.search(
        r"@media \(max-width: (\d+)px\) \{(.*?)\n\}\n", css, re.DOTALL
    )
    assert block, "no narrow-window rule"
    # The side columns need 580 px; the scene needs at least 200 more.
    assert int(block.group(1)) >= 780
    narrow = block.group(2)
    assert "grid-template-columns: minmax(0, 1fr);" in narrow
    assert "260px" not in narrow
    assert "#center" in narrow
    # The wide layout sits outside the media rule and is unchanged.
    assert wide not in narrow
    assert css.index(wide) < block.start()
