"""Sealing with an age key pair (docs/modules/sync.md → The key (S5a))."""

import pytest

from shared import sealing

DATA = b"synthetic CANARY-PRIVATE data"


def test_sealed_data_opens_with_its_identity_and_hides_what_it_holds() -> None:
    identity = sealing.new_identity()
    sealed = sealing.seal(DATA, identity=identity)
    assert sealed.startswith(b"age-encryption.org/v1\n-> X25519 ")
    assert DATA not in sealed
    assert sealing.unseal(sealed, identity=identity) == DATA


@pytest.mark.parametrize("why", ["wrong key", "empty", "no age file", "cut", "changed"])
def test_a_wrong_key_or_a_damaged_file_is_one_error_with_no_text(why: str) -> None:
    identity = sealing.new_identity()
    sealed = sealing.seal(DATA, identity=identity)
    data = {
        "wrong key": sealed,
        "empty": b"",
        "no age file": b"synthetic damage",
        "cut": sealed[:-1],
        "changed": sealed[:-1] + bytes([sealed[-1] ^ 1]),
    }[why]
    if why == "wrong key":
        identity = sealing.new_identity()
    with pytest.raises(sealing.CannotOpen) as refused:
        sealing.unseal(data, identity=identity)
    assert str(refused.value) == ""


def test_is_identity_accepts_only_a_whole_identity() -> None:
    identity = sealing.new_identity()
    assert sealing.is_identity(identity)
    for text in ("", "synthetic text", "AGE-SECRET-KEY-1", identity[:-1]):
        assert not sealing.is_identity(text)
