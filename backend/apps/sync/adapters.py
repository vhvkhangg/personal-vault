"""External systems behind small adapters (Pattern: Adapter; docs/modules/sync.md →
Slice 2): the key store (Windows Credential Manager through `keyring`) and the cipher
(age passphrase encryption through `pyrage`). Tests pass fakes."""

from __future__ import annotations

from typing import Protocol

import keyring
from pyrage import DecryptError, passphrase  # type: ignore[import-untyped]

KEY_SERVICE = "PersonalVault"
KEY_ENTRY = "sync-passphrase"


class KeyStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, passphrase: str) -> None: ...


class CredentialManagerKeys:
    """The passphrase in Windows Credential Manager, never in a file or the database."""

    def get(self) -> str | None:
        value: str | None = keyring.get_password(KEY_SERVICE, KEY_ENTRY)
        return value

    def set(self, passphrase: str) -> None:
        keyring.set_password(KEY_SERVICE, KEY_ENTRY, passphrase)


# The one key store; tests replace it with a fake (`apps/sync/tests/fakes.py`).
keys: KeyStore = CredentialManagerKeys()


class CannotOpen(Exception):
    """A wrong passphrase or a damaged file: nothing in the message, on purpose."""


def seal(data: bytes, secret: str) -> bytes:
    """age passphrase (scrypt) encryption."""
    sealed: bytes = passphrase.encrypt(data, secret)
    return sealed


def unseal(data: bytes, secret: str) -> bytes:
    try:
        opened: bytes = passphrase.decrypt(data, secret)
    except DecryptError, ValueError, TypeError:
        raise CannotOpen from None
    return opened
