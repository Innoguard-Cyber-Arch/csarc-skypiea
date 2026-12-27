import hashlib
import io
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from conftest import (
    ARXIV_ID,
    ARXIV_LOOKUP,
    ARXIV_PDF,
    CLOSED_DOI,
    PUBLISHED_DOI,
    FakeHttp,
    make_pdf,
    recorded,
)

from csarc_skypiea.cli import main
from csarc_skypiea.net import NetworkError, Response
from csarc_skypiea.sources import SourceError
from csarc_skypiea.sources.arxiv import ArxivClient, parse_feed
from csarc_skypiea.sources.openalex import OpenAlexClient, parse_work


def test_arxiv_entry() -> None:
    (record,) = parse_feed(recorded("arxiv-id-2302.12173.xml"))
    assert record.title.startswith("Not what you've signed up for:")
    assert record.authors[0] == "Kai Greshake"
    assert record.year == 2023
    assert record.identifiers == {"arxiv": ARXIV_ID}
    (version,) = record.versions
    assert (version.type, version.label) == ("preprint", "arxiv-v2")
    assert version.identifiers == {"arxiv": "2302.12173v2"}
    assert version.pdf_url == "https://arxiv.org/pdf/2302.12173v2"


def test_arxiv_search_results() -> None:
    records = parse_feed(recorded("arxiv-search-indirect-prompt-injection.xml"))
    assert [r.identifiers["arxiv"] for r in records] == [
        "2403.14720",
        "2601.04795",
    ]


def test_arxiv_bad_xml() -> None:
    with pytest.raises(SourceError, match="not valid XML"):
        parse_feed(b"<feed")


def test_arxiv_waits_between_requests(fake_http: FakeHttp) -> None:
    waits: list[float] = []
    client = ArxivClient(fake_http, sleep=waits.append, clock=lambda: 100.0)
    client.lookup(ARXIV_ID)
    client.lookup(ARXIV_ID)
    assert waits == [3.0]


def test_arxiv_http_error() -> None:
    http = FakeHttp({ARXIV_LOOKUP: 503})
    with pytest.raises(SourceError, match="HTTP 503"):
        ArxivClient(http, interval=0).lookup(ARXIV_ID)


def test_openalex_work_links_versions() -> None:
    record = parse_work(json.loads(recorded("openalex-W4388886073.json")))
    assert record.identifiers == {
        "openalex": "W4388886073",
        "doi": PUBLISHED_DOI,
        "arxiv": ARXIV_ID,
    }
    assert [(v.type, v.pdf_url) for v in record.versions] == [
        ("published", "https://dl.acm.org/doi/pdf/10.1145/3605764.3623985")
    ]


def test_openalex_closed_work_has_no_pdf() -> None:
    record = parse_work(
        json.loads(recorded("openalex-W1000000001-synthetic.json"))
    )
    assert record.identifiers["doi"] == CLOSED_DOI
    assert [(v.label, v.pdf_url) for v in record.versions] == [
        ("published", None)
    ]


def test_openalex_lookup(fake_http: FakeHttp) -> None:
    client = OpenAlexClient(fake_http)
    found = client.lookup_doi(PUBLISHED_DOI)
    assert found is not None
    assert client.lookup_doi("10.5555/unknown") is None


def test_openalex_server_error() -> None:
    url = "https://api.openalex.org/works/doi:10.5555/x"
    http = FakeHttp({url: Response(url, 500, b"")})
    with pytest.raises(SourceError, match="HTTP 500"):
        OpenAlexClient(http).lookup_doi("10.5555/x")


# Issue #118: fetch --missing restores missing store files.

Run = Callable[..., tuple[int, str, str]]
SHORT = "greshake-2023-not-what-youve-signed"
WORK = f"w:{SHORT}"


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes"
    path.mkdir()
    return path


@pytest.fixture
def cli(example_config: Path, notes: Path, fake_http: FakeHttp) -> Run:
    del example_config

    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        status = main(
            ["--notes", str(notes), *argv],
            stdout=out,
            stderr=err,
            http=fake_http,
        )
        return status, out.getvalue(), err.getvalue()

    return run


def _blob(home: Path, digest: str) -> Path:
    return home / "stores" / "solo" / "blobs" / "sha256" / digest[:2] / digest


@pytest.fixture
def stored(cli: Run, isolated_home: Path) -> str:
    """Fetch the example card, then delete the local store."""
    cli("intake", ARXIV_ID, "--level", "public")
    assert cli("fetch")[0] == 0
    digest = hashlib.sha256(make_pdf("Not what you have signed up for"))
    shutil.rmtree(isolated_home / "stores")
    return digest.hexdigest()


def test_missing_restores_deleted_store_file(
    cli: Run, isolated_home: Path, stored: str
) -> None:
    assert not _blob(isolated_home, stored).exists()
    status, out, err = cli("fetch", "--missing")
    assert status == 0, err
    assert f"OK: Restored 'sha256:{stored}' for '{WORK}'." in out
    assert _blob(isolated_home, stored).read_bytes() == make_pdf(
        "Not what you have signed up for"
    )
    assert cli("check")[0] == 0


def test_missing_hash_mismatch(
    cli: Run,
    notes: Path,
    isolated_home: Path,
    fake_http: FakeHttp,
    stored: str,
) -> None:
    fake_http.routes[ARXIV_PDF] = make_pdf("A replaced file")
    status, _, err = cli("fetch", "--missing")
    assert status == 1
    assert f"does not match sha256:{stored}" in err
    assert not (isolated_home / "stores").exists()
    data = yaml.safe_load((notes / "sources" / f"{SHORT}.yaml").read_text())
    assert data["versions"][1]["files"][0]["sha256"] == f"sha256:{stored}"
    status, out, _ = cli("fetch", "--missing", "--json")
    assert status == 1
    (item,) = json.loads(out)["cards"]
    assert item["id"] == WORK
    assert item["outcome"] == "mismatch"
    assert item["restored"] == []


def test_missing_no_source(
    cli: Run, notes: Path, fake_http: FakeHttp, stored: str
) -> None:
    path = notes / "sources" / f"{SHORT}.yaml"
    data = yaml.safe_load(path.read_text())
    data["versions"][1]["pdf_url"] = None
    data["versions"][1]["files"][0]["source"] = "dropped file"
    path.write_text(yaml.safe_dump(data))
    before = len(fake_http.requests)
    status, out, err = cli("fetch", "--missing")
    assert status == 1
    assert f"Card '{WORK}'" in err
    assert "no source URL" in err
    assert f"sha256:{stored}" in err
    assert len(fake_http.requests) == before
    status, out, _ = cli("fetch", "--missing", "--json")
    assert status == 1
    (item,) = json.loads(out)["cards"]
    assert item["outcome"] == "no-source"


def test_missing_nothing_to_restore(cli: Run) -> None:
    cli("intake", ARXIV_ID, "--level", "public")
    cli("fetch")
    status, out, _ = cli("fetch", "--missing")
    assert status == 0
    assert "NOTICE: No missing store files to restore." in out
    status, out, _ = cli("fetch", "--missing", "--json")
    assert status == 0
    assert json.loads(out)["cards"] == []


@pytest.mark.usefixtures("stored")
def test_missing_network_failure_is_retry(
    cli: Run, fake_http: FakeHttp
) -> None:
    fake_http.routes[ARXIV_PDF] = NetworkError("Request failed: offline.")
    status, out, _ = cli("fetch", "--missing", "--json")
    assert status == 1
    (item,) = json.loads(out)["cards"]
    assert item["outcome"] == "retry"
    assert item["restored"] == []
    assert "offline" in item["notes"][0]
