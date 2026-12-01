"""Fakes for the sync adapters: tests never touch the real Credential Manager, and most
skip scrypt's deliberate slowness."""

from __future__ import annotations

import hashlib
import hmac

from apps.sync.adapters import CannotOpen


class FakeKeys:
    """A `KeyStore` in memory."""

    def __init__(self) -> None:
        self.stored: str | None = None

    def get(self) -> str | None:
        return self.stored

    def set(self, passphrase: str) -> None:
        self.stored = passphrase


class FakeCipher:
    """A fast `Cipher` with age's contract (a wrong passphrase or a damaged file does not
    open) but no secrecy: the data stays readable. Tests about the file itself use the
    real cipher (the `real_cipher` fixture)."""

    HEADER = b"fake-cipher/v1\n"

    def encrypt(self, data: bytes, secret: str) -> bytes:
        return self.HEADER + self._tag(data, secret) + data

    def decrypt(self, data: bytes, secret: str) -> bytes:
        start = len(self.HEADER) + hashlib.sha256().digest_size
        body, tag = data[start:], data[len(self.HEADER) : start]
        if not data.startswith(self.HEADER) or not hmac.compare_digest(
            tag, self._tag(body, secret)
        ):
            raise CannotOpen
        return body

    @staticmethod
    def _tag(data: bytes, secret: str) -> bytes:
        return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).digest()
