"""External systems behind small adapters (Pattern: Adapter; docs/modules/sync.md →
Slice 2): the key store (Windows Credential Manager through `keyring`) and the cipher
(age passphrase encryption through `pyrage`). Tests pass fakes.

The key store's entry name comes from settings (`SYNC_KEY_SERVICE`): real use and
development never share a passphrase. A passphrase is NFC-normalised wherever it is
used, so the same words typed with composed or decomposed Vietnamese accents (Unikey
settings) open the same bundles.
"""

from __future__ import annotations

import unicodedata
from typing import Protocol

import keyring
from django.conf import settings
from django.views.decorators.debug import sensitive_variables
from pyrage import DecryptError, passphrase  # type: ignore[import-untyped]

KEY_ENTRY = "sync-passphrase"


def normalized(secret: str) -> str:
    return unicodedata.normalize("NFC", secret)


class KeyStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, passphrase: str) -> None: ...


class CredentialManagerKeys:
    """The passphrase in Windows Credential Manager, never in a file or the database."""

    def get(self) -> str | None:
        value: str | None = keyring.get_password(settings.SYNC_KEY_SERVICE, KEY_ENTRY)
        return value

    @sensitive_variables("passphrase")
    def set(self, passphrase: str) -> None:
        keyring.set_password(settings.SYNC_KEY_SERVICE, KEY_ENTRY, passphrase)


# The one key store; tests replace it with a fake (`apps/sync/tests/fakes.py`).
keys: KeyStore = CredentialManagerKeys()


class CannotOpen(Exception):
    """A wrong passphrase or a damaged file: nothing in the message, on purpose."""


@sensitive_variables("data", "secret")
def seal(data: bytes, secret: str) -> bytes:
    """age passphrase (scrypt) encryption."""
    sealed: bytes = passphrase.encrypt(data, normalized(secret))
    return sealed


@sensitive_variables("secret", "opened")
def unseal(data: bytes, secret: str) -> bytes:
    try:
        opened: bytes = passphrase.decrypt(data, normalized(secret))
    except DecryptError, ValueError, TypeError:
        raise CannotOpen from None
    return opened
