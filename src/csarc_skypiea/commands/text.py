"""The ``text`` command: print the extracted text of pages of a source."""

import argparse
from dataclasses import dataclass

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard
from csarc_skypiea.commands.base import Command, Context, add_json_option
from csarc_skypiea.commands.notes import _readable_stores
from csarc_skypiea.extract import KIND, page_name
from csarc_skypiea.sources import SourceError
from csarc_skypiea.store import (
    BlobNotFoundError,
    ContentStore,
    StoreError,
    parse_digest,
)


@dataclass(frozen=True)
class PageText:
    """The text of one page.

    Attributes:
        page: The page number, counted from 1 as in citations.
        text: The text extracted from the page.
    """

    page: int
    text: str


@dataclass(frozen=True)
class TextResult:
    """The pages ``text`` printed.

    Attributes:
        id: The work ID of the card.
        version: The version ID the text belongs to.
        sha256: The recorded digest of the file the text was extracted from.
        pages: The pages in ascending order.
    """

    id: str
    version: str
    sha256: str
    pages: list[PageText]


def parse_pages(spec: str) -> range:
    """Return the page numbers of ``spec``, ``N`` or ``N-M``.

    Raises:
        SourceError: ``spec`` is not a page or a range of pages.
    """
    first, dash, last = spec.partition("-")
    try:
        start = int(first)
        end = int(last) if dash else start
    except ValueError:
        start = end = 0
    if start < 1 or end < start:
        raise SourceError(
            f"Pages '{spec}' are not valid: use a page number such as '3' "
            "or a range such as '3-5', counted from 1."
        )
    return range(start, end + 1)


def _locate(
    cards: list[SourceCard], wanted: str
) -> tuple[SourceCard, str, FileRecord]:
    """Return the card, version ID and recorded file of ``wanted``."""
    for card in cards:
        if wanted in (card.id, card.short):
            versions = [v for v in card.versions_by_priority() if v.files]
            if versions:
                return card, versions[0].id, versions[0].files[0]
            raise SourceError(
                f"Card '{card.id}' has no stored file: nothing to read. "
                "Run 'csarc-skypiea fetch' or 'csarc-skypiea scan' first."
            )
        for version in card.versions:
            if wanted == version.id:
                if version.files:
                    return card, version.id, version.files[0]
                raise SourceError(
                    f"Version '{version.id}' has no stored file: nothing to "
                    "read. Run 'csarc-skypiea fetch' or 'csarc-skypiea scan' "
                    "first."
                )
    raise SourceError(
        f"Card '{wanted}' was not found: no card in 'sources/' has this ID. "
        "Run 'csarc-skypiea inventory' or check the ID."
    )


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the text arguments."""
    parser.add_argument(
        "card", metavar="ID", help="work ID or version ID of the source"
    )
    parser.add_argument(
        "pages",
        metavar="PAGES",
        help="a page such as 3, or a range such as 3-5",
    )
    add_json_option(parser)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Print the extracted text of the pages of a stored source."""
    wanted = parse_pages(args.pages)
    card, version_id, record = _locate(
        CardRepository(ctx.notes).load_all(), args.card
    )
    # The file name comes from the recorded digest and the page number only.
    digest = parse_digest(record.sha256)
    stores = _readable_stores(ctx)
    derived = [
        d for s in stores if (d := s.get_derived(digest, KIND)) is not None
    ]
    if not derived:
        raise SourceError(
            f"Text of '{card.id}' was not found: it is not extracted yet. "
            f"Run 'csarc-skypiea extract {card.id}' first."
        )
    count = max(len(d.files) for d in derived)
    missing = [n for n in wanted if n > count]
    if missing:
        raise SourceError(
            f"Page {missing[0]} of '{card.id}' does not exist: the text has "
            f"{count} pages. Ask for a page from 1 to {count}, or run "
            f"'csarc-skypiea extract {card.id}' if the file changed."
        )
    pages = []
    for number in wanted:
        text = _read_page(stores, digest, number)
        pages.append(PageText(number, text))
    result = TextResult(card.id, version_id, record.sha256, pages)
    if args.json:
        ctx.json(result)
        return 0
    for page in pages:
        if len(pages) > 1:
            ctx.out(f"--- page {page.page} ---")
        ctx.out(page.text)
    return 0


def _read_page(stores: list[ContentStore], digest: str, number: int) -> str:
    for store in stores:
        try:
            return store.read_derived(digest, KIND, page_name(number)).decode(
                "utf-8"
            )
        except BlobNotFoundError:
            continue
    raise StoreError(
        f"Page {number} is missing from every store: its text file is gone. "
        "Run 'csarc-skypiea extract' after you restore the store."
    )


COMMAND = Command(
    "text",
    "print the extracted text of pages of a source",
    configure,
    run,
)
