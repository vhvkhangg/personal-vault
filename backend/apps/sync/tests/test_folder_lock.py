"""Using the sync folder and changing it exclude each other (docs/modules/sync.md → Turning on
from the page (S5b)): a sync, a backup or a new picture never sees the folder or the name
change under it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from django.db.models.signals import post_save
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters as media_adapters
from apps.media import services as media
from apps.media.models import Media
from apps.media.tests.factories import upload
from apps.sync import adapters, services
from apps.sync.models import Machine
from apps.sync.services.lock import changing_folder, sync_lock, using_folder
from apps.sync.tests.fakes import FakeKeys
from shared.privacy import PrivacyMode
from shared.sync_folder import read_sync_folder

NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
TIMEOUT = 10


def _in_thread(run: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_any_number_use_the_folder_at_once_and_a_change_refuses_at_once() -> None:
    both = threading.Barrier(3)
    leave = threading.Event()

    def use() -> None:
        with using_folder():
            both.wait(TIMEOUT)
            leave.wait(TIMEOUT)

    users = [_in_thread(use), _in_thread(use)]
    both.wait(TIMEOUT)  # both are inside at the same time
    with pytest.raises(services.SyncBusy), changing_folder():
        pytest.fail("changed while in use")
    leave.set()
    for user in users:
        user.join(TIMEOUT)
    with changing_folder():
        pass  # free again


@pytest.mark.parametrize("use", [using_folder, sync_lock])
def test_a_user_waits_while_the_folder_is_being_changed(use: Callable[[], Any]) -> None:
    order: list[str] = []
    asking, inside = threading.Event(), threading.Event()

    def run() -> None:
        asking.set()
        with use():
            order.append("used")
            inside.set()

    with changing_folder():
        user = _in_thread(run)
        assert asking.wait(TIMEOUT)
        assert not inside.wait(0.05)
        with pytest.raises(services.SyncBusy), changing_folder():
            pytest.fail("two changes at once")
        order.append("changed")
    user.join(TIMEOUT)
    assert order == ["changed", "used"]


def test_a_user_inside_a_user_never_waits_for_a_refused_change() -> None:
    with sync_lock():
        with pytest.raises(services.SyncBusy), changing_folder():
            pytest.fail("changed while in use")
        with using_folder():  # the backup inside a sync
            pass
        with pytest.raises(services.SyncBusy), changing_folder():
            pytest.fail("the inner user let go of the outer one")


def test_an_error_inside_lets_go() -> None:
    with pytest.raises(RuntimeError), using_folder():
        raise RuntimeError
    with pytest.raises(RuntimeError), changing_folder():
        raise RuntimeError
    with using_folder():
        pass


@pytest.fixture
def on(keys: FakeKeys, google: Path) -> Path:
    services.turn_on(name="desktop", now=NOW)
    return google


def _changes_are_refused(folder: Path) -> None:
    other = folder.with_name("Other")
    changes: tuple[Callable[[], object], ...] = (
        lambda: services.change_folder(folder=other, now=NOW),
        lambda: services.turn_on(folder=folder, now=NOW),
        lambda: services.rename_machine("laptop"),
    )
    for change in changes:
        with pytest.raises(services.SyncBusy):
            change()


@pytest.mark.django_db
def test_a_picture_holds_the_folder_until_its_row_is_saved(
    on: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    real = media_adapters.key_cipher

    class ChangesWhileSealing:
        def new_identity(self) -> str:
            return real.new_identity()

        def is_identity(self, text: str) -> bool:
            return real.is_identity(text)

        def encrypt(self, data: bytes, *, identity: str) -> bytes:
            _changes_are_refused(on)
            seen.append("file")
            return real.encrypt(data, identity=identity)

        def decrypt(self, data: bytes, *, identity: str) -> bytes:
            return real.decrypt(data, identity=identity)

    def row_saved(**kwargs: Any) -> None:
        _changes_are_refused(on)
        seen.append("row")

    monkeypatch.setattr(media_adapters, "key_cipher", ChangesWhileSealing())
    post_save.connect(row_saved, sender=Media)
    try:
        media.add_media(
            make_fiction().pk, mode=PrivacyMode.PRIVATE, files=[upload()], private=False
        )
    finally:
        post_save.disconnect(row_saved, sender=Media)
    assert seen == ["file", "file", "row"]
    assert read_sync_folder(Path(settings.DATA_DIR)) == on
    with pytest.raises(services.PicturesInOldFolder):  # free again, and the row is seen
        services.change_folder(folder=on.with_name("Other"), now=NOW)


@pytest.mark.django_db
@pytest.mark.parametrize("start", ["backup_now", "backup_if_due", "sync_now"])
def test_a_backup_holds_the_folder_alone_or_inside_a_sync(
    on: Path, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    make_fiction()
    sealed: list[bytes] = []
    real_seal = adapters.seal

    def seal(data: bytes, secret: str) -> bytes:
        _changes_are_refused(on)
        sealed.append(data)
        return real_seal(data, secret)

    monkeypatch.setattr(adapters, "seal", seal)
    getattr(services, start)(now=NOW)
    assert sealed
    assert Machine.objects.get().last_backup_name.startswith("desktop-")
    assert list((on / "PV-Backup").iterdir())
