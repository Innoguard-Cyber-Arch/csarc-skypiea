"""Original files for the login service.

This is the fifth step of the second milestone of the
``hosted-service-and-public-demo`` ADR (Issue #244); the threat model is
``docs/threat-models/hosted-service.md`` (T8, T9, T11, T13). The rules:

- A file is asked for by its sha256 digest only, and only a digest that a
  card the user may see holds is known (``service_view.Original``). Nothing
  in a request is a path, a store name or a link.
- The audit record is written first (``audit_first``). When it cannot be
  written, nothing is provided.
- A store that makes short-lived links (S3) gives a link that lasts
  :data:`LINK_SECONDS` and the member is sent there. Any other store is
  read through the service: the blob is checked against its digest before
  the first byte is sent, then streamed within the limits of ``Permit``.
- The service holds the read-only key of a store through a reference to a
  secret (``env:`` or ``keychain:``), never in a configuration value. No
  answer, error message or log line repeats a key, a bucket or an endpoint;
  the one place that holds a link is the ``Location`` header of the one
  answer that sends the member to it.
"""

import hashlib
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from csarc_skypiea.service_audit import (
    RESULT_SERVED,
    AuditLog,
    Entry,
    audit_first,
)
from csarc_skypiea.service_limits import KIND_ORIGINAL
from csarc_skypiea.service_view import Original
from csarc_skypiea.store import ContentStore
from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    DigestMismatchError,
    StoreError,
)

LINK_SECONDS = 60
CHUNK_BYTES = 64 * 1024
REASON_CHANGED = "digest-changed"


class UnavailableError(Exception):
    """No store can answer now. The message names nothing about a store."""


class MissingError(Exception):
    """No store has the file, or the file is damaged. The answer is a 404."""


@dataclass(frozen=True)
class Link:
    """The member is sent to ``url``; it lasts :data:`LINK_SECONDS`."""

    url: str


@dataclass(frozen=True)
class Stream:
    """The service reads the blob and sends it.

    Attributes:
        store: The store that holds it.
        digest: The bare hex digest.
        size: The size of the blob, found by reading it.
    """

    store: ContentStore
    digest: str
    size: int


class Stores:
    """The stores of the served workspaces, opened when first needed."""

    def __init__(self, opener: Callable[[str], Sequence[ContentStore]]) -> None:
        """Remember how to open the stores of a workspace.

        Args:
            opener: Returns the opened stores of a workspace in read order;
                it raises ``StoreError`` when none can be opened.
        """
        self._opener = opener
        self._lock = threading.Lock()
        self._opened: dict[str, Sequence[ContentStore]] = {}

    def _stores(self, workspace: str) -> Sequence[ContentStore]:
        with self._lock:
            found = self._opened.get(workspace)
            if found is not None:
                return found
            try:
                opened = self._opener(workspace)
            except StoreError as error:
                raise UnavailableError("The store cannot be opened.") from error
            if not opened:
                raise UnavailableError("The workspace has no store.")
            self._opened[workspace] = opened
            return opened

    def find(self, workspace: str, digest: str) -> ContentStore | None:
        """Return the first store that has the blob, or None.

        Raises:
            UnavailableError: No store could be asked, or all that were asked
                failed.
        """
        failed = 0
        stores = self._stores(workspace)
        for store in stores:
            try:
                if store.has(digest):
                    return store
            except StoreError:
                failed += 1
        if failed == len(stores):
            raise UnavailableError("The stores cannot be asked.")
        return None


def provide(
    log: AuditLog,
    who: str,
    found: Original,
    store: ContentStore,
    check_size: Callable[[int], None] | None = None,
) -> Link | Stream:
    """Write the audit record, then give a link or prepare a stream.

    Args:
        log: The audit chain.
        who: The user name.
        found: The file, as the user may see it.
        store: The store that holds it.
        check_size: Called with the size of a blob that is read here, before
            the record is written; it raises when the answer would be too big.

    Raises:
        MissingError: The blob cannot be found or does not match its digest.
        UnavailableError: The store failed.
        AuditError: The record could not be written; nothing is provided.
    """
    entry = Entry(who, KIND_ORIGINAL, found.digest, found.level, RESULT_SERVED)
    if _makes_links(store):
        # The link is made after the record is written, never before.
        return audit_first(log, entry, lambda: _link(store, found.digest))
    size = _checked_size(store, found.digest)
    if check_size is not None:
        check_size(size)
    return audit_first(log, entry, lambda: Stream(store, found.digest, size))


def _makes_links(store: ContentStore) -> bool:
    """Return whether the store can make short-lived links (S3 stores can)."""
    return callable(getattr(store.backend, "presign", None))


def _link(store: ContentStore, digest: str) -> Link:
    try:
        return Link(store.link(digest, LINK_SECONDS))
    except (StoreError, ValueError) as error:
        raise UnavailableError("The store cannot make a link.") from error


def _checked_size(store: ContentStore, digest: str) -> int:
    try:
        return store.verify(digest)
    except (BlobNotFoundError, DigestMismatchError) as error:
        raise MissingError from error
    except StoreError as error:
        raise UnavailableError("The store cannot be read.") from error


def chunks(stream: Stream) -> Iterator[bytes]:
    """Yield the blob in pieces and check its digest as it goes.

    The digest was checked before the first piece, so a difference here
    means the blob changed in between. The pieces are already sent then;
    the caller gets :class:`~csarc_skypiea.store.errors.DigestMismatchError`
    after the last piece and records it.

    Raises:
        StoreError: The store failed while reading.
    """
    hasher = hashlib.sha256()
    with stream.store.open(stream.digest) as handle:
        while piece := handle.read(CHUNK_BYTES):
            hasher.update(piece)
            yield piece
    if hasher.hexdigest() != stream.digest:
        raise DigestMismatchError("The blob changed while it was sent.")
