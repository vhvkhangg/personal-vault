"""External systems behind small adapters (Pattern: Adapter; docs/modules/sync.md →
Slices 2 and 3): the key store (Windows Credential Manager through `keyring`), the cipher
(age passphrase encryption through `pyrage`) and the sync folder in Google Drive for
desktop. Tests pass a fake key store and a temporary folder.

The key store's entry name comes from settings (`SYNC_KEY_SERVICE`): real use and
development never share a passphrase. A passphrase is NFC-normalised wherever it is
used, so the same words typed with composed or decomposed Vietnamese accents (Unikey
settings) open the same bundles.
"""

from __future__ import annotations

import os
import unicodedata
import uuid
from pathlib import Path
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

    @sensitive_variables("value")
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


FOLDER_NAME = "PV-Sync"


class SyncFolder:
    """The `PV-Sync` folder that Google Drive for desktop copies between the machines.

    The app lists names, reads files and adds new ones; it never deletes, renames over or
    rewrites a file there. A new file is written whole under a temporary name first, then
    renamed, so Drive never uploads half a bundle."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def names(self) -> list[str]:
        if not self.path.is_dir():
            return []
        return sorted(entry.name for entry in self.path.iterdir() if entry.is_file())

    def read(self, name: str) -> bytes:
        return (self.path / name).read_bytes()

    def write_new(self, name: str, data: bytes) -> None:
        """Add `name`; FileExistsError if it is already there (never replaced)."""
        self.path.mkdir(parents=True, exist_ok=True)
        target = self.path / name
        temporary = self.path / f".{name}.{uuid.uuid4().hex}.tmp"
        with temporary.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        try:
            if target.exists():
                raise FileExistsError(name)
            temporary.rename(target)  # on Windows, rename also refuses an existing name
        finally:
            temporary.unlink(missing_ok=True)  # our own temporary file, never a bundle


def sync_folder() -> SyncFolder | None:
    """The folder from settings (`PV_SYNC_DIR` in real use); None when not set."""
    base = settings.SYNC_DIR
    return None if base is None else SyncFolder(Path(base) / FOLDER_NAME)
