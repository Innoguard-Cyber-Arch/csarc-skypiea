import json

import pytest
from conftest import (
    ARXIV_ID,
    ARXIV_LOOKUP,
    CLOSED_DOI,
    PUBLISHED_DOI,
    FakeHttp,
    recorded,
)

from csarc_skypiea.net import Response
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
