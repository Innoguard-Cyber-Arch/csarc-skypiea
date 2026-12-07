"""The OpenAlex works API.

Requests send no ``mailto`` and no API key: OpenAlex does not require them,
and this package sends no personal data.
"""

import json
from typing import Any
from urllib.parse import quote

from csarc_skypiea.identifiers import parse_arxiv
from csarc_skypiea.net import HttpClient
from csarc_skypiea.sources import Record, SourceError, VersionRecord

API = "https://api.openalex.org/works/"
_VERSIONS = {"publishedVersion": "published", "acceptedVersion": "accepted"}


class OpenAlexClient:
    """Look up works in OpenAlex."""

    def __init__(self, http: HttpClient) -> None:
        """Use ``http`` for requests."""
        self.http = http

    def lookup_doi(self, doi: str) -> Record | None:
        """Return the work with ``doi``, or None if OpenAlex has none."""
        url = API + "doi:" + quote(doi, safe="/")
        response = self.http.get(url, accept="application/json")
        if response.status == 404:
            return None
        if not response.ok:
            raise SourceError(
                f"OpenAlex lookup failed: '{url}' returned HTTP "
                f"{response.status}. Try again later."
            )
        try:
            data = json.loads(response.body)
        except ValueError as error:
            raise SourceError(
                f"OpenAlex response is not valid JSON: {error}. Try again "
                "later."
            ) from None
        return parse_work(data)


def parse_work(data: dict[str, Any]) -> Record:
    """Return the record of one OpenAlex work."""
    ids = data.get("ids") or {}
    identifiers: dict[str, str] = {}
    if openalex := ids.get("openalex") or data.get("id"):
        identifiers["openalex"] = openalex.rsplit("/", 1)[-1]
    doi = _doi(ids.get("doi") or data.get("doi"))
    arxiv = None
    if doi and doi.startswith("10.48550/arxiv."):
        arxiv = parse_arxiv(doi.removeprefix("10.48550/arxiv."))
        doi = None
    if doi:
        identifiers["doi"] = doi
    locations = data.get("locations") or []
    if arxiv is None:
        arxiv = _arxiv_from(ids.get("arxiv"), locations)
    if arxiv is not None:
        identifiers["arxiv"] = arxiv[0]
    versions = []
    for location in locations:
        kind = _VERSIONS.get(location.get("version") or "")
        if kind is None or any(v.label == kind for v in versions):
            continue
        pdf = location.get("pdf_url") if location.get("is_oa") else None
        versions.append(
            VersionRecord(
                type=kind,
                label=kind,
                identifiers={"doi": doi} if doi else {},
                pdf_url=pdf,
            )
        )
    if doi and not versions:
        versions.append(
            VersionRecord("published", "published", {"doi": doi}, None)
        )
    authors = [
        a["author"]["display_name"]
        for a in data.get("authorships") or []
        if (a.get("author") or {}).get("display_name")
    ]
    year = data.get("publication_year")
    return Record(
        title=" ".join(
            (data.get("title") or data.get("display_name") or "").split()
        ),
        authors=authors,
        year=year if isinstance(year, int) else None,
        identifiers=identifiers,
        versions=versions,
    )


def _doi(value: str | None) -> str | None:
    if not value:
        return None
    return value.lower().removeprefix("https://doi.org/")


def _arxiv_from(
    value: str | None, locations: list[dict[str, Any]]
) -> tuple[str, str | None] | None:
    urls = [value] if value else []
    urls += [loc.get("landing_page_url") or "" for loc in locations]
    for url in urls:
        for prefix in ("https://arxiv.org/abs/", "http://arxiv.org/abs/"):
            if (
                url
                and url.startswith(prefix)
                and (parsed := parse_arxiv(url.removeprefix(prefix)))
            ):
                return parsed
    return None
