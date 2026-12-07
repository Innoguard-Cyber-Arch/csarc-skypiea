"""A backend in a local folder."""

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    DigestMismatchError,
    InvalidAddressError,
    ObjectExistsError,
)

READ_ONLY = 0o444


class LocalBackend:
    """Store objects as read-only files below one root folder."""

    def __init__(self, root: Path) -> None:
        """Use ``root`` as the store folder; create it on first write."""
        self.root = root

    def path(self, key: str) -> Path:
        """Return the file path of ``key``.

        Raises:
            InvalidAddressError: ``key`` would leave the root folder.
        """
        parts = key.split("/")
        if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
            raise InvalidAddressError(
                f"Store key '{key}' is not valid: it has an empty, hidden, "
                "or parent segment. Build keys with the addressing module."
            )
        return self.root.joinpath(*parts)

    def exists(self, key: str) -> bool:
        """Return whether an object exists at ``key``."""
        return self.path(key).is_file()

    def open(self, key: str) -> BinaryIO:
        """Open the object at ``key`` for binary reading."""
        try:
            return self.path(key).open("rb")
        except FileNotFoundError:
            raise BlobNotFoundError(
                f"Object '{key}' is missing: the store at '{self.root}' has "
                "no such file. Add the file to the store first."
            ) from None

    def read_range(self, key: str, start: int, length: int) -> bytes:
        """Return up to ``length`` bytes of ``key`` from offset ``start``."""
        if start < 0 or length < 1:
            raise ValueError(
                f"Range start {start}, length {length} is not valid: use a "
                "start of 0 or more and a length of 1 or more."
            )
        with self.open(key) as handle:
            handle.seek(start)
            return handle.read(length)

    def create(self, key: str, chunks: Iterable[bytes], sha256: str) -> None:
        """Write a new read-only file at ``key``; never replace one."""
        target = self.path(key)
        if target.exists():
            raise self._exists(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            digest = hashlib.sha256()
            with os.fdopen(handle, "wb") as out:
                for chunk in chunks:
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if digest.hexdigest() != sha256:
                raise DigestMismatchError(
                    f"Write of '{key}' was refused: the bytes have sha256 "
                    f"'{digest.hexdigest()}', not '{sha256}'. Check that the "
                    "source file did not change during the write."
                )
            os.chmod(temporary, READ_ONLY)
            try:
                # A hard link creates the name atomically and fails if the
                # name exists, so a concurrent writer can never be replaced.
                os.link(temporary, target)
            except FileExistsError:
                raise self._exists(key) from None
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)

    def _exists(self, key: str) -> ObjectExistsError:
        return ObjectExistsError(
            f"Write of '{key}' was refused: an object already exists there "
            "and store objects never change. Verify the existing object."
        )
