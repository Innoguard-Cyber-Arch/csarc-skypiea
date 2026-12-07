"""Parse the identifiers that ``intake`` accepts.

An input is a DOI, an arXiv ID, or a URL. Links to ``doi.org`` and
``arxiv.org`` resolve to the DOI or arXiv ID they contain.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

_DOI = re.compile(r"10\.\d{4,9}/\S+")
_ARXIV_NEW = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?")
_ARXIV_OLD = re.compile(r"([a-z-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?")
_ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(.+)", re.IGNORECASE)


class IdentifierError(ValueError):
    """An input is not a DOI, an arXiv ID, or a URL."""


@dataclass(frozen=True)
class Identifier:
    """One parsed input.

    Attributes:
        kind: ``doi``, ``arxiv``, or ``url``.
        value: The DOI in lower case, the arXiv ID without its version, or
            the URL.
        version: The arXiv version, for example ``v2``, if the input had one.
    """

    kind: str
    value: str
    version: str | None = None


def normalize_doi(text: str) -> str:
    """Return a DOI in lower case without a ``doi:`` or resolver prefix."""
    text = text.strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
    return text.lower()


def parse_arxiv(text: str) -> tuple[str, str | None] | None:
    """Return the arXiv ID and version in ``text``, or None."""
    text = text.strip().removeprefix("arXiv:").removeprefix("arxiv:")
    for pattern in (_ARXIV_NEW, _ARXIV_OLD):
        if match := pattern.fullmatch(text):
            return match.group(1), match.group(2)
    return None


def parse_identifier(text: str) -> Identifier:
    """Parse one ``intake`` input.

    Raises:
        IdentifierError: The input is none of the accepted forms.
    """
    text = text.strip()
    if text.startswith(("http://", "https://")):
        return _parse_url(text)
    if text.lower().startswith("doi:") or _DOI.fullmatch(text):
        return _from_doi(normalize_doi(text), text)
    if parsed := parse_arxiv(text):
        return Identifier("arxiv", *parsed)
    raise IdentifierError(
        f"Input '{text}' is not recognized: it is not a DOI, an arXiv ID, "
        "or an http or https URL. Pass one of these forms."
    )


def _from_doi(doi: str, original: str) -> Identifier:
    if not _DOI.fullmatch(doi):
        raise IdentifierError(
            f"Input '{original}' is not a valid DOI: a DOI starts with "
            "'10.' and has a '/'. Correct the DOI."
        )
    if (match := _ARXIV_DOI.fullmatch(doi)) and (
        parsed := parse_arxiv(match.group(1))
    ):
        return Identifier("arxiv", *parsed)
    return Identifier("doi", doi)


def _parse_url(url: str) -> Identifier:
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path
    if host in ("doi.org", "dx.doi.org") and len(path) > 1:
        return _from_doi(normalize_doi(path[1:]), url)
    if host in ("arxiv.org", "export.arxiv.org"):
        for prefix in ("/abs/", "/pdf/"):
            if path.startswith(prefix):
                rest = path[len(prefix) :].removesuffix(".pdf")
                if parsed := parse_arxiv(rest):
                    return Identifier("arxiv", *parsed)
    return Identifier("url", url)
