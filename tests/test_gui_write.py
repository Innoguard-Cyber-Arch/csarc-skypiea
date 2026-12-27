"""Tests for the guarded write requests of the GUI server (Issue #155).

Every protection has its own test: the session cookie, the ``Host`` and
``Origin`` headers, the JSON-only body, the path checks, the write target,
and the promise that no git command runs. Each endpoint has a success test
and a failure test; a failed write leaves every file as it was.
"""

import http.client
import json
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_gui
from test_gui import cli_json, get_body, login

from csarc_skypiea.config import load_config
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.server import GuiServer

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


def session(server: GuiServer) -> str:
    """Return the session cookie of ``server``; the token works once."""
    key = server.session.token
    if key not in COOKIES:
        COOKIES[key] = login(server)
    return COOKIES[key]


def post(
    server: GuiServer,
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
