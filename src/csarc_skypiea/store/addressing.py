"""Store keys shared by every backend.

Every backend uses the same keys, so a blob has one address in a local
folder and in S3-compatible storage:

- ``blobs/sha256/<first two hex digits>/<full hex digest>``
- ``derived/<source hex digest>/<kind>/<name>``
"""

import hashlib
import re
from collections.abc import Iterable, Iterator
from typing import BinaryIO

from csarc_skypiea.store.errors import InvalidAddressError

DIGEST_PREFIX = "sha256:"
CHUNK_SIZE = 1024 * 1024
PROVENANCE_NAME = "provenance.json"
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def parse_digest(text: str) -> str:
    """Return the bare lower-case hex digest from ``text``.

    ``text`` is a 64-digit hex digest, with or without ``sha256:``.

    Raises:
        InvalidAddressError: ``text`` is not a sha256 digest.
    """
    bare = text.removeprefix(DIGEST_PREFIX).lower()
    if not _HEX_DIGEST.fullmatch(bare):
        raise InvalidAddressError(
            f"Digest '{text}' is not valid: a digest has 64 hex digits. "
            "Pass a sha256 digest, for example 'sha256:<64 hex digits>'."
        )
    return bare


def check_name(name: str, what: str) -> str:
    """Return ``name`` if it is a safe single path segment.

    Raises:
        InvalidAddressError: ``name`` is empty, too long, or unsafe.
    """
    if not _NAME.fullmatch(name) or ".." in name:
        raise InvalidAddressError(
            f"The {what} '{name}' is not valid: use 1 to 128 letters, "
            "digits, '.', '_', or '-', and start with a letter or digit. "
            f"Rename the {what}."
        )
    return name


def blob_key(digest: str) -> str:
    """Return the key of the blob addressed by ``digest``."""
    bare = parse_digest(digest)
    return f"blobs/sha256/{bare[:2]}/{bare}"


def derived_prefix(source: str, kind: str) -> str:
    """Return the key prefix of one derived set."""
    return f"derived/{parse_digest(source)}/{check_name(kind, 'kind')}"


def derived_key(source: str, kind: str, name: str) -> str:
    """Return the key of one derived file."""
    return f"{derived_prefix(source, kind)}/{check_name(name, 'file name')}"


def read_chunks(handle: BinaryIO) -> Iterator[bytes]:
    """Yield ``handle`` in chunks of :data:`CHUNK_SIZE` bytes."""
    while chunk := handle.read(CHUNK_SIZE):
        yield chunk


def hash_chunks(chunks: Iterable[bytes]) -> tuple[str, int]:
    """Return the hex sha256 digest and the size of ``chunks``."""
    digest = hashlib.sha256()
    size = 0
    for chunk in chunks:
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size
