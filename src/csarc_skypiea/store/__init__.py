"""Content-addressed stores for original files and derived files.

Use :func:`open_store` to build a :class:`ContentStore` from configuration.
Backends: :class:`LocalBackend` for a folder and :class:`S3Backend` for
S3-compatible storage. A new backend implements :class:`Backend` and keeps
the keys from :mod:`csarc_skypiea.store.addressing`.
"""

from collections.abc import Mapping

from csarc_skypiea.config import (
    LocalStoreConfig,
    S3StoreConfig,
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
from csarc_skypiea.store.cache import BlobCache, CacheLimitError, local_copy
from csarc_skypiea.store.content import (
    Classification,
    ContentStore,
    DerivedFile,
    DerivedSet,
    PutResult,
    ToolInfo,
)
from csarc_skypiea.store.credentials import KeychainReader, s3_credentials
from csarc_skypiea.store.errors import (
    BlobNotFoundError,
    ClassificationError,
    CredentialError,
    DerivedConflictError,
    DigestMismatchError,
    InvalidAddressError,
    ObjectExistsError,
    RemoteStoreError,
    StoreError,
    StoreUnavailableError,
    UnsupportedStoreError,
)
from csarc_skypiea.store.local import LocalBackend
from csarc_skypiea.store.routing import StoreRouter, accepting_configs
from csarc_skypiea.store.s3 import S3Backend, Transport

__all__ = [
    "DIGEST_PREFIX",
    "Backend",
    "BlobCache",
    "BlobNotFoundError",
    "CacheLimitError",
    "Classification",
    "ClassificationError",
    "ContentStore",
    "CredentialError",
    "DerivedConflictError",
    "DerivedFile",
    "DerivedSet",
    "DigestMismatchError",
    "InvalidAddressError",
    "LocalBackend",
    "ObjectExistsError",
    "PutResult",
    "RemoteStoreError",
    "S3Backend",
    "StoreError",
    "StoreRouter",
    "StoreUnavailableError",
    "ToolInfo",
    "UnsupportedStoreError",
    "accepting_configs",
    "blob_key",
    "derived_key",
    "derived_prefix",
    "local_copy",
    "open_store",
    "parse_digest",
]


def open_store(
    config: StoreConfig,
    workspace: Workspace,
    *,
    env: Mapping[str, str] | None = None,
    keychain: KeychainReader | None = None,
    transport: Transport | None = None,
) -> ContentStore:
    """Return the content store for ``config`` with the workspace levels.

    Args:
        config: The store configuration.
        workspace: The workspace whose levels the store uses.
        env: The environment for ``env:`` secrets; the process environment
            by default.
        keychain: Reads ``keychain:`` secrets; the ``keyring`` package by
            default.
        transport: Sends S3 requests; tests pass a fake service.

    Raises:
        CredentialError: An S3 store's secret reference cannot be resolved.
        UnsupportedStoreError: The store kind has no backend.
    """
    backend: Backend
    if isinstance(config, LocalStoreConfig):
        backend = LocalBackend(config.path)
    elif isinstance(config, S3StoreConfig):
        try:
            credentials = s3_credentials(
                config.credentials, env=env, keychain=keychain
            )
        except CredentialError as error:
            reason = str(error)
            raise CredentialError(
                f"Store '{config.name}' is not available: "
                f"{reason[:1].lower()}{reason[1:]}"
            ) from None
        backend = S3Backend(
            config.endpoint,
            config.bucket,
            credentials,
            region=config.region,
            transport=transport,
        )
    else:
        raise UnsupportedStoreError(
            f"Store '{config.name}' is not available: kind '{config.kind}' "
            "has no backend in this version. Use a 'local' or 's3' store."
        )
    return ContentStore(
        config.name,
        backend,
        Classification(workspace.classification),
        config.max_level,
    )
