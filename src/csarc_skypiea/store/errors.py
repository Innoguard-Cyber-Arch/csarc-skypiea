"""Errors raised by content stores."""


class StoreError(Exception):
    """A content store refused or failed an operation."""


class InvalidAddressError(StoreError, ValueError):
    """A digest, kind, or file name cannot form a store key."""


class BlobNotFoundError(StoreError):
    """The store has no object at the requested key."""


class DigestMismatchError(StoreError):
    """Bytes do not match the sha256 digest that addresses them."""


class ObjectExistsError(StoreError):
    """A backend refused to replace an object that already exists."""


class ClassificationError(StoreError):
    """A level is unknown, or it is above the store limit."""


class DerivedConflictError(StoreError):
    """A derived set already exists with different content."""


class StoreUnavailableError(StoreError):
    """A configured store cannot be opened on this machine."""


class UnsupportedStoreError(StoreUnavailableError):
    """The configured store kind has no backend in this version."""


class CredentialError(StoreUnavailableError):
    """A secret reference cannot be resolved to usable credentials."""


class RemoteStoreError(StoreError):
    """A remote store answered a request with an error."""
