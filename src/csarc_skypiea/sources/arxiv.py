"""The arXiv API: Atom feeds for ID lookups and searches."""

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from urllib.parse import urlencode

from csarc_skypiea.identifiers import parse_arxiv
from csarc_skypiea.net import HttpClient
from csarc_skypiea.sources import Record, SourceError, VersionRecord

API = "https://export.arxiv.org/api/query"
# arXiv asks clients to wait 3 seconds between requests.
INTERVAL_SECONDS = 3.0
_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}
_ABS = re.compile(r"https?://arxiv\.org/abs/(.+)")


class ArxivClient:
    """Query the arXiv API at the request rate that arXiv asks for."""

    def __init__(
        self,
        http: HttpClient,
        *,
        interval: float = INTERVAL_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Use ``http``; wait ``interval`` seconds between requests."""
        self.http = http
        self.interval = interval
        self.sleep = sleep
        self.clock = clock
        self._last: float | None = None

    def lookup(self, arxiv_id: str) -> Record | None:
        """Return the record of one arXiv ID, or None if arXiv has none."""
        records = self._query({"id_list": arxiv_id, "max_results": "1"})
        return records[0] if records else None

    def search(self, query: str, limit: int) -> list[Record]:
        """Return up to ``limit`` records that match ``query``."""
        terms = " AND ".join(f"all:{word}" for word in query.split())
        return self._query(
            {"search_query": terms, "start": "0", "max_results": str(limit)}
        )

    def _query(self, params: dict[str, str]) -> list[Record]:
        if self._last is not None:
            wait = self.interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        url = f"{API}?{urlencode(params)}"
        response = self.http.get(url, accept="application/atom+xml")
        self._last = self.clock()
        if not response.ok:
            raise SourceError(
                f"arXiv query failed: '{url}' returned HTTP "
                f"{response.status}. Try again later."
            )
        return parse_feed(response.body)


def parse_feed(body: bytes) -> list[Record]:
    """Return the records of an arXiv Atom feed.

    Raises:
        SourceError: The body is not an Atom feed.
    """
    try:
        # The arXiv API is a fixed, trusted host, and Python's expat
        # rejects entity expansion attacks since Python 3.7.1.
        root = ET.fromstring(body)  # noqa: S314
    except ET.ParseError as error:
        raise SourceError(
            f"arXiv response is not valid XML: {error}. Try again later."
        ) from None
    records = []
    for entry in root.findall("atom:entry", _NS):
        record = _entry(entry)
        if record is not None:
            records.append(record)
    return records


def _text(entry: ET.Element, path: str) -> str:
    node = entry.find(path, _NS)
    return " ".join((node.text or "").split()) if node is not None else ""


def _entry(entry: ET.Element) -> Record | None:
    match = _ABS.fullmatch(_text(entry, "atom:id"))
    parsed = parse_arxiv(match.group(1)) if match else None
    if parsed is None:
        return None
    base, version = parsed
    version = version or "v1"
    published = _text(entry, "atom:published")
    year = int(published[:4]) if published[:4].isdigit() else None
    authors = [
        " ".join((n.text or "").split())
        for n in entry.findall("atom:author/atom:name", _NS)
    ]
    identifiers = {"arxiv": base}
    doi = _text(entry, "arxiv:doi")
    if doi:
        identifiers["doi"] = doi.lower()
    pdf_url = None
    for link in entry.findall("atom:link", _NS):
        if link.get("title") == "pdf" and link.get("href"):
            pdf_url = link.get("href")
    return Record(
        title=_text(entry, "atom:title"),
        authors=authors,
        year=year,
        identifiers=identifiers,
        versions=[
            VersionRecord(
                type="preprint",
                label=f"arxiv-{version}",
                identifiers={"arxiv": base + version},
                pdf_url=pdf_url or f"https://arxiv.org/pdf/{base}{version}",
            )
        ],
    )
