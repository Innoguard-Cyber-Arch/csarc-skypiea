"""The interface between a content store and its storage."""

from collections.abc import Iterable
from typing import BinaryIO, Protocol


class Backend(Protocol):
    """Write-once object storage addressed by store keys.

    A backend knows nothing about digests as addresses or classification.
    :class:`csarc_skypiea.store.ContentStore` builds the keys and checks
    levels, so a backend implements only these methods.
    """

    def exists(self, key: str) -> bool:
        """Return whether an object exists at ``key``."""
        ...

    def open(self, key: str) -> BinaryIO:
        """Open the object at ``key`` for binary reading.

        Raises:
            BlobNotFoundError: No object exists at ``key``.
        """
        ...

    def read_range(self, key: str, start: int, length: int) -> bytes:
        """Return up to ``length`` bytes of ``key`` from offset ``start``.

        Fewer bytes come back only when the object ends sooner.

        Raises:
            BlobNotFoundError: No object exists at ``key``.
        """
        ...

    def create(self, key: str, chunks: Iterable[bytes], sha256: str) -> None:
        """Store ``chunks`` as a new object at ``key``.

        The object becomes visible only after its bytes match ``sha256``.

        Raises:
            ObjectExistsError: An object already exists at ``key``. The
                backend leaves it unchanged.
            DigestMismatchError: The bytes do not match ``sha256``. The
                backend stores nothing.
        """
        ...
