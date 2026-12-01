"""Fakes for the sync adapters: tests never touch the real Credential Manager."""

from __future__ import annotations


class FakeKeys:
    """A `KeyStore` in memory."""

    def __init__(self) -> None:
        self.stored: str | None = None

    def get(self) -> str | None:
        return self.stored

    def set(self, passphrase: str) -> None:
        self.stored = passphrase
