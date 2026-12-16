"""Copy the blobs that a RAG sync manifest lists into a local folder.

The RAG service reads full text only from a local folder laid out like a
local store: ``blobs/sha256/<first two>/<digest>``. The team store is
often an S3 compatible bucket, so ``store mirror`` copies the blobs that
the ``sources`` knowledge bases of a manifest list from the workspace
stores into such a folder (Issue #73).

Only listed blobs are read; the bucket is never listed. Each blob goes
through :func:`csarc_skypiea.store.local_copy`, so remote blobs use the
blob cache, and is written with :class:`csarc_skypiea.store.LocalBackend`:
a temporary file, a sha256 check, then an atomic link, so the folder never
holds a half-written blob. A blob that fails does not stop the others,
and a second run copies only the blobs that are still missing. Files that
the manifest does not list are kept and only counted.
"""

import hashlib
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from csarc_skypiea.config import Workspace
from csarc_skypiea.net import NetworkError
from csarc_skypiea.rag import READABLE_SCHEMAS, ManifestError
from csarc_skypiea.store import (
    DIGEST_PREFIX,
    BlobCache,
    ContentStore,
    LocalBackend,
    StoreError,
    blob_key,
    local_copy,
)

CHUNK = 1024 * 1024
SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
BLOBS = Path("blobs") / "sha256"


@dataclass(frozen=True)
class ListedBlob:
    """One full-text blob that a ``sources`` knowledge base lists.

    Attributes:
        address: The ``sha256:<hex>`` address of the blob.
        level: The level of the document; for a schema 1 manifest, the
            manifest ``max_level``.
    """

    address: str
    level: str


@dataclass(frozen=True)
class CopiedBlob:
    """One blob that the mirror copied into the folder."""

    address: str
    store: str


@dataclass(frozen=True)
class FailedBlob:
    """One blob that the mirror could not copy, and why."""

    address: str
    error: str


@dataclass(frozen=True)
class MirrorResult:
    """What ``store mirror`` did.

    Attributes:
        folder: The folder the blobs were copied into.
        listed: How many distinct blobs the manifest lists.
        copied: The blobs copied in this run.
        present: How many listed blobs were already in the folder; each
            was checked against its digest.
        failed: The blobs that were not copied, in manifest order.
        unlisted: How many files in the folder the manifest does not
            list; they are kept.
    """

    folder: str
    listed: int
    copied: list[CopiedBlob]
    present: int
    failed: list[FailedBlob]
    unlisted: int


def listed_blobs(data: object, workspace: str) -> list[ListedBlob]:
    """Return the distinct blobs of the ``sources`` knowledge bases.

    Notes are left out: the RAG service reads them from the notes
    repository, not from a store.

    Raises:
        ManifestError: ``data`` is not a schema 1 or 2 manifest of
            ``workspace``; the error lists every problem.
    """
    if not (
        isinstance(data, Mapping)
        and data.get("schema") in READABLE_SCHEMAS
        and isinstance(data.get("max_level"), str)
        and isinstance(data.get("collections"), list)
    ):
        raise ManifestError(
            [
                "manifest: must be a schema "
                f"{' or '.join(map(str, READABLE_SCHEMAS))} RAG manifest"
            ]
        )
    if data.get("workspace") != workspace:
        raise ManifestError(
            [
                f"manifest: it is for workspace '{data.get('workspace')}', "
                f"not '{workspace}'"
            ]
        )
    fallback = data["max_level"] if data["schema"] == 1 else None
    blobs: dict[str, ListedBlob] = {}
    problems: list[str] = []
    for index, entry in enumerate(data["collections"]):
        where = f"manifest: collections[{index}]"
        if not isinstance(entry, Mapping) or not isinstance(
            entry.get("documents"), list
        ):
            problems.append(f"{where}: must have 'kind' and 'documents'")
            continue
        if entry.get("kind") != "sources":
            continue
        for number, item in enumerate(entry["documents"]):
            level = (
                item.get("level", fallback)
                if isinstance(item, Mapping)
                else None
            )
            address = item.get("sha256") if isinstance(item, Mapping) else None
            if not (
                isinstance(address, str)
                and SHA256.fullmatch(address)
                and isinstance(level, str)
            ):
                problems.append(
                    f"{where}: documents[{number}]: needs a 'sha256' of the "
                    "form 'sha256:<64 hex digits>' and a 'level'"
                )
                continue
            blobs.setdefault(address, ListedBlob(address, level))
    if problems:
        raise ManifestError(problems)
    return list(blobs.values())


def _chunks(handle: BinaryIO) -> Iterator[bytes]:
    while chunk := handle.read(CHUNK):
        yield chunk


def _matches(path: Path, bare: str) -> bool:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in _chunks(handle):
            digest.update(chunk)
    return digest.hexdigest() == bare


def _level_problem(blob: ListedBlob, workspace: Workspace) -> str | None:
    """Return why ``blob`` is above the workspace RAG limit, if it is."""
    levels = workspace.classification
    limit = workspace.rag.max_level if workspace.rag else levels[-1]
    if blob.level not in levels:
        return (
            f"Blob '{blob.address}' was not copied: its level "
            f"'{blob.level}' is not a level of workspace '{workspace.name}'. "
            "Build the manifest again with 'csarc-skypiea rag-manifest'."
        )
    if levels.index(blob.level) > levels.index(limit):
        return (
            f"Blob '{blob.address}' was not copied: its level "
            f"'{blob.level}' is above the RAG limit '{limit}'. Build the "
            "manifest again with 'csarc-skypiea rag-manifest'."
        )
    return None


def mirror(
    workspace: Workspace,
    blobs: Sequence[ListedBlob],
    stores: Sequence[ContentStore],
    cache: BlobCache,
    folder: Path,
    report: Callable[[CopiedBlob | FailedBlob], None] | None = None,
) -> MirrorResult:
    """Copy each listed blob that ``folder`` does not hold yet.

    ``report`` gets each copied or failed blob as soon as it is done.
    A listed blob above the workspace RAG limit is never read.
    """
    target = LocalBackend(folder)
    copied: list[CopiedBlob] = []
    failed: list[FailedBlob] = []
    present = 0
    for blob in blobs:
        bare = blob.address.removeprefix(DIGEST_PREFIX)
        outcome: CopiedBlob | FailedBlob
        problem = _level_problem(blob, workspace)
        path = target.path(blob_key(bare))
        try:
            if problem is not None:
                outcome = FailedBlob(blob.address, problem)
            elif path.is_file() and _matches(path, bare):
                present += 1
                continue
            elif path.exists():
                outcome = FailedBlob(
                    blob.address,
                    f"File '{path}' does not match its digest: the folder "
                    "has a damaged copy. Remove the file and run the mirror "
                    "again.",
                )
            else:
                source, store = local_copy(stores, cache, bare)
                with source.open("rb") as handle:
                    target.create(blob_key(bare), _chunks(handle), bare)
                outcome = CopiedBlob(blob.address, store.name)
        except (StoreError, NetworkError, OSError) as error:
            outcome = FailedBlob(blob.address, str(error))
        if isinstance(outcome, CopiedBlob):
            copied.append(outcome)
        else:
            failed.append(outcome)
        if report is not None:
            report(outcome)
    listed = {blob.address.removeprefix(DIGEST_PREFIX) for blob in blobs}
    return MirrorResult(
        folder=str(folder),
        listed=len(blobs),
        copied=copied,
        present=present,
        failed=failed,
        unlisted=_unlisted(folder, listed),
    )


def _unlisted(folder: Path, listed: set[str]) -> int:
    root = folder / BLOBS
    if not root.is_dir():
        return 0
    return sum(
        1
        for path in root.glob("*/*")
        if path.is_file() and path.name not in listed
    )
