import shutil
import socket
import zlib
from pathlib import Path

import pytest

from csarc_skypiea.config import CONFIG_ENV
from csarc_skypiea.net import NetworkError, Response

FIXTURES = Path(__file__).parent / "fixtures"


class NetworkBlockedError(AssertionError):
    pass


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Point HOME at a temporary folder so no test reads a real path."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(CONFIG_ENV, raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return home


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that opens a network connection."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise NetworkBlockedError("tests must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def example_config(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Install the example configuration and select it by environment."""
    path = isolated_home / "config" / "config.toml"
    path.parent.mkdir()
    shutil.copy(FIXTURES / "config.toml", path)
    monkeypatch.setenv(CONFIG_ENV, str(path))
    return path


HTTP_FIXTURES = FIXTURES / "http"
ARXIV_ID = "2302.12173"
PUBLISHED_DOI = "10.1145/3605764.3623985"
CLOSED_DOI = "10.5555/closed-example"
ACM_PDF = "https://dl.acm.org/doi/pdf/10.1145/3605764.3623985"
ARXIV_PDF = "https://arxiv.org/pdf/2302.12173v2"
ARXIV_LOOKUP = (
    "https://export.arxiv.org/api/query?id_list=2302.12173&max_results=1"
)
ARXIV_SEARCH = (
    "https://export.arxiv.org/api/query?search_query="
    "all%3Aindirect+AND+all%3Aprompt+AND+all%3Ainjection"
    "&start=0&max_results=2"
)
OPENALEX = "https://api.openalex.org/works/doi:"


def make_pdf(page_text: str = "", info_title: str | None = None) -> bytes:
    """Build a small PDF with a compressed first-page content stream."""
    escaped = page_text.replace("\\", "\\\\").replace("(", "\\(")
    escaped = escaped.replace(")", "\\)")
    content = zlib.compress(f"BT /F1 12 Tf ({escaped}) Tj ET".encode("latin-1"))
    info = f"<< /Title ({info_title}) >>" if info_title else "<< >>"
    return (
        b"%PDF-1.7\n1 0 obj\n<< /Length "
        + str(len(content)).encode()
        + b" /Filter /FlateDecode >>\nstream\n"
        + content
        + b"\nendstream\nendobj\n2 0 obj\n"
        + info.encode("latin-1")
        + b"\nendobj\ntrailer\n<< /Info 2 0 R >>\n%%EOF\n"
    )


class FakeHttp:
    """Replay recorded responses; any other URL fails the test."""

    def __init__(self, routes: dict[str, object] | None = None) -> None:
        self.routes: dict[str, object] = dict(routes or {})
        self.requests: list[tuple[str, str]] = []

    def get(self, url: str, *, accept: str = "*/*") -> Response:
        self.requests.append((url, accept))
        if url not in self.routes:
            raise NetworkBlockedError(f"no recorded response for {url}")
        route = self.routes[url]
        if isinstance(route, NetworkError):
            raise route
        if isinstance(route, Response):
            return route
        if isinstance(route, int):
            return Response(url, route, b"")
        assert isinstance(route, bytes)
        return Response(url, 200, route)


def recorded(name: str) -> bytes:
    return (HTTP_FIXTURES / name).read_bytes()


@pytest.fixture
def fake_http() -> FakeHttp:
    """Recorded arXiv and OpenAlex responses for the example paper."""
    work = recorded("openalex-W4388886073.json")
    return FakeHttp(
        {
            ARXIV_LOOKUP: recorded("arxiv-id-2302.12173.xml"),
            ARXIV_SEARCH: recorded(
                "arxiv-search-indirect-prompt-injection.xml"
            ),
            OPENALEX + "10.48550/arxiv.2302.12173": work,
            OPENALEX + PUBLISHED_DOI: work,
            OPENALEX + CLOSED_DOI: recorded(
                "openalex-W1000000001-synthetic.json"
            ),
            OPENALEX + "10.5555/unknown": 404,
            ACM_PDF: Response(ACM_PDF, 403, b"<html>Forbidden</html>"),
            ARXIV_PDF: make_pdf("Not what you have signed up for"),
        }
    )


def make_pages_pdf(pages: list[str]) -> bytes:
    """Build a valid PDF with one line of Helvetica text per page."""
    count = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
    ]
    font = 3 + 2 * count
    for index, text in enumerate(pages):
        content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 {font} 0 R >> >> "
                f"/Contents {4 + 2 * index} 0 R >>"
            ).encode()
        )
        objects.append(
            f"<< /Length {len(content)} >>\nstream\n".encode()
            + content
            + b"\nendstream"
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)
