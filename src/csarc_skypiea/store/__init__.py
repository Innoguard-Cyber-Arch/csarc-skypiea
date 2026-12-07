"""Content-addressed stores for original files and derived files.

Use :func:`open_store` to build a :class:`ContentStore` from configuration.
A new backend, such as S3, implements :class:`Backend` and keeps the keys
from :mod:`csarc_skypiea.store.addressing`.
"""

from csarc_skypiea.config import (
    LocalStoreConfig,
    StoreConfig,
    Workspace,
)
from csarc_skypiea.store.addressing import (
    DIGEST_PREFIX,
    blob_key,
    derived_key,
    derived_prefix,
    parse_digest,
)
from csarc_skypiea.store.backend import Backend
from csarc_skypiea.store.content import (
    Classification,
    ContentStore,
    DerivedFile,
    DerivedSet,
    PutResult,
    ToolInfo,
)
from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    ClassificationError,
    DerivedConflictError,
    DigestMismatchError,
    InvalidAddressError,
    ObjectExistsError,
    StoreError,
    UnsupportedStoreError,
)
from csarc_skypiea.store.local import LocalBackend

__all__ = [
    "DIGEST_PREFIX",
    "Backend",
    "BlobNotFoundError",
    "Classification",
    "ClassificationError",
    "ContentStore",
    "DerivedConflictError",
    "DerivedFile",
    "DerivedSet",
    "DigestMismatchError",
    "InvalidAddressError",
    "LocalBackend",
    "ObjectExistsError",
    "PutResult",
    "StoreError",
    "ToolInfo",
    "UnsupportedStoreError",
    "blob_key",
    "derived_key",
    "derived_prefix",
    "open_store",
    "parse_digest",
]


def open_store(config: StoreConfig, workspace: Workspace) -> ContentStore:
    """Return the content store for ``config`` with the workspace levels.

    Raises:
        UnsupportedStoreError: The store kind has no backend yet.
    """
    if not isinstance(config, LocalStoreConfig):
        raise UnsupportedStoreError(
            f"Store '{config.name}' is not available: kind '{config.kind}' "
            "has no backend in this version. Use a 'local' store."
        )
    classification = Classification(workspace.classification)
    return ContentStore(
        config.name,
        LocalBackend(config.path),
        classification,
        config.max_level,
    )
