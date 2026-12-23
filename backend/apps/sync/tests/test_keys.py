"""Sync keys, key files, the ring in Credential Manager, and multi-key sealing/opening
(docs/modules/sync.md → The key (S5a))."""

from __future__ import annotations

import ast
import gzip
import logging
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import keyring
import pytest
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media.models import Media
from apps.media.services import add_media, read_picture
from apps.media.services import keys as image_keys
from apps.media.tests.factories import drop_copies, picture_bytes, private_picture, upload
from apps.sync import adapters, bundle, selectors, services
from apps.sync import keys as sync_keys
from apps.sync.models import Machine, SyncProblem
from apps.sync.services.secrets import read_key_sources
from apps.sync.tests.fakes import FakeCipher, FakeKeys
from shared.privacy import PrivacyMode

T1 = datetime(2026, 12, 22, 8, 30, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 22, 8, 35, 0, tzinfo=UTC)
K1 = "pv1-20261222083000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
K2 = "pv1-20261222083500-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"


_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def _key(minute: int, char: str | None = None) -> str:
    token = (_ALPHABET[minute % len(_ALPHABET)] if char is None else char) * 52
    return f"pv1-2026122208{minute:02d}00-{token}"


def test_make_key_format_utc_and_uniqueness() -> None:
    local = datetime(2026, 12, 22, 15, 30, 5, tzinfo=timezone(timedelta(hours=7)))
    first = sync_keys.make_key(local)
    second = sync_keys.make_key(local)
    assert sync_keys.KEY.fullmatch(first)
    assert sync_keys.KEY.fullmatch(second)
    assert first.startswith("pv1-20261222083005-")
    assert first != second


def test_ordered_sorts_non_generated_first_then_time_then_text_without_duplicates() -> None:
    same_time_a = "pv1-20261222083000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    same_time_b = "pv1-20261222083000-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
    earlier = "pv1-20261221000000-ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ"
    legacy_b = "passphrase cu b"
    legacy_a = "passphrase cu a"

    result = sync_keys.ordered(
        [same_time_b, legacy_b, earlier, same_time_a, legacy_a, same_time_b, earlier]
    )
    assert result == [legacy_a, legacy_b, earlier, same_time_a, same_time_b]


def test_keys_in_file_ignores_malformed_and_other_lines() -> None:
    text = (
        "\ufeffĐây là chìa khóa của Personal Vault.\n"
        f"Chìa khóa: {K2}   \n"
        "Chìa khóa: not-a-key\n"
        f"Chìa khóa: {K1} extra\n"
        f"Chìa khóa: {K1.lower()}\n"
        f"{K1}\n"
        "Chìa khóa: pv1-20261222083000-0189AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"
        f"Chìa khóa: {K1}\n"
    )
    assert sync_keys.keys_in_file(text) == [K1, K2]


def test_key_file_name_and_text_match_spec() -> None:
    key = "pv1-20261222083000-K7QFX3M2" + "A" * 44
    assert sync_keys.key_file_name(key, long=False) == "PV-Chia-khoa-20261222-K7QFX3M2.txt"
    assert (
        sync_keys.key_file_name(key, long=True) == f"PV-Chia-khoa-20261222-K7QFX3M2{'A' * 44}.txt"
    )
    text = sync_keys.key_file_text(key)
    for expected in (
        (
            "Đây là chìa khóa của Personal Vault. Nó mở các gói đồng bộ, bản sao lưu và ảnh "
            "trong thư mục này."
        ),
        "Đừng xóa hay sửa file này. Ai có file này thì đọc được dữ liệu của bạn.",
        (
            "Máy mới hoặc máy hỏng: cài Personal Vault, bật đồng bộ với thư mục này; app tự "
            "lấy chìa khóa ở đây."
        ),
        "Có thể có vài file chìa khóa (hai máy bật đồng bộ cùng lúc): giữ tất cả.",
        "age-encryption.org",
        "PV-Media/keys",
        f"Chìa khóa: {key}",
    ):
        assert expected in text
    assert sync_keys.keys_in_file(text) == [key]


def test_ring_lines_and_ring_text_keep_spaces_exactly() -> None:
    spaced = "  old secret with spaces  "
    ring = sync_keys.ring_text([spaced, K1])
    assert sync_keys.ring_lines(ring) == [spaced, K1]
    sealed = adapters.seal(b"payload", spaced)
    assert adapters.unseal(sealed, ring) == b"payload"


def test_write_key_file_uses_long_name_when_taken_by_another_key(tmp_path: Path) -> None:
    clash_a = "pv1-20261222083000-ABCDEFGH" + "A" * 44
    clash_b = "pv1-20261222083500-ABCDEFGH" + "B" * 44
    short = sync_keys.key_file_name(clash_a, long=False)
    assert sync_keys.key_file_name(clash_b, long=False) == short

    first_path = adapters.write_key_file(tmp_path, short, sync_keys.key_file_text(clash_a))
    second_path = adapters.write_key_file(tmp_path, short, sync_keys.key_file_text(clash_b))
    assert first_path == tmp_path / short
    assert second_path == tmp_path / sync_keys.key_file_name(clash_b, long=True)
    assert sync_keys.keys_in_file(first_path.read_text(encoding="utf-8")) == [clash_a]
    assert sync_keys.keys_in_file(second_path.read_text(encoding="utf-8")) == [clash_b]


def test_ring_unseals_with_either_of_two_keys_and_refuses_unknown_with_real_age(
    real_cipher: None,
) -> None:
    sealed_1 = adapters.seal(b"one", K1)
    sealed_2 = adapters.seal(b"two", K2)
    sealed_other = adapters.seal(b"three", _key(40, "C"))
    ring = sync_keys.ring_text([K1, K2])

    assert adapters.unseal(sealed_1, ring) == b"one"
    assert adapters.unseal(sealed_2, ring) == b"two"
    with pytest.raises(adapters.CannotOpen):
        adapters.unseal(sealed_other, ring)


@pytest.mark.django_db
def test_load_keys_writes_missing_file_for_ring_key_and_never_rewrites_it(
    keys: FakeKeys, drive: Path
) -> None:
    base = drive.parent
    keys.set(K1)
    # No Machine yet: load_keys reads only and writes nothing.
    assert services.load_keys() == services.Keys(ring=K1, sealing=None)
    assert list(base.iterdir()) == []

    services.set_machine_name("desktop")
    loaded = services.load_keys()
    assert loaded == services.Keys(ring=K1, sealing=K1)
    [written] = list(base.glob("PV-Chia-khoa*.txt"))
    assert written.name == sync_keys.key_file_name(K1, long=False)
    before = (written.read_bytes(), written.stat().st_mtime_ns)

    # Set an older mtime to prove a second load_keys never rewrites the file.
    earlier = before[1] - 10_000_000_000
    os.utime(written, ns=(earlier, earlier))
    assert services.load_keys() == services.Keys(ring=K1, sealing=K1)
    assert (written.read_bytes(), written.stat().st_mtime_ns) == (before[0], earlier)


@pytest.mark.django_db
def test_load_keys_reads_file_only_drive_clash_copy_and_unions_with_older_sealing(
    keys: FakeKeys, drive: Path
) -> None:
    base = drive.parent
    services.set_machine_name("desktop")
    # Drive clash copy name is read.
    clash = base / "PV-Chia-khoa-20261222-AAAAAAAA (1).txt"
    clash.write_text(sync_keys.key_file_text(K1), encoding="utf-8")

    # File only: ring is populated from the clash copy without creating a duplicate file.
    loaded = services.load_keys()
    assert loaded == services.Keys(ring=K1, sealing=K1)
    assert keys.get() == K1
    assert [p.name for p in base.glob("PV-Chia-khoa*.txt")] == [clash.name]

    # Ring has a newer key K2, folder has K1: union, K2 gets its file, sealing stays K1.
    keys.set(K2)
    loaded = services.load_keys()
    assert loaded == services.Keys(ring=sync_keys.ring_text([K1, K2]), sealing=K1)
    assert keys.get() == sync_keys.ring_text([K1, K2])
    assert sorted(p.name for p in base.glob("PV-Chia-khoa*.txt")) == sorted(
        [clash.name, sync_keys.key_file_name(K2, long=False)]
    )


@pytest.mark.django_db(transaction=True)
def test_unwritable_key_file_refuses_push_backup_and_image_key_but_keeps_opening(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    services.set_machine_name("desktop")
    keys.set(K1)
    story = make_fiction("Truyện không ghi được chìa khóa")

    def refuse_write(base: Path, name: str, text: str) -> Path:
        raise PermissionError("read-only sync base folder")

    monkeypatch.setattr(adapters, "write_key_file", refuse_write)

    with caplog.at_level(logging.WARNING):
        loaded = services.load_keys()
    assert loaded == services.Keys(ring=K1, sealing=None)
    assert keys.get() == K1  # key never lost
    assert K1 not in caplog.text

    # Opening still works with the ring as it is.
    assert services.open_secret(adapters.seal(b"ok", K1)) == b"ok"

    # Push refused with SyncFolderFailed, nothing written.
    with pytest.raises(services.SyncFolderFailed):
        services.push(now=T1)
    assert not drive.exists() or not list(drive.iterdir())

    # Backup refused with folder problem, nothing written.
    backup_dir = drive.parent / "PV-Backup"
    with pytest.raises(services.BackupError) as backup_exc:
        services.backup_now(now=T1)
    assert backup_exc.value.problem == "folder"
    assert not backup_dir.exists() or not list(backup_dir.iterdir())

    # Image key refused with SyncFolderFailed, nothing written.
    media_dir = drive.parent / "PV-Media"
    with pytest.raises(services.SyncFolderFailed):
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            now=T1,
        )
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()
    assert K1 not in caplog.text


@pytest.mark.django_db
def test_old_passphrase_in_ring_is_never_published_to_a_key_file(
    keys: FakeKeys, drive: Path
) -> None:
    base = drive.parent
    services.set_machine_name("desktop")
    legacy = "passphrase cu cua may nay"
    keys.set(legacy)

    loaded = services.load_keys()
    assert loaded == services.Keys(ring=legacy, sealing=None)
    assert list(base.glob("PV-Chia-khoa*.txt")) == []
    assert keys.get() == legacy  # never dropped

    # Once a generated key file arrives, sealing uses it and the legacy line stays in ring.
    adapters.write_key_file(base, sync_keys.key_file_name(K1), sync_keys.key_file_text(K1))
    loaded = services.load_keys()
    assert loaded == services.Keys(ring=sync_keys.ring_text([legacy, K1]), sealing=K1)
    assert keys.get() == sync_keys.ring_text([legacy, K1])
    assert [p.name for p in base.glob("PV-Chia-khoa*.txt")] == [sync_keys.key_file_name(K1)]


@pytest.mark.django_db
def test_ring_keeps_at_most_15_oldest_keys_while_later_files_still_open(
    keys: FakeKeys, drive: Path
) -> None:
    base = drive.parent
    services.set_machine_name("desktop")
    all_twenty = [_key(i) for i in range(20)]
    for key in all_twenty:
        adapters.write_key_file(base, sync_keys.key_file_name(key), sync_keys.key_file_text(key))

    loaded = services.load_keys()
    assert loaded is not None
    assert loaded.sealing == all_twenty[0]
    assert sync_keys.ring_lines(keys.get() or "") == all_twenty[:15]
    assert sync_keys.ring_lines(loaded.ring) == all_twenty
    # A payload sealed with the 20th key still opens from the files.
    assert services.open_secret(adapters.seal(b"late", all_twenty[19])) == b"late"


@pytest.mark.django_db
def test_unreadable_folder_leaves_ring_as_is_and_keeps_opening(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> None:
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("blocked", encoding="utf-8")
    services.set_machine_name("desktop")  # a new name is checked against a readable folder
    settings.SYNC_DIR = blocked
    keys.set(K1)

    loaded = services.load_keys()
    assert loaded == services.Keys(ring=K1, sealing=None)
    assert keys.get() == K1
    assert services.open_secret(adapters.seal(b"ok", K1)) == b"ok"
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).key_text == (
        "có ở máy này; chưa đọc được thư mục đồng bộ"
    )


@pytest.mark.django_db
def test_opening_with_a_key_of_the_ring_uses_no_folder(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.set_machine_name("desktop")
    keys.set(sync_keys.ring_text([K1, K2]))

    def forbidden(*args: object) -> None:
        raise AssertionError("the sync folder was used")

    monkeypatch.setattr(adapters, "sync_base_dir", forbidden)
    monkeypatch.setattr(adapters, "read_key_files", forbidden)
    assert services.open_secret(adapters.seal(b"one", K1)) == b"one"
    assert services.open_secret(adapters.seal(b"two", K2)) == b"two"


@pytest.mark.django_db
def test_opening_writes_no_key_file_and_no_ring_and_the_next_sync_repairs_both(
    keys: FakeKeys, drive: Path
) -> None:
    base = drive.parent
    services.set_machine_name("desktop")
    keys.set(K1)
    in_file = adapters.write_key_file(
        base, sync_keys.key_file_name(K2), sync_keys.key_file_text(K2)
    )

    assert services.open_secret(adapters.seal(b"one", K1)) == b"one"
    assert services.open_secret(adapters.seal(b"two", K2)) == b"two"  # only in the folder
    with pytest.raises(services.SecretCannotOpen):
        services.open_secret(adapters.seal(b"other", _key(40, "C")))

    assert list(base.iterdir()) == [in_file]
    assert keys.get() == K1

    services.sync_now(now=T2)
    assert (base / sync_keys.key_file_name(K1)).is_file()
    assert keys.get() == sync_keys.ring_text([K1, K2])


@pytest.mark.django_db
@pytest.mark.parametrize("ring", [[K1, K2], []])
def test_opening_tries_each_key_once(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch, ring: list[str]
) -> None:
    class Noting(FakeCipher):
        def decrypt(self, data: bytes, secret: str) -> bytes:
            tried.append(secret)
            return super().decrypt(data, secret)

    tried: list[str] = []
    in_folder = [K1, K2, _key(50, "D")]
    services.set_machine_name("desktop")
    if ring:
        keys.set(sync_keys.ring_text(ring))
    for key in in_folder:
        adapters.write_key_file(
            drive.parent, sync_keys.key_file_name(key), sync_keys.key_file_text(key)
        )
    sealed = adapters.seal(b"other", _key(40, "C"))
    monkeypatch.setattr(adapters, "cipher", Noting())
    with pytest.raises(services.SecretCannotOpen):
        services.open_secret(sealed)
    assert tried == in_folder


@pytest.mark.django_db
def test_opening_without_any_key_says_why(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sealed = adapters.seal(b"one", K1)
    keys.set(K1)
    with pytest.raises(services.NotSetUp):  # a key, but no machine
        services.open_secret(sealed)
    services.set_machine_name("desktop")
    keys.stored = None
    with pytest.raises(services.NotSetUp):
        services.open_secret(sealed)

    def unreadable(base: Path) -> tuple[list[str], bool]:
        raise PermissionError("synthetic")

    monkeypatch.setattr(adapters, "read_key_files", unreadable)
    with pytest.raises(services.SyncFolderFailed):
        services.open_secret(sealed)
    keys.set(K2)
    with pytest.raises(services.SecretCannotOpen):
        services.open_secret(sealed)


@pytest.mark.django_db
def test_reading_keys_uses_first_line_for_sealing_only_when_folder_is_unset(
    keys: FakeKeys, settings: Settings
) -> None:
    settings.SYNC_DIR = None
    keys.set(K1)
    assert read_key_sources().to_keys() == services.Keys(ring=K1, sealing=K1)
    assert services.load_keys() == services.Keys(ring=K1, sealing=K1)


@pytest.mark.django_db
def test_ring_write_failure_is_logged_without_key_and_does_not_fail(
    keys: FakeKeys, drive: Path, caplog: pytest.LogCaptureFixture
) -> None:
    base = drive.parent
    services.set_machine_name("desktop")
    adapters.write_key_file(base, sync_keys.key_file_name(K1), sync_keys.key_file_text(K1))

    def fail_set(passphrase: str) -> None:
        raise adapters.KeyStoreError

    keys.set = fail_set  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        loaded = services.load_keys()
    assert loaded == services.Keys(ring=K1, sealing=K1)
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert K1 not in caplog.text


@pytest.mark.django_db
def test_real_credential_manager_translates_plain_backend_exception_on_set(
    drive: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class FakeCredWriteError(Exception):
        pass

    base = drive.parent
    services.set_machine_name("desktop")
    adapters.write_key_file(base, sync_keys.key_file_name(K1), sync_keys.key_file_text(K1))

    monkeypatch.setattr(adapters, "keys", adapters.CredentialManagerKeys())
    monkeypatch.setattr(keyring, "get_password", lambda service, entry: None)

    def raise_backend_error(service: str, entry: str, value: str) -> None:
        raise FakeCredWriteError(f"CredWrite failed for {value}")

    monkeypatch.setattr(keyring, "set_password", raise_backend_error)
    with caplog.at_level(logging.WARNING):
        loaded = services.load_keys()
    assert loaded == services.Keys(ring=K1, sealing=K1)
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert K1 not in caplog.text


@pytest.mark.django_db(transaction=True)
def test_two_machines_turned_on_before_drive_caught_up_share_keys_and_seal_with_older(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Desktop turned on at T1 (older key K1) and laptop turned on at T2 (newer key K2)
    before Drive caught up. Once files merge, both rings hold [K1, K2], both seal with K1,
    and each opens the other's bundles, backups and image keys."""
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    base = drive.parent

    # 1. Laptop turned on offline at T2, making K2 and writing its files.
    laptop_base = tmp_path / "laptop-drive"
    laptop_sync = laptop_base / adapters.FOLDER_NAME
    laptop_backup = laptop_base / adapters.BACKUP_FOLDER_NAME
    laptop_media_keys = laptop_base / adapters.MEDIA_FOLDER_NAME / "keys"
    laptop_key = sync_keys.make_key(T2)
    laptop_base.mkdir()
    adapters.write_key_file(
        laptop_base, sync_keys.key_file_name(laptop_key), sync_keys.key_file_text(laptop_key)
    )
    laptop_sync.mkdir(parents=True)
    laptop_backup.mkdir(parents=True)
    laptop_media_keys.mkdir(parents=True)
    laptop_id = uuid4()
    (laptop_sync / "laptop.machine.age").write_bytes(
        bundle.make_machine_file(machine="laptop", machine_id=laptop_id, secret=laptop_key)
    )
    (laptop_sync / "laptop-000001.age").write_bytes(
        bundle.make_bundle([], machine="laptop", sequence=1, now=T2, secret=laptop_key)
    )
    laptop_backup_bytes = adapters.seal(gzip.compress(b"laptop-backup-v1"), laptop_key)
    (laptop_backup / "laptop-20261222-153500.bak.age").write_bytes(laptop_backup_bytes)
    laptop_img_key_bytes = adapters.seal(b"laptop-image-identity", laptop_key)
    (laptop_media_keys / f"{laptop_id}.age").write_bytes(laptop_img_key_bytes)

    # 2. Desktop turned on offline at T1 (older!), making K1, syncing, backing up, adding an image.
    desktop = services.turn_on(name="desktop", now=T1)
    desktop_key = keys.get()
    assert desktop_key is not None
    assert sync_keys.KEY.fullmatch(desktop_key)
    story = make_fiction("Truyện trước khi Drive đồng bộ CANARY-PRIVATE")
    [pic] = add_media(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        files=[upload(data=private_picture())],
        now=T1,
    )
    assert services.sync_now(now=T1).sent == 1
    backup_1 = services.backup_now(now=T1)

    # 3. Drive catches up: laptop's files arrive in desktop's base folder.
    for src in laptop_base.rglob("*"):
        if src.is_file():
            dst = base / src.relative_to(laptop_base)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    # 4. Desktop syncs: ring gets [K1, K2], pulls laptop's bundle (sealed with K2),
    # opens laptop's backup and image key, and seals new bundle/backup with K1 (the older).
    make_fiction("Truyện sau khi gộp")
    result = services.sync_now(now=T2)
    assert (result.sent, result.received, result.applied) == (2, 1, 1)
    expected_ring = sync_keys.ring_text([desktop_key, laptop_key])
    assert keys.get() == expected_ring
    assert not SyncProblem.objects.exists()

    # Desktop's new bundle 2 and backup are sealed with the older key (desktop_key).
    bundle_2 = (drive / "desktop-000002.age").read_bytes()
    assert bundle.read_bundle(bundle_2, secret=desktop_key).sequence == 2
    with pytest.raises(bundle.UnreadableBundle):
        bundle.read_bundle(bundle_2, secret=laptop_key)

    backup_2 = services.backup_now(now=T2 + timedelta(seconds=5))
    backup_2_bytes = (base / "PV-Backup" / backup_2).read_bytes()
    assert gzip.decompress(adapters.unseal(backup_2_bytes, desktop_key))
    # Desktop opens laptop's backup and image key (sealed with K2).
    opened_laptop_backup = gzip.decompress(adapters.unseal(laptop_backup_bytes, expected_ring))
    assert opened_laptop_backup == b"laptop-backup-v1"
    assert services.open_secret(laptop_img_key_bytes) == b"laptop-image-identity"

    # 5. Simulate laptop syncing against the merged folder: laptop starts with ring=[K2].
    Machine.objects.all().delete()
    Machine.objects.create(name="laptop", machine_id=laptop_id, sequence=1)
    keys.set(laptop_key)
    image_keys._identities.clear()
    image_keys._retry_key_after.clear()
    drop_copies()
    loaded_laptop = services.load_keys()
    assert loaded_laptop == services.Keys(ring=expected_ring, sealing=desktop_key)
    assert keys.get() == expected_ring
    # Laptop seals with the older key (desktop_key) and opens desktop's files.
    assert bundle.read_bundle(
        (drive / "desktop-000001.age").read_bytes(), secret=loaded_laptop.ring
    )
    assert gzip.decompress(
        adapters.unseal((base / "PV-Backup" / backup_1).read_bytes(), loaded_laptop.ring)
    )
    assert read_picture(pic.pk, mode=PrivacyMode.PRIVATE, small=False).data == private_picture()
    sealed_by_laptop = services.seal_secret(b"new-laptop-secret")
    assert adapters.unseal(sealed_by_laptop, desktop_key) == b"new-laptop-secret"
    # No key file was lost or overwritten.
    assert sorted(
        k for text in adapters.key_file_texts(base) for k in sync_keys.keys_in_file(text)
    ) == [desktop_key, laptop_key]
    assert desktop.name == "desktop"


def test_windows_power_status_flag_mapping() -> None:
    assert adapters.battery_flag_has_battery(1) is True
    assert adapters.battery_flag_has_battery(8) is True
    assert adapters.battery_flag_has_battery(0) is True
    assert adapters.battery_flag_has_battery(128) is False
    assert adapters.battery_flag_has_battery(255) is False


def test_keys_module_has_no_django_imports() -> None:
    source = Path(sync_keys.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)] + [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    assert all(module.split(".")[0] != "django" for module in modules)


def test_key_file_helpers_refuse_non_generated_key_without_leaking_secret() -> None:
    legacy = "my-secret-CANARY-PRIVATE-passphrase"
    with pytest.raises(ValueError, match="Not a generated sync key") as name_exc:
        sync_keys.key_file_name(legacy)
    assert legacy not in str(name_exc.value)
    with pytest.raises(ValueError, match="Not a generated sync key") as text_exc:
        sync_keys.key_file_text(legacy)
    assert legacy not in str(text_exc.value)


@pytest.mark.django_db
def test_reading_keys_reads_files_handles_unreadable_folder_and_returns_none_when_empty(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    assert read_key_sources().to_keys() is None
    assert services.load_keys() is None
    adapters.write_key_file(drive.parent, sync_keys.key_file_name(K1), sync_keys.key_file_text(K1))
    assert read_key_sources().to_keys() == services.Keys(ring=K1, sealing=K1)
    assert keys.get() is None  # read-only: never writes Credential Manager

    blocked = tmp_path / "blocked-file"
    blocked.write_text("not a dir", encoding="utf-8")
    settings.SYNC_DIR = blocked
    assert read_key_sources().to_keys() is None
    keys.set(K2)
    assert read_key_sources().to_keys() == services.Keys(ring=K2, sealing=None)

    settings.SYNC_DIR = None
    keys.stored = None
    assert services.load_keys() is None


@pytest.mark.django_db(transaction=True)
def test_restore_with_wrong_key_reports_key_error_without_passphrase(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    settings.APP_PORT = 0
    services.turn_on(name="desktop", now=T1)
    name = services.backup_now(now=T1)
    adapters.database_copy.copy_to(data_dir / "vault.sqlite3")
    for path in drive.parent.glob("PV-Chia-khoa*.txt"):
        path.unlink()
    keys.set(K2)

    with pytest.raises(services.BackupError) as exc:
        services.restore_backup(name, now=T1)
    assert str(exc.value) == "Không mở được bản sao lưu: file hỏng hoặc thiếu chìa khóa."
    assert "passphrase" not in str(exc.value).casefold()


@pytest.mark.django_db(transaction=True)
def test_restore_opens_backup_sealed_with_second_key_in_ring(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    settings.APP_PORT = 0
    # Start with only K2 (newer): backup is sealed with K2.
    services.set_machine_name("desktop")
    keys.set(K2)
    kept = make_fiction("Truyện trong bản sao lưu khóa thứ hai")
    name = services.backup_now(now=T2)
    dropped = make_fiction("Truyện tạo sau bản sao lưu")
    adapters.database_copy.copy_to(data_dir / "vault.sqlite3")

    # Older K1 arrives so the ring is K1 (first) then K2 (second).
    adapters.write_key_file(drive.parent, sync_keys.key_file_name(K1), sync_keys.key_file_text(K1))
    loaded = services.load_keys()
    assert loaded == services.Keys(ring=sync_keys.ring_text([K1, K2]), sealing=K1)

    assert services.restore_backup(name, now=T2) is True
    with closing(sqlite3.connect(data_dir / "vault.sqlite3")) as restored:
        ids = {row[0] for row in restored.execute("SELECT id FROM vault_entry").fetchall()}
    assert kept.pk.hex in ids
    assert dropped.pk.hex not in ids


@pytest.mark.django_db
def test_load_keys_reads_valid_file_beside_non_utf8_file_and_key_named_directory(
    keys: FakeKeys, drive: Path
) -> None:
    base = drive.parent
    services.set_machine_name("desktop")
    adapters.write_key_file(base, sync_keys.key_file_name(K1), sync_keys.key_file_text(K1))
    (base / "PV-Chia-khoa-x.txt").write_bytes(b"\xff\xfe\x00\x80")
    (base / "PV-Chia-khoa-y.txt").mkdir()

    assert services.load_keys() == services.Keys(ring=K1, sealing=K1)
    assert keys.get() == K1
