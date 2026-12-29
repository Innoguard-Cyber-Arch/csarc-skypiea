"""Tests for the first-run setup page of the GUI (Issue #215).

The page shows when ``csarc-skypiea gui`` finds no configuration file. It
passes the same checks as the GUI, writes the configuration of ``init``,
and hands the port and session to the GUI. Every test uses temporary
folders; nothing reads the real home.
"""

import http.client
import io
import json
import re
import socketserver
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_gui import get_body, login, loopback_only
from test_gui_write import post, session

from csarc_skypiea.cli import main
from csarc_skypiea.config import load_config
from csarc_skypiea.gui.first_run import SetupServer
from csarc_skypiea.gui.server import GuiServer

# Connections to 127.0.0.1 are allowed; any other host still fails.
_ = loopback_only


@pytest.fixture
def home(isolated_home: Path) -> Path:
    """The home folder of the test: the page makes folders only inside it."""
    return isolated_home


@pytest.fixture
def setup_server(home: Path) -> Iterator[SetupServer]:
    running = SetupServer(home / "config" / "config.toml")
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    try:
        yield running
    finally:
        running.shutdown()
        running.server_close()
        thread.join(timeout=5)


def answer(home: Path, **change: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "notes": str(home / "notes"),
        "sources": str(home / "files"),
    }
    body.update(change)
    return body


def test_setup_page_shows_the_defaults_and_the_config_path(
    setup_server: SetupServer,
) -> None:
    cookie = login(setup_server)
    response, body = get_body(setup_server, "/api/setup", cookie)
    document = json.loads(body)
    assert response.status == 200
    assert document["config"] == str(setup_server.config)
    assert document["notes"] == "~/csarc-skypiea/notes"
    assert document["sources"] == "~/csarc-skypiea/sources"
    page = get_body(setup_server, "/", cookie)[1].decode("utf-8")
    assert 'id="setup-form"' in page
    assert "credentials" not in page
    assert "bucket" not in page


def test_setup_write_needs_the_session_and_origin(
    setup_server: SetupServer, home: Path
) -> None:
    path = "/api/write/setup"
    session(setup_server)
    checks = {
        "no cookie": post(setup_server, path, answer(home), cookie=None),
        "wrong cookie": post(
            setup_server, path, answer(home), cookie="skypiea_gui_1=x"
        ),
        "no origin": post(setup_server, path, answer(home), origin=None),
        "other origin": post(
            setup_server,
            path,
            answer(home),
            origin="http://evil.example",
        ),
        "other host": post(
            setup_server, path, answer(home), host="evil.example"
        ),
    }
    for name, (status, _) in checks.items():
        assert status == 403, name
    status, _ = post(
        setup_server, path, answer(home), content_type="text/plain"
    )
    assert status == 415
    assert not setup_server.config.exists()
    assert not (home / "notes").exists()
    assert setup_server.result is None


def test_setup_writes_the_config_and_the_folders(
    setup_server: SetupServer, home: Path
) -> None:
    status, document = post(setup_server, "/api/write/setup", answer(home))
    assert status == 200
    assert document == {"ok": True}
    loaded = load_config(setup_server.config)
    assert loaded.workspaces["me"].path == home / "notes"
    assert (home / "notes").is_dir()
    assert (home / "files").is_dir()
    assert setup_server.result is not None
    text = setup_server.config.read_text(encoding="utf-8")
    for word in ("credentials", "keychain", "endpoint", "bucket"):
        assert word not in text


@pytest.mark.parametrize(
    "change",
    [
        {"notes": "relative/notes"},
        {"notes": ""},
        {"sources": 7},
        {"sources": None},
    ],
)
def test_setup_refuses_a_bad_answer_and_writes_nothing(
    setup_server: SetupServer, home: Path, change: dict[str, Any]
) -> None:
    status, document = post(
        setup_server, "/api/write/setup", answer(home, **change)
    )
    assert status == 400
    assert document["error"]
    assert not setup_server.config.exists()
    assert not (home / "files").exists()
    assert setup_server.result is None


def test_setup_refuses_folders_that_mix_notes_and_files(
    setup_server: SetupServer, home: Path
) -> None:
    same = str(home / "one")
    inside = str(home / "one" / "files")
    for notes, sources in ((same, same), (same, inside), (inside, same)):
        status, document = post(
            setup_server,
            "/api/write/setup",
            {"notes": notes, "sources": sources},
        )
        assert status == 400
        assert "separate folders" in document["error"]
    assert not setup_server.config.exists()
    assert not (home / "one").exists()


def test_setup_never_changes_an_existing_config(
    setup_server: SetupServer, home: Path
) -> None:
    setup_server.config.parent.mkdir(parents=True)
    setup_server.config.write_text("# mine\n", encoding="utf-8")
    status, document = post(setup_server, "/api/write/setup", answer(home))
    assert status == 400
    assert "already exists" in document["error"]
    assert setup_server.config.read_text(encoding="utf-8") == "# mine\n"
    assert not (home / "notes").exists()


def test_setup_has_no_other_write_endpoint(
    setup_server: SetupServer, home: Path
) -> None:
    status, _ = post(setup_server, "/api/write/island-new", answer(home))
    assert status == 404
    assert not setup_server.config.exists()


def test_the_page_and_script_have_no_unsafe_calls() -> None:
    root = Path(__file__).parents[1] / "src/csarc_skypiea/gui/static"
    script = (root / "setup.js").read_text(encoding="utf-8")
    for word in ("innerHTML", "outerHTML", "eval(", "document.write"):
        assert word not in script
    assert "/api/write/setup" in script


def read_url(out: io.StringIO) -> str:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        found = re.search(
            r"'(http://127\.0\.0\.1:\d+/\?token=[^']+)'", out.getvalue()
        )
        if found:
            return found.group(1)
        time.sleep(0.05)
    raise AssertionError(out.getvalue())


def test_gui_without_a_config_sets_up_then_starts_on_the_same_port(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    config = home / "cfg" / "config.toml"
    release = threading.Event()
    served: list[int] = []

    real = socketserver.BaseServer.serve_forever

    def serve(self: GuiServer, poll_interval: float = 0.5) -> None:
        del poll_interval
        served.append(self.port)
        loop = threading.Thread(target=real, args=(self, 0.05), daemon=True)
        loop.start()
        release.wait(10)
        self.shutdown()
        loop.join(timeout=5)
        raise KeyboardInterrupt

    monkeypatch.setattr(GuiServer, "serve_forever", serve)
    out, err = io.StringIO(), io.StringIO()
    status: list[int] = []
    runner = threading.Thread(
        target=lambda: status.append(
            main(
                ["--config", str(config), "gui", "--no-browser"],
                stdout=out,
                stderr=err,
            )
        ),
        daemon=True,
    )
    runner.start()
    url = read_url(out)
    port = int(url.split(":")[2].split("/")[0])
    assert "No configuration file yet" in out.getvalue()
    opener = http.client.HTTPConnection("127.0.0.1", port)
    opener.request("GET", f"/?token={url.split('token=')[1]}")
    response = opener.getresponse()
    response.read()
    opener.close()
    assert response.status == 303
    cookie = response.headers["Set-Cookie"].split(";", 1)[0]
    connection = http.client.HTTPConnection("127.0.0.1", port)
    body = json.dumps({"notes": str(home / "n"), "sources": str(home / "f")})
    connection.request(
        "POST",
        "/api/write/setup",
        body,
        {
            "Content-Type": "application/json",
            "Cookie": cookie,
            "Origin": f"http://127.0.0.1:{port}",
        },
    )
    assert connection.getresponse().status == 200
    connection.close()
    deadline = time.monotonic() + 10
    while not served and time.monotonic() < deadline:
        time.sleep(0.05)
    assert served == [port]
    # The same cookie still works on the GUI that took the port over.
    again = http.client.HTTPConnection("127.0.0.1", port)
    again.request("GET", "/api/workspace", headers={"Cookie": cookie})
    reply = again.getresponse()
    document = json.loads(reply.read())
    again.close()
    assert reply.status == 200
    assert document["workspace"] == "me"
    release.set()
    runner.join(timeout=10)
    assert status == [0]
    assert "The GUI starts on the page that is open" in out.getvalue()
    assert err.getvalue() == ""
    assert load_config(config).workspaces["me"].path == home / "n"


def test_gui_with_a_config_does_not_show_the_setup_page(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    config = home / "config.toml"
    main(
        [
            "--config",
            str(config),
            "init",
            "--notes",
            str(home / "n"),
            "--sources",
            str(home / "f"),
        ],
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    def serve(self: GuiServer, poll_interval: float = 0.5) -> None:
        del poll_interval
        raise KeyboardInterrupt

    monkeypatch.setattr(GuiServer, "serve_forever", serve)
    out = io.StringIO()
    status = main(
        ["--config", str(config), "gui", "--no-browser"],
        stdout=out,
        stderr=io.StringIO(),
    )
    assert status == 0
    assert "No configuration file yet" not in out.getvalue()
    assert out.getvalue().startswith("workspace: me")


def test_stopping_the_setup_page_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    config = home / "config.toml"

    def serve(self: SetupServer, poll_interval: float = 0.5) -> None:
        del poll_interval
        raise KeyboardInterrupt

    monkeypatch.setattr(SetupServer, "serve_forever", serve)
    out = io.StringIO()
    status = main(
        ["--config", str(config), "gui", "--no-browser"],
        stdout=out,
        stderr=io.StringIO(),
    )
    assert status == 0
    assert not config.exists()
    assert "Stopped before a configuration was written" in out.getvalue()


def test_setup_refuses_a_folder_outside_the_home_folder(
    setup_server: SetupServer, tmp_path: Path
) -> None:
    for change in ({"notes": str(tmp_path / "out")}, {"sources": "/etc/files"}):
        status, document = post(
            setup_server,
            "/api/write/setup",
            answer(setup_server.config.parent, **change),
        )
        assert status == 400
        assert "inside your home folder" in document["error"]
    assert not setup_server.config.exists()
    assert not (tmp_path / "out").exists()


def test_setup_refuses_a_path_that_leaves_home_by_dots(
    setup_server: SetupServer, home: Path
) -> None:
    status, document = post(
        setup_server,
        "/api/write/setup",
        {"notes": f"{home}/../escape", "sources": f"{home}/files"},
    )
    assert status == 400
    assert "inside your home folder" in document["error"]
    assert not (home.parent / "escape").exists()
