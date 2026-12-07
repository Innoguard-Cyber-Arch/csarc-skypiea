"""Content-addressed storage with classification limits."""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from csarc_skypiea.store.addressing import (
    DIGEST_PREFIX,
    PROVENANCE_NAME,
    blob_key,
    check_name,
    derived_key,
    hash_chunks,
    parse_digest,
    read_chunks,
)
from csarc_skypiea.store.backend import Backend
from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    ClassificationError,
    DerivedConflictError,
    DigestMismatchError,
    InvalidAddressError,
    ObjectExistsError,
    UnsupportedStoreError,
)

PROVENANCE_SCHEMA = 1


@dataclass(frozen=True)
class Classification:
    """The ordered confidentiality levels of a workspace, lowest first."""

    levels: tuple[str, ...]

    def __post_init__(self) -> None:
        """Reject an empty level list."""
        if not self.levels:
            raise ValueError(
                "Classification is empty: a workspace needs at least one "
                "level. Add a level to 'classification'."
            )

    @property
    def highest(self) -> str:
        """Return the highest level."""
        return self.levels[-1]

    def rank(self, level: str) -> int:
        """Return the position of ``level``; higher is more confidential.

        Raises:
            ClassificationError: ``level`` is not a level of the workspace.
        """
        try:
            return self.levels.index(level)
        except ValueError:
            known = ", ".join(f"'{lv}'" for lv in self.levels)
            raise ClassificationError(
                f"Level '{level}' is unknown: the workspace levels are "
                f"{known}. Use one of these levels."
            ) from None


@dataclass(frozen=True)
class ToolInfo:
    """The tool and version that produced derived files."""

    name: str
    version: str

    def __post_init__(self) -> None:
        """Reject an empty tool name or version."""
        if not self.name or not self.version:
            raise ValueError(
                "Tool information is incomplete: derived files need a tool "
                "name and version. Pass both values."
            )


@dataclass(frozen=True)
class PutResult:
    """The outcome of one blob write.

    Attributes:
        digest: The bare hex sha256 digest.
        size: The size in bytes.
        created: False if the store already had a verified copy.
        store: The store name.
    """

    digest: str
    size: int
    created: bool
    store: str

    @property
    def address(self) -> str:
        """Return the digest as ``sha256:<hex>``."""
        return DIGEST_PREFIX + self.digest


@dataclass(frozen=True)
class DerivedFile:
    """One file of a derived set."""

    name: str
    sha256: str
    size: int


@dataclass(frozen=True)
class DerivedSet:
    """Files derived from one blob by one tool, with their provenance."""

    source: str
    kind: str
    level: str
    tool: ToolInfo
    files: tuple[DerivedFile, ...]
    created: bool = False

    def provenance(self) -> dict[str, object]:
        """Return the provenance record as JSON-ready data."""
        return {
            "schema": PROVENANCE_SCHEMA,
            "source": DIGEST_PREFIX + self.source,
            "kind": self.kind,
            "level": self.level,
            "tool": {"name": self.tool.name, "version": self.tool.version},
            "files": {
                f.name: {"sha256": f.sha256, "size": f.size} for f in self.files
            },
        }

    def same_content(self, other: DerivedSet) -> bool:
        """Return whether both sets have the same record."""
        return self.provenance() == other.provenance()


class ContentStore:
    """A sha256-addressed store over one backend.

    Blobs never change after a write. Every write checks the level limit
    first, then the digest before and after the write.
    """

    def __init__(
        self,
        name: str,
        backend: Backend,
        classification: Classification,
        max_level: str,
    ) -> None:
        """Create a store that accepts levels up to ``max_level``."""
        classification.rank(max_level)
        self.name = name
        self.backend = backend
        self.classification = classification
        self.max_level = max_level

    # Classification.

    def resolve_level(self, level: str | None) -> str:
        """Return ``level``, or the highest level when it is unlabeled."""
        return self.classification.highest if level is None else level

    def check_level(self, level: str | None) -> str:
        """Return the resolved level if this store accepts it.

        Raises:
            ClassificationError: The level is unknown or above the limit.
        """
        resolved = self.resolve_level(level)
        rank = self.classification.rank(resolved)
        if rank > self.classification.rank(self.max_level):
            raise ClassificationError(
                f"Store '{self.name}' refused level '{resolved}': its limit "
                f"is '{self.max_level}'. Use a store that accepts "
                f"'{resolved}'."
            )
        return resolved

    # Blobs.

    def has(self, digest: str) -> bool:
        """Return whether the store has a blob for ``digest``."""
        return self.backend.exists(blob_key(digest))

    def open(self, digest: str) -> BinaryIO:
        """Open a blob for binary reading without a digest check.

        Raises:
            BlobNotFoundError: The store has no such blob.
        """
        return self.backend.open(blob_key(digest))

    def read_range(self, digest: str, start: int, length: int) -> bytes:
        """Return part of a blob without a digest check.

        A part cannot be checked against the digest of the whole blob; run
        :meth:`verify` to check the blob itself.

        Raises:
            BlobNotFoundError: The store has no such blob.
            ValueError: ``start`` is negative or ``length`` is below 1.
        """
        return self.backend.read_range(blob_key(digest), start, length)

    def link(self, digest: str, expires: int) -> str:
        """Return a short-lived URL to read a blob, Range requests included.

        Raises:
            UnsupportedStoreError: The backend cannot make links, for
                example a local folder.
            ValueError: ``expires`` is outside what the backend allows.
        """
        presign = getattr(self.backend, "presign", None)
        if presign is None:
            raise UnsupportedStoreError(
                f"Store '{self.name}' cannot make links: only S3 stores "
                "can. Read the blob from the store instead."
            )
        return str(presign(blob_key(digest), expires))

    def read_bytes(self, digest: str) -> bytes:
        """Return the bytes of a blob after a digest check.

        Raises:
            BlobNotFoundError: The store has no such blob.
            DigestMismatchError: The stored bytes do not match.
        """
        bare = parse_digest(digest)
        with self.open(bare) as handle:
            data = handle.read()
        actual, _ = hash_chunks([data])
        if actual != bare:
            raise self._corrupt(bare, actual)
        return data

    def verify(self, digest: str) -> int:
        """Check that a stored blob matches its digest; return its size.

        Raises:
            BlobNotFoundError: The store has no such blob.
            DigestMismatchError: The stored bytes do not match.
        """
        bare = parse_digest(digest)
        with self.open(bare) as handle:
            actual, size = hash_chunks(read_chunks(handle))
        if actual != bare:
            raise self._corrupt(bare, actual)
        return size

    def put_bytes(
        self, data: bytes, *, level: str | None, sha256: str | None = None
    ) -> PutResult:
        """Store ``data`` as a blob.

        Args:
            data: The blob content.
            level: The blob level. ``None`` means the highest level.
            sha256: The expected digest, if the caller knows it.

        Raises:
            ClassificationError: The level is unknown or above the limit.
            DigestMismatchError: ``data`` does not match ``sha256``, or an
                existing copy is corrupt.
        """
        self.check_level(level)
        actual, size = hash_chunks([data])
        return self._put(actual, size, sha256, lambda: iter([data]))

    def put_file(
        self, path: Path, *, level: str | None, sha256: str | None = None
    ) -> PutResult:
        """Store the file at ``path`` as a blob.

        Arguments and errors are as for :meth:`put_bytes`.
        """
        self.check_level(level)
        with path.open("rb") as handle:
            actual, size = hash_chunks(read_chunks(handle))

        def chunks() -> Iterator[bytes]:
            with path.open("rb") as handle:
                yield from read_chunks(handle)

        return self._put(actual, size, sha256, chunks)

    def _put(
        self,
        actual: str,
        size: int,
        expected: str | None,
        chunks: Callable[[], Iterable[bytes]],
    ) -> PutResult:
        if expected is not None and parse_digest(expected) != actual:
            raise DigestMismatchError(
                f"Write to store '{self.name}' was refused: the content has "
                f"sha256 '{actual}', not '{parse_digest(expected)}'. Check "
                "the file and the expected digest."
            )
        key = blob_key(actual)
        if self.backend.exists(key):
            self.verify(actual)
            return PutResult(actual, size, created=False, store=self.name)
        try:
            self.backend.create(key, chunks(), actual)
        except ObjectExistsError:
            # A concurrent writer stored it first; accept a valid copy.
            self.verify(actual)
            return PutResult(actual, size, created=False, store=self.name)
        self.verify(actual)
        return PutResult(actual, size, created=True, store=self.name)

    # Derived files.

    def put_derived(
        self,
        source: str,
        kind: str,
        files: Mapping[str, bytes],
        *,
        tool: ToolInfo,
        level: str | None,
    ) -> DerivedSet:
        """Store files derived from the blob ``source``.

        The set goes to ``derived/<source>/<kind>/`` with a
        ``provenance.json`` record of the tool and its version. A set never
        changes; an identical second write returns the existing set.

        Raises:
            BlobNotFoundError: The store has no blob for ``source``.
            ClassificationError: The level is unknown or above the limit.
            DerivedConflictError: The set exists with different content.
            InvalidAddressError: A kind or file name is not valid.
        """
        resolved = self.check_level(level)
        bare = parse_digest(source)
        check_name(kind, "kind")
        if not files:
            raise InvalidAddressError(
                f"Derived set '{kind}' is empty: a set needs at least one "
                "file. Pass the derived files."
            )
        if not self.has(bare):
            raise BlobNotFoundError(
                f"Derived files for '{DIGEST_PREFIX}{bare}' were refused: "
                f"store '{self.name}' has no such blob. Store the source "
                "blob first."
            )
        entries = []
        for name, data in files.items():
            if check_name(name, "file name") == PROVENANCE_NAME:
                raise InvalidAddressError(
                    f"The file name '{name}' is reserved: the store writes "
                    "the provenance record there. Rename the file."
                )
            digest, size = hash_chunks([data])
            entries.append(DerivedFile(name, digest, size))
        wanted = DerivedSet(bare, kind, resolved, tool, tuple(entries))
        existing = self.get_derived(bare, kind)
        if existing is not None:
            if not existing.same_content(wanted):
                raise self._conflict(bare, kind)
            return existing
        for entry in entries:
            self._put_derived_file(bare, kind, entry, files[entry.name])
        record = json.dumps(wanted.provenance(), indent=2, sort_keys=True)
        payload = (record + "\n").encode()
        digest, _ = hash_chunks([payload])
        key = derived_key(bare, kind, PROVENANCE_NAME)
        try:
            self.backend.create(key, iter([payload]), digest)
        except ObjectExistsError:
            existing = self.get_derived(bare, kind)
            if existing is None or not existing.same_content(wanted):
                raise self._conflict(bare, kind) from None
            return existing
        return DerivedSet(
            bare, kind, resolved, tool, tuple(entries), created=True
        )

    def get_derived(self, source: str, kind: str) -> DerivedSet | None:
        """Return the derived set, or None if it has no provenance record."""
        bare = parse_digest(source)
        key = derived_key(bare, kind, PROVENANCE_NAME)
        if not self.backend.exists(key):
            return None
        with self.backend.open(key) as handle:
            try:
                record = json.load(handle)
                tool = ToolInfo(
                    record["tool"]["name"], record["tool"]["version"]
                )
                files = tuple(
                    DerivedFile(name, info["sha256"], info["size"])
                    for name, info in record["files"].items()
                )
                return DerivedSet(
                    bare, record["kind"], record["level"], tool, files
                )
            except KeyError, TypeError, AttributeError, ValueError:
                raise DigestMismatchError(
                    f"Provenance record '{key}' is corrupt: it is not a "
                    "valid record. Restore it from another store."
                ) from None

    def read_derived(self, source: str, kind: str, name: str) -> bytes:
        """Return one derived file after a check against its record.

        Raises:
            BlobNotFoundError: The set or the file does not exist.
            DigestMismatchError: The stored bytes do not match the record.
        """
        derived = self.get_derived(source, kind)
        files = derived.files if derived is not None else ()
        entry = next((f for f in files if f.name == name), None)
        key = derived_key(source, kind, name)
        if entry is None:
            raise BlobNotFoundError(
                f"Derived file '{key}' is missing: store '{self.name}' has "
                "no record of it. Create the derived set first."
            )
        with self.backend.open(key) as handle:
            data = handle.read()
        actual, _ = hash_chunks([data])
        if actual != entry.sha256:
            raise DigestMismatchError(
                f"Derived file '{key}' is corrupt: it has sha256 '{actual}', "
                f"not '{entry.sha256}'. Restore it from another store."
            )
        return data

    def _put_derived_file(
        self, source: str, kind: str, entry: DerivedFile, data: bytes
    ) -> None:
        key = derived_key(source, kind, entry.name)
        try:
            self.backend.create(key, iter([data]), entry.sha256)
        except ObjectExistsError:
            # A partial earlier write left the file; keep it only if equal.
            with self.backend.open(key) as handle:
                actual, _ = hash_chunks(read_chunks(handle))
            if actual != entry.sha256:
                raise self._conflict(source, kind) from None

    def _corrupt(self, digest: str, actual: str) -> DigestMismatchError:
        return DigestMismatchError(
            f"Blob '{DIGEST_PREFIX}{digest}' in store '{self.name}' is "
            f"corrupt: its bytes have sha256 '{actual}'. Restore it from "
            "another store."
        )

    def _conflict(self, source: str, kind: str) -> DerivedConflictError:
        return DerivedConflictError(
            f"Derived set '{kind}' for '{DIGEST_PREFIX}{source}' was "
            f"refused: store '{self.name}' already has it with different "
            "content, and derived sets never change. Keep the existing set."
        )
