"""Sealing with an age X25519 key pair (docs/modules/sync.md → The key (S5a)): the only module that
uses `pyrage`. An identity is the secret half, as age writes it; its public half is never written
anywhere, since whoever has it can make a file that opens here."""

from django.views.decorators.debug import sensitive_variables
from pyrage import (  # type: ignore[import-untyped]
    DecryptError,
    IdentityError,
    decrypt,
    encrypt,
    x25519,
)


class CannotOpen(Exception):
    """A wrong key or a damaged file: nothing in the message, on purpose."""


def new_identity() -> str:
    return str(x25519.Identity.generate())


@sensitive_variables()
def is_identity(text: str) -> bool:
    try:
        x25519.Identity.from_str(text)
    except IdentityError:
        return False
    return True


@sensitive_variables()
def seal(data: bytes, *, identity: str) -> bytes:
    sealed: bytes = encrypt(data, [x25519.Identity.from_str(identity).to_public()])
    return sealed


@sensitive_variables()
def unseal(data: bytes, *, identity: str) -> bytes:
    try:
        opened: bytes = decrypt(data, [x25519.Identity.from_str(identity)])
    except DecryptError, ValueError, TypeError:
        raise CannotOpen from None
    return opened
