"""Image keys travel in every backup, and the page says which are not kept yet
(docs/modules/media.md → S6a). `media` does the work through `sync.hooks`."""

from __future__ import annotations

import gzip
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters as media_adapters
from apps.media import services as media
from apps.media.errors import MediaFileMissing
from apps.media.models import Media, MediaKey
from apps.media.selectors import key_note
from apps.media.services import keys as image_keys
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.sync import adapters, hooks, selectors, services
from apps.sync.models import Machine
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
PAGE = "/admin/sync/machine/"
pytestmark = pytest.mark.django_db(transaction=True)


def _note(count: int) -> str:
    return (
        f"Chưa sao lưu được chìa khóa của {count} ảnh: Google Drive đang tải hoặc thiếu chìa "
        "khóa đồng bộ. App tự thử lại ở lần sao lưu tới."
    )


@pytest.fixture
def base(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Path:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    settings.APP_PORT = 0
    keys.set(SECRET)
    services.set_machine_name("desktop")
    monkeypatch.setattr(image_keys, "_identities", {})
    monkeypatch.setattr(image_keys, "_retry_key_after", {})
    return drive.parent


def _other_key(base: Path) -> tuple[UUID, bytes]:
    """The laptop's key file, as Drive brings it."""
    key_id = uuid4()
    identity = media_adapters.key_cipher.new_identity()
    sealed = adapters.seal(identity.encode("ascii"), SECRET)
    path = base / "PV-Media" / media.key_path(key_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sealed)
    return key_id, sealed


def _add() -> Media:
    [row] = media.add_media(
        make_fiction("Truyện CANARY-PRIVATE", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        private=False,
        now=NOW,
    )
    return row


def _push(*, now: datetime) -> None:
    assert services.sync_now(now=now).sent == 1


@pytest.mark.parametrize("make", [services.backup_now, services.backup_if_due, _push])
def test_every_backup_holds_the_keys_found_in_the_folder(
    base: Path, tmp_path: Path, make: Callable[..., object]
) -> None:
    own = _add().key
    other, sealed = _other_key(base)

    make(now=NOW)

    [file] = (base / "PV-Backup").iterdir()
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes(gzip.decompress(adapters.unseal(file.read_bytes(), SECRET)))
    with closing(sqlite3.connect(copy)) as db:
        rows = dict(db.execute("SELECT key, sealed FROM media_mediakey").fetchall())
    own_file = base / "PV-Media" / media.key_path(own)
    assert rows == {own.hex: own_file.read_bytes(), other.hex: sealed}


def test_a_backup_puts_a_missing_key_file_back(base: Path) -> None:
    path = base / "PV-Media" / media.key_path(_add().key)
    before = path.read_bytes()
    path.unlink()
    services.backup_now(now=NOW)
    assert path.read_bytes() == before


def test_a_failing_hook_does_not_fail_the_backup_or_the_next_hook(
    base: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[datetime] = []

    def broken(*, now: datetime) -> None:
        raise OSError(f"cannot read {base} with {SECRET}")

    def no_note(*, mode: PrivacyMode) -> None:
        return None

    monkeypatch.setattr(hooks, "_hooks", {})
    hooks.register("broken", before_backup=broken, note=no_note)
    hooks.register("next", before_backup=lambda *, now: ran.append(now), note=no_note)
    with caplog.at_level(logging.DEBUG):
        name = services.backup_now(now=NOW)
    assert (base / "PV-Backup" / name).is_file()
    assert ran == [NOW]
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.last_backup_name) == ("", name)
    assert "broken" in caplog.text
    assert "OSError" in caplog.text
    assert SECRET not in caplog.text
    assert str(base) not in caplog.text


def test_a_restored_backup_opens_its_pictures_with_no_key_file(
    base: Path, settings: Settings
) -> None:
    row = _add()
    name = services.backup_now(now=NOW)
    (base / "PV-Media" / media.key_path(row.key)).unlink()
    MediaKey.objects.all().delete()
    image_keys._identities.clear()
    with pytest.raises(MediaFileMissing):
        media.read_picture(row.pk, mode=PRIVATE, small=False)
    live = Path(settings.DATA_DIR) / "vault.sqlite3"
    adapters.database_copy.copy_to(live)

    assert services.restore_backup(name, now=NOW)

    with closing(sqlite3.connect(live)) as restored:
        restored.backup(connection.connection)
    assert not list((base / "PV-Media" / "keys").iterdir())
    assert media.read_picture(row.pk, mode=PRIVATE, small=False).data == private_picture()


def test_the_page_counts_the_images_whose_key_is_not_kept_until_a_backup_keeps_it(
    base: Path,
) -> None:
    entries = [make_fiction("Truyện A"), make_fiction("Truyện CANARY-PRIVATE", nsfw=True)]
    for color, entry in zip(("red", "blue", "green"), (*entries, entries[0]), strict=True):
        media.add_media(
            entry.pk,
            mode=PRIVATE,
            files=[upload(data=picture_bytes(color=color))],
            private=False,
            now=NOW,
        )
    client = make_owner_client()
    unlock(client)
    assert key_note(mode=PRIVATE) is None
    assert selectors.machine_status(mode=PRIVATE).notes == []
    assert "Chưa sao lưu được chìa khóa" not in client.get(PAGE).content.decode()

    MediaKey.objects.all().delete()  # as before this machine kept keys
    vault.trash_entry(entries[1].pk, mode=PRIVATE, now=NOW)

    assert key_note(mode=PRIVATE) == _note(3)
    assert selectors.machine_status(mode=PRIVATE).notes == [_note(3)]
    page = client.get(PAGE).content.decode()
    assert f"<p>{_note(3)}</p>" in page
    assert page.index("Bản sao lưu gần nhất") < page.index(_note(3))
    assert key_note(mode=PUBLIC) is None
    assert hooks.page_notes(mode=PUBLIC) == []
    assert selectors.machine_status(mode=PUBLIC).notes == []

    services.backup_now(now=NOW + timedelta(minutes=1))
    assert key_note(mode=PRIVATE) is None
    assert "Chưa sao lưu được chìa khóa" not in client.get(PAGE).content.decode()


def test_public_mode_asks_no_note_even_when_a_hook_would_answer(
    base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hooks, "_hooks", {})
    hooks.register(
        "synthetic", before_backup=lambda *, now: None, note=lambda *, mode: "CANARY-PRIVATE"
    )
    assert selectors.machine_status(mode=PRIVATE).notes == ["CANARY-PRIVATE"]
    assert selectors.machine_status(mode=PUBLIC).notes == []
