"""This machine's name and the shared passphrase (docs/modules/sync.md → Slice 2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from pytest_django.fixtures import Settings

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
def test_a_passphrase_typed_with_decomposed_accents_is_the_same(
    keys: FakeKeys, real_cipher: None
) -> None:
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


def _write_machine_file(drive: Path, machine: str, *, secret: str = PASSPHRASE) -> None:
    from uuid import uuid4

    from apps.sync import bundle

    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name(machine)).write_bytes(
        bundle.make_machine_file(machine=machine, machine_id=uuid4(), secret=secret)
    )


def _run_setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    inputs: list[str],
    passphrases: list[str],
    passphrase_only: bool = False,
) -> list[str]:
    prompts: list[str] = []
    answers = iter(inputs)
    secrets = iter(passphrases)

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("sys.stdin", _Console())
    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(secrets))
    if passphrase_only:
        call_command("sync_setup", "--passphrase-only")
    else:
        call_command("sync_setup")
    return prompts


@pytest.mark.django_db
def test_setup_checks_peer_identity_file_before_saving(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_machine_file(drive, "laptop", secret=PASSPHRASE)
    wrong = "sai passphrase dài hơn mười hai ký tự"

    with pytest.raises(CommandError) as exc:
        _run_setup(monkeypatch, inputs=["desktop"], passphrases=[wrong, wrong])
    assert str(exc.value) == (
        "Passphrase này không mở được dữ liệu của máy “laptop”. "
        "Gõ lại đúng passphrase đã đặt ở máy đó; chưa lưu gì."
    )
    assert wrong not in str(exc.value)
    assert keys.stored is None
    assert not Machine.objects.exists()
    assert [p.name for p in drive.iterdir()] == ["laptop.machine.age"]

    _run_setup(monkeypatch, inputs=["desktop"], passphrases=[PASSPHRASE, PASSPHRASE])
    assert Machine.objects.get().name == "desktop"
    assert keys.get() == PASSPHRASE


@pytest.mark.django_db
def test_setup_checks_own_identity_file_on_a_replaced_computer(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_machine_file(drive, "desktop", secret=PASSPHRASE)
    wrong = "sai passphrase dài hơn mười hai ký tự"

    with pytest.raises(CommandError) as exc:
        _run_setup(monkeypatch, inputs=["desktop"], passphrases=[wrong, wrong])
    assert str(exc.value) == (
        "Passphrase này không mở được dữ liệu của máy “desktop”. "
        "Gõ lại đúng passphrase đã đặt ở máy đó; chưa lưu gì."
    )
    assert keys.stored is None
    assert not Machine.objects.exists()

    _run_setup(monkeypatch, inputs=["desktop"], passphrases=[PASSPHRASE, PASSPHRASE])
    assert Machine.objects.get().name == "desktop"
    assert keys.get() == PASSPHRASE


@pytest.mark.django_db
def test_setup_refuses_when_an_identity_file_cannot_be_read(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_machine_file(drive, "laptop", secret=PASSPHRASE)

    class UnreadableFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            raise OSError("Drive placeholder not downloaded")

    monkeypatch.setattr(adapters, "sync_folder", lambda: UnreadableFolder(drive))
    with pytest.raises(CommandError) as exc:
        _run_setup(monkeypatch, inputs=["desktop"], passphrases=[PASSPHRASE, PASSPHRASE])
    assert str(exc.value) == (
        "Chưa đọc được file của máy “laptop” trong thư mục đồng bộ. "
        "Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
    )
    assert keys.stored is None
    assert not Machine.objects.exists()


@pytest.mark.django_db
def test_setup_with_empty_folder_asks_whether_another_machine_exists(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive.mkdir(parents=True, exist_ok=True)
    question = "Đã có máy nào khác dùng Personal Vault này chưa? (c = có, k = chưa): "

    with pytest.raises(CommandError) as exc:
        _run_setup(monkeypatch, inputs=["desktop", "c"], passphrases=[PASSPHRASE, PASSPHRASE])
    assert str(exc.value) == (
        "Chưa thấy máy kia trong thư mục đồng bộ. "
        "Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
    )
    assert keys.stored is None
    assert not Machine.objects.exists()

    # An unrecognized answer asks again until `k` is given.
    prompts = _run_setup(
        monkeypatch, inputs=["desktop", "khong-ro", "", "k"], passphrases=[PASSPHRASE, PASSPHRASE]
    )
    assert prompts.count(question) == 3
    assert Machine.objects.get().name == "desktop"
    assert keys.get() == PASSPHRASE


@pytest.mark.django_db
def test_setup_passphrase_only_on_a_set_up_machine(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive.mkdir(parents=True, exist_ok=True)
    services.set_machine_name("desktop")
    keys.set("passphrase ban đầu dài đủ")

    # No identity files yet, and machine is already set up: no c/k prompt.
    prompts = _run_setup(
        monkeypatch, inputs=[], passphrases=[PASSPHRASE, PASSPHRASE], passphrase_only=True
    )
    assert prompts == []
    assert keys.get() == PASSPHRASE

    # Once a peer identity file exists, --passphrase-only refuses a wrong passphrase.
    _write_machine_file(drive, "laptop", secret=PASSPHRASE)
    wrong = "sai passphrase dài hơn mười hai ký tự"
    with pytest.raises(CommandError, match="laptop"):
        _run_setup(monkeypatch, inputs=[], passphrases=[wrong, wrong], passphrase_only=True)
    assert keys.get() == PASSPHRASE


@pytest.mark.django_db
def test_setup_without_sync_folder_saves_with_note(
    keys: FakeKeys,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _run_setup(monkeypatch, inputs=["desktop"], passphrases=[PASSPHRASE, PASSPHRASE])
    assert Machine.objects.get().name == "desktop"
    assert keys.get() == PASSPHRASE
    out = capsys.readouterr().out
    assert (
        "Chưa đặt PV_SYNC_DIR nên chưa kiểm được passphrase với máy kia; "
        "app sẽ kiểm ở lần đồng bộ đầu."
    ) in out
    assert PASSPHRASE not in out


@pytest.mark.django_db(transaction=True)
def test_services_refuse_sealing_with_wrong_stored_passphrase_then_recover(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from datetime import UTC, datetime

    from apps.media.models import Media
    from apps.media.services import add_media
    from apps.media.tests.factories import picture_bytes, upload
    from apps.sync.models import ProblemKind, SyncProblem

    now = datetime(2026, 12, 20, 9, tzinfo=UTC)
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    _write_machine_file(drive, "laptop", secret=PASSPHRASE)
    services.set_machine_name("desktop")
    wrong = "sai passphrase dài hơn mười hai ký tự"
    keys.set(wrong)
    story = make_fiction("Truyện thử passphrase")
    backup_dir = drive.parent / "PV-Backup"
    media_dir = drive.parent / "PV-Media"

    # sync_now writes neither desktop.machine.age nor any bundle, and records OTHER_PASSPHRASE.
    with pytest.raises(services.SyncError):
        services.sync_now(now=now)
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE

    # backup_now writes neither identity nor backup file.
    with pytest.raises(services.BackupError):
        services.backup_now(now=now)
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
    assert not backup_dir.exists() or list(backup_dir.iterdir()) == []
    assert Machine.objects.get().backup_problem != ""

    # First sealed image writes neither key nor image file.
    with pytest.raises(services.SyncError):
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            private=False,
            now=now,
        )
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]

    # After storing the right passphrase, the next sync, backup and media upload succeed.
    services.set_passphrase(PASSPHRASE)
    result = services.sync_now(now=now)
    assert result.sent == 1
    assert sorted(p.name for p in drive.iterdir()) == [
        "desktop-000001.age",
        "desktop.machine.age",
        "laptop.machine.age",
    ]
    assert not SyncProblem.objects.exists()
    assert services.backup_now(now=now).startswith("desktop-")
    assert (
        len(
            add_media(
                story.pk,
                mode=PrivacyMode.PRIVATE,
                files=[upload(data=picture_bytes())],
                private=False,
                now=now,
            )
        )
        == 1
    )


@pytest.mark.django_db
def test_first_image_refuses_when_own_identity_file_does_not_open(
    keys: FakeKeys, drive: Path
) -> None:
    from datetime import UTC, datetime

    from apps.media.models import Media
    from apps.media.services import add_media
    from apps.media.tests.factories import picture_bytes, upload
    from apps.sync import bundle

    now = datetime(2026, 12, 20, 9, tzinfo=UTC)
    machine = services.set_machine_name("desktop")
    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name(machine.name)).write_bytes(
        bundle.make_machine_file(
            machine=machine.name, machine_id=machine.machine_id, secret=PASSPHRASE
        )
    )
    keys.set("sai passphrase dài hơn mười hai ký tự")
    story = make_fiction("Truyện thử ảnh đầu")
    media_dir = drive.parent / "PV-Media"

    with pytest.raises(services.PassphraseChanged):
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            private=False,
            now=now,
        )
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()

    services.set_passphrase(PASSPHRASE)
    assert (
        len(
            add_media(
                story.pk,
                mode=PrivacyMode.PRIVATE,
                files=[upload(data=picture_bytes())],
                private=False,
                now=now,
            )
        )
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_services_refuse_sealing_when_peer_identity_file_is_unreadable(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from apps.media.models import Media
    from apps.media.services import add_media
    from apps.media.tests.factories import picture_bytes, upload
    from apps.sync.models import ProblemKind, SyncProblem

    now = datetime(2026, 12, 20, 9, tzinfo=UTC)
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    _write_machine_file(drive, "laptop", secret=PASSPHRASE)
    services.set_machine_name("desktop")
    keys.set(PASSPHRASE)
    story = make_fiction("Truyện thử peer chưa đọc được")
    backup_dir = drive.parent / "PV-Backup"
    media_dir = drive.parent / "PV-Media"
    expected = (
        "Chưa mở được file nhận diện của máy kia. Google Drive đang tải thì đợi một lát rồi "
        "thử lại; nếu không phải vậy thì nhập lại đúng passphrase bằng "
        "sync_setup --passphrase-only."
    )

    class UnreadablePeerFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            raise OSError("Drive placeholder not downloaded")

    monkeypatch.setattr(adapters, "sync_folder", lambda: UnreadablePeerFolder(drive))

    with pytest.raises(services.SyncError) as sync_exc:
        services.sync_now(now=now)
    assert sync_exc.value.public_message == expected
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE

    SyncProblem.objects.all().delete()
    assert services.pull(now=now) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE

    with pytest.raises(services.BackupError) as backup_exc:
        services.backup_now(now=now)
    assert str(backup_exc.value) == expected
    assert not backup_dir.exists() or list(backup_dir.iterdir()) == []
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]

    SyncProblem.objects.all().delete()
    with pytest.raises(services.SyncError) as media_exc:
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            private=False,
            now=now,
        )
    assert media_exc.value.public_message == expected
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
