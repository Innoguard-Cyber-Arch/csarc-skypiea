"""A size-limited local cache for blobs read from remote stores.

Blobs keep their store keys below the cache folder. Every read checks the
sha256 of the cached file, so a damaged copy is fetched again instead of
being used. When the cache grows past its limit, the blobs read longest
ago are removed first.
"""

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import BinaryIO

from csarc_skypiea.store.addressing import (
    blob_key,
    hash_chunks,
    parse_digest,
    read_chunks,
)
from csarc_skypiea.store.content import ContentStore
from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    DigestMismatchError,
    StoreError,
)
from csarc_skypiea.store.local import READ_ONLY, LocalBackend

type Opener = Callable[[], BinaryIO]


class CacheLimitError(StoreError):
    """A blob is larger than the whole cache."""


class BlobCache:
    """Cached copies of remote blobs, limited to ``max_bytes`` in total."""

    def __init__(self, root: Path, max_bytes: int) -> None:
        """Use ``root`` as the cache folder; create it on first write."""
        if max_bytes < 1:
            raise ValueError(
                f"Cache limit {max_bytes} is not valid: use 1 byte or more."
            )
        self.root = root
        self.max_bytes = max_bytes

    def path(self, digest: str) -> Path:
        """Return where the cache keeps ``digest``."""
        return self.root.joinpath(*blob_key(digest).split("/"))

    def get(self, digest: str, opener: Opener) -> Path:
        """Return a checked local copy of ``digest``.

        A cached copy is used only if its sha256 matches; otherwise it is
        removed and the blob is read again with ``opener``.

        Raises:
            CacheLimitError: The blob is larger than the cache limit.
            DigestMismatchError: The fetched bytes do not match.
        """
        bare = parse_digest(digest)
        target = self.path(bare)
        if target.is_file():
            with target.open("rb") as handle:
                actual, _ = hash_chunks(read_chunks(handle))
            if actual == bare:
                os.utime(target)
                return target
            target.chmod(0o644)
            target.unlink()
        self._fetch(bare, target, opener)
        self.evict(keep=target)
        return target

    def _fetch(self, bare: str, target: Path, opener: Opener) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            digest = hashlib.sha256()
            size = 0
            with os.fdopen(handle, "wb") as out, opener() as source:
                for chunk in read_chunks(source):
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise CacheLimitError(
                            f"Blob 'sha256:{bare}' was not cached: it is "
                            f"larger than the cache limit of {self.max_bytes} "
                            "bytes. Raise 'max_bytes' in the [cache] table."
                        )
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != bare:
                raise DigestMismatchError(
                    f"Blob 'sha256:{bare}' was not cached: the store sent "
                    f"bytes with sha256 '{digest.hexdigest()}'. Run "
                    "'csarc-skypiea store verify' on that store."
                )
            os.chmod(temporary, READ_ONLY)
            os.replace(temporary, target)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)

    def entries(self) -> list[Path]:
        """Return the cached blobs, the one read longest ago first."""
        folder = self.root / "blobs"
        if not folder.is_dir():
            return []
        files = [
            p
            for p in folder.rglob("*")
            if p.is_file() and not p.name.startswith(".")
        ]
        return sorted(files, key=lambda p: p.stat().st_mtime)

    def usage(self) -> int:
        """Return the bytes the cache holds."""
        return sum(p.stat().st_size for p in self.entries())

    def evict(self, keep: Path | None = None) -> list[Path]:
        """Remove the oldest blobs until the cache fits its limit.

        Args:
            keep: A blob to keep even if it is the oldest, such as the one
                just read.

        Returns:
            The removed files.
        """
        entries = self.entries()
        total = sum(p.stat().st_size for p in entries)
        removed = []
        for path in entries:
            if total <= self.max_bytes:
                break
            if path == keep:
                continue
            total -= path.stat().st_size
            path.chmod(0o644)
            path.unlink()
            removed.append(path)
        return removed


def local_copy(
    stores: Sequence[ContentStore], cache: BlobCache, digest: str
) -> tuple[Path, ContentStore]:
    """Return a checked local file for ``digest`` and the store it came from.

    Stores are searched in configuration order. A blob in a local store is
    checked and used where it is; a blob in a remote store goes through
    ``cache``.

    Raises:
        BlobNotFoundError: No store has the blob.
        DigestMismatchError: A stored copy does not match its digest.
    """
    bare = parse_digest(digest)
    for store in stores:
        if not store.has(bare):
            continue
        if isinstance(store.backend, LocalBackend):
            store.verify(bare)
            return store.backend.path(blob_key(bare)), store
        return cache.get(bare, lambda store=store: store.open(bare)), store
    raise BlobNotFoundError(
        f"Blob 'sha256:{bare}' is missing: no store that was searched has "
        "it. Run 'csarc-skypiea store put' first."
    )
