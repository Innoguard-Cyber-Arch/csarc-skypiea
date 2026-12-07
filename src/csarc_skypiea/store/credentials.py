"""Resolve secret references from the configuration.

The configuration never holds a secret, only a reference to one:

- ``env:<VARIABLE>`` reads an environment variable.
- ``keychain:<item>`` reads the system keychain through the optional
  ``keyring`` package (``csarc-skypiea[s3]``). The item is the keychain
  service name; the account name is :data:`KEYCHAIN_ACCOUNT`.

An S3 secret holds both keys as ``<access key id>:<secret access key>``.
"""

import importlib
import os
from collections.abc import Callable, Mapping

from csarc_skypiea.store.errors import CredentialError
from csarc_skypiea.store.sigv4 import Credentials

KEYCHAIN_ACCOUNT = "csarc-skypiea"

type KeychainReader = Callable[[str, str], str | None]


def _keyring_reader() -> KeychainReader:
    try:
        keyring = importlib.import_module("keyring")
    except ImportError:
        raise CredentialError(
            "Keychain references need the 'keyring' package, which is not "
            "installed. Install it with 'uv sync --extra s3', or use an "
            "'env:' reference."
        ) from None
    return keyring.get_password


def resolve(
    reference: str,
    *,
    env: Mapping[str, str] | None = None,
    keychain: KeychainReader | None = None,
) -> str:
    """Return the secret that ``reference`` points to.

    Args:
        reference: ``env:<VARIABLE>`` or ``keychain:<item>``.
        env: The environment; the process environment by default.
        keychain: Reads a keychain item by service and account; the
            ``keyring`` package by default.

    Raises:
        CredentialError: The reference has another form, or the secret is
            missing or empty.
    """
    kind, _, name = reference.partition(":")
    if not name:
        raise CredentialError(
            f"Secret reference '{reference}' is not valid: it needs a name "
            "after the prefix. Write 'env:<VARIABLE>' or 'keychain:<item>'."
        )
    if kind == "env":
        value = (os.environ if env is None else env).get(name)
        where = f"environment variable '{name}'"
    elif kind == "keychain":
        reader = keychain or _keyring_reader()
        value = reader(name, KEYCHAIN_ACCOUNT)
        where = f"keychain item '{name}' (account '{KEYCHAIN_ACCOUNT}')"
    else:
        raise CredentialError(
            f"Secret reference '{reference}' is not valid: the prefix must "
            "be 'env:' or 'keychain:'. Change the reference in config.toml."
        )
    if not value:
        raise CredentialError(
            f"Secret {where} is missing or empty. Set it before you use the "
            "store."
        )
    return value


def s3_credentials(
    reference: str,
    *,
    env: Mapping[str, str] | None = None,
    keychain: KeychainReader | None = None,
) -> Credentials:
    """Return the S3 key pair that ``reference`` points to.

    Raises:
        CredentialError: The secret is missing, or it is not in the
            ``<access key id>:<secret access key>`` form.
    """
    secret = resolve(reference, env=env, keychain=keychain)
    key_id, sep, key_secret = secret.strip().partition(":")
    if not sep or not key_id or not key_secret:
        raise CredentialError(
            f"Secret '{reference}' is not an S3 key pair: write it as "
            "'<access key id>:<secret access key>'."
        )
    return Credentials(key_id, key_secret)
