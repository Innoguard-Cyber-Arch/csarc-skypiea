"""``fetch`` refuses internal addresses unless the operator allows them."""

import io
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_gui import loopback_only

from csarc_skypiea.cards import (
    CardRepository,
    FileRecord,
    SourceCard,
    Version,
)
from csarc_skypiea.cli import main

_ = loopback_only


@pytest.fixture
def internal() -> Iterator[tuple[str, list[str]]]:
    """A server on this machine and the paths it was asked for."""
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/a.pdf", asked
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def card(url: str, status: str) -> SourceCard:
    files = []
    if status == "downloaded":
        digest = "sha256:" + "ab" * 32
        files = [
            FileRecord(
                digest, 10, "application/pdf", url, "2027-01-01T00:00:00Z"
            )
        ]
    return SourceCard(
        id="w:one",
        title="One",
        status=status,
        classification="public",
        tlp="TLP:GREEN",
        added="2027-01-01",
        authors=["Ada Example"],
        year=2026,
        identifiers={},
        versions=[
            Version(
                "v:one@published",
                "published",
                "published",
                pdf_url=url,
                files=files,
            )
        ],
    )


def run(tmp_path: Path, *argv: str) -> None:
    main(
        ["--config", str(tmp_path / "config.toml"), *argv],
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        stdin=io.StringIO(),
    )


@pytest.mark.parametrize(
    ("command", "status"),
    [(["fetch"], "candidate"), (["fetch", "--missing"], "downloaded")],
    ids=["fetch", "restore"],
)
def test_internal_address_needs_the_flag(
    tmp_path: Path,
    internal: tuple[str, list[str]],
    command: list[str],
    status: str,
) -> None:
    url, asked = internal
    notes = tmp_path / "notes"
    run(
        tmp_path,
        "init",
        "--notes",
        str(notes),
        "--sources",
        str(tmp_path / "files"),
    )
    CardRepository(notes).save(card(url, status))
    run(tmp_path, *command)
    assert asked == []
    CardRepository(notes).save(card(url, status))
    run(tmp_path, *command, "--allow-internal-network")
    assert asked == ["/a.pdf"]
