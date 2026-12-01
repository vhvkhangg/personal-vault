"""This machine's name and the shared passphrase (docs/modules/sync.md → Slice 2)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, selectors, services
from apps.sync.models import Machine
from apps.sync.tests.fakes import FakeKeys
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PASSPHRASE = "một câu thật dài để thử"


class _Console:
    def isatty(self) -> bool:
        return True


@pytest.fixture
def keys() -> Iterator[FakeKeys]:
    fake, real = FakeKeys(), adapters.keys
    adapters.keys = fake
    yield fake
    adapters.keys = real


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["desktop", "laptop", "may-2", "a" * 20])
def test_a_machine_name_is_short_plain_text(name: str) -> None:
    assert services.set_machine_name(name).name == name


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["", "Desktop", "máy bàn", "may ban", "a" * 21, "x/y"])
def test_other_machine_names_are_refused(name: str) -> None:
    with pytest.raises(services.InvalidMachineName):
        services.set_machine_name(name)
    assert not Machine.objects.exists()


@pytest.mark.django_db
def test_the_name_changes_only_before_a_bundle_was_sent() -> None:
    services.set_machine_name("desktop")
    assert services.set_machine_name("may-ban").name == "may-ban"  # nothing sent yet
    Machine.objects.update(sequence=1)  # slice 3 counts the bundles it writes
    with pytest.raises(services.MachineNameLocked):
        services.set_machine_name("laptop")
    services.set_machine_name("may-ban")  # the same name again is fine
    assert Machine.objects.count() == 1


@pytest.mark.django_db
def test_the_passphrase_is_long_and_kept_in_the_key_store(keys: FakeKeys) -> None:
    with pytest.raises(services.PassphraseTooShort):
        services.set_passphrase("ngắn quá")
    assert not selectors.machine_status(mode=PrivacyMode.PRIVATE).passphrase_set
    services.set_passphrase(PASSPHRASE)
    assert keys.stored == PASSPHRASE
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).passphrase_set


@pytest.mark.django_db
def test_setup_asks_the_name_and_the_passphrase_twice(
    keys: FakeKeys, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter([PASSPHRASE, PASSPHRASE + " khác"])
    monkeypatch.setattr("sys.stdin", _Console())  # a real console window
    monkeypatch.setattr("builtins.input", lambda prompt="": "desktop")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    with pytest.raises(CommandError):  # typed twice, differently
        call_command("sync_setup")
    assert keys.stored is None
    answers = iter([PASSPHRASE, PASSPHRASE])
    call_command("sync_setup")
    assert Machine.objects.get().name == "desktop"
    assert keys.get() == PASSPHRASE
    out = capsys.readouterr()
    assert PASSPHRASE not in out.out + out.err  # never shown


@pytest.mark.django_db
def test_admin_shows_this_machine_read_only(keys: FakeKeys) -> None:
    services.set_machine_name("desktop")
    services.set_passphrase(PASSPHRASE)
    make_fiction()
    client = make_owner_client()
    assert client.get("/admin/sync/machine/").status_code == 302  # PUBLIC: to the PIN
    unlock(client)
    page = client.get("/admin/sync/machine/").content.decode()
    assert "desktop" in page
    assert PASSPHRASE not in page
    assert client.get("/admin/sync/machine/add/").status_code == 403


@pytest.mark.django_db
def test_setup_refuses_a_window_that_cannot_hide_typing(
    keys: FakeKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", type("NotAConsole", (), {"isatty": lambda self: False})())
    with pytest.raises(CommandError):
        call_command("sync_setup")
    assert keys.get() is None
    assert not Machine.objects.exists()


@pytest.mark.django_db
def test_a_passphrase_typed_with_decomposed_accents_is_the_same(keys: FakeKeys) -> None:
    import unicodedata

    services.set_passphrase(unicodedata.normalize("NFD", PASSPHRASE))
    assert keys.get() == unicodedata.normalize("NFC", PASSPHRASE)
    sealed = adapters.seal(b"thu", unicodedata.normalize("NFD", PASSPHRASE))
    assert adapters.unseal(sealed, unicodedata.normalize("NFC", PASSPHRASE)) == b"thu"


@pytest.mark.django_db
def test_public_mode_counts_no_waiting_change(keys: FakeKeys) -> None:
    make_fiction()
    assert selectors.machine_status(mode=PrivacyMode.PUBLIC).waiting == 0
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).waiting > 0


def test_development_never_uses_the_real_key_entry() -> None:
    from django.conf import settings

    assert settings.SYNC_KEY_SERVICE != "PersonalVault"  # the test settings
    # Read, not imported: apps never import `config` (import-linter).
    dev = (Path(__file__).resolve().parents[3] / "config/settings/dev.py").read_text("utf-8")
    assert 'SYNC_KEY_SERVICE = "PersonalVault-dev"' in dev
