"""Extract the full text of stored PDFs, one file per page.

Text extraction uses pypdf (BSD-3-Clause), a pure-Python library in the
optional ``pdf`` extra. The text goes to ``derived/<sha256>/text/`` as
``page-0001.txt``, ``page-0002.txt``, and so on, so page numbers in
citations match the PDF pages.
"""

import io
from collections.abc import Sequence
from dataclasses import dataclass

from csarc_skypiea.store import ContentStore, DerivedSet, StoreError, ToolInfo

KIND = "text"
TOOL_NAME = "pypdf"


class ExtractError(StoreError):
    """Text extraction is not available or failed for one file."""


def page_name(number: int) -> str:
    """Return the file name of page ``number``, counted from 1."""
    return f"page-{number:04d}.txt"


def extractor_tool() -> ToolInfo:
    """Return the extraction tool and its version.

    Raises:
        ExtractError: pypdf is not installed.
    """
    try:
        import pypdf
    except ImportError:
        raise ExtractError(
            "Text extraction is not available: the 'pdf' extra is not "
            "installed. Run 'uv sync --extra pdf' or install "
            "'csarc-skypiea[pdf]'."
        ) from None
    return ToolInfo(TOOL_NAME, pypdf.__version__)


def extract_pages(data: bytes) -> list[str]:
    """Return the text of each page of a PDF.

    Raises:
        ExtractError: pypdf is missing or cannot read the PDF.
    """
    extractor_tool()
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        return [page.extract_text() or "" for page in reader.pages]
    except (PyPdfError, ValueError, KeyError, TypeError) as error:
        raise ExtractError(
            f"PDF text extraction failed: {error}. Check that the file is a "
            "readable PDF."
        ) from None


@dataclass(frozen=True)
class ExtractResult:
    """The outcome of extracting one stored file."""

    digest: str
    pages: int
    created: bool


def extract_file(
    digest: str, stores: Sequence[ContentStore], *, level: str
) -> ExtractResult:
    """Extract one blob into every store in ``stores`` that has it.

    Raises:
        ExtractError: No store has the blob, or extraction failed.
    """
    holders = [s for s in stores if s.has(digest)]
    if not holders:
        raise ExtractError(
            f"Blob '{digest}' was not extracted: no primary store has it. "
            "Run 'csarc-skypiea fetch' or 'csarc-skypiea scan' first."
        )
    existing = [s.get_derived(digest, KIND) for s in holders]
    done = [d for d in existing if d is not None]
    if len(done) == len(existing):
        return ExtractResult(digest, len(done[0].files), created=False)
    tool = extractor_tool()
    pages = extract_pages(holders[0].read_bytes(digest))
    files = {
        page_name(n): text.encode("utf-8") for n, text in enumerate(pages, 1)
    }
    if not files:
        files = {page_name(1): b""}
    created = False
    for store, derived in zip(holders, existing, strict=True):
        if derived is None:
            result: DerivedSet = store.put_derived(
                digest, KIND, files, tool=tool, level=level
            )
            created = created or result.created
    return ExtractResult(digest, len(files), created)
