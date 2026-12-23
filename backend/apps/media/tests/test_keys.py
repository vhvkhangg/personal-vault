"""The image keys kept in the database (docs/modules/media.md → S6a): losing a key file never
loses a picture."""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import OperationalError, connection
from django.db.models.signals import pre_save
from django.views.debug import ExceptionReporter

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, services
from apps.media.models import Media, MediaKey
from apps.media.services import keys as image_keys
from apps.media.tests.factories import T0, TEST_KEY, picture_bytes, private_picture, upload
from apps.sync import adapters as sync_adapters
from apps.sync import keys as sync_keys
from apps.sync import services as sync
from apps.sync.tests.fakes import make_unreadable
from apps.users.tests.test_privacy_http import FakeClock
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
OTHER_KEY = "pv1-20261214031000-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
FIRST = UUID("aaaaaaaa-0000-7000-8000-00000000000a")
SECOND = UUID("bbbbbbbb-0000-7000-8000-00000000000b")
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_keys, "_identities", {})
    monkeypatch.setattr(image_keys, "_retry_key_after", {})


@pytest.fixture
def drive(drive: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The sync folder of a machine with no room for copies: these tests are about the keys,
    so every picture is read from Drive (`test_copies.py` has the copies)."""
    monkeypatch.setattr(adapters, "free_bytes", lambda path: 0)
    return drive


def _restart() -> None:
    """The app starts again: nothing opened is remembered."""
    image_keys._identities.clear()
    image_keys._retry_key_after.clear()


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Every sealed key given to `open_secret`, which takes 2 s each in real use."""
    seen: list[bytes] = []
    real = sync.open_secret

    def counting(data: bytes) -> bytes:
        seen.append(data)
        return real(data)

    monkeypatch.setattr(sync, "open_secret", counting)
    return seen


def _sealed_key(*, secret: str = TEST_KEY) -> bytes:
    identity = adapters.key_cipher.new_identity()
    return sync_adapters.seal(identity.encode("ascii"), secret)


def _put(drive: Path, name: str, data: bytes) -> Path:
    path = drive / "keys" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _add(*, color: str = "red", mode: PrivacyMode = PRIVATE) -> Media:
    [row] = services.add_media(
        make_fiction(f"Synthetic {color} picture").pk,
        mode=mode,
        files=[upload(data=picture_bytes(color=color))],
        now=T0,
    )
    return row


def _opens(row: Media, *, color: str, mode: PrivacyMode = PRIVATE) -> bool:
    small = services.read_picture(row.pk, mode=mode, small=True)
    original = services.read_picture(row.pk, mode=mode, small=False)
    return original.data == picture_bytes(color=color) and small.content_type == "image/webp"


def _kept(key_id: UUID) -> bytes:
    return bytes(MediaKey.objects.get(pk=key_id).sealed)


def test_is_identity_accepts_only_an_image_key() -> None:
    cipher = adapters.X25519Cipher()
    assert cipher.is_identity(cipher.new_identity())
    for text in ("", "synthetic text", "AGE-SECRET-KEY-1", cipher.new_identity()[:-1]):
        assert not cipher.is_identity(text)


def test_the_index_still_finds_the_old_keys_past_a_damaged_page(tmp_path: Path) -> None:
    """A scan of the table ends at that page; each key here fills a page of its own."""
    path = tmp_path / "old.sqlite3"
    sealed = {UUID(int=number): bytes([number]) * 3000 for number in (1, 2, 3)}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA page_size = 4096")
        db.execute("CREATE TABLE media_mediakey (key char(32) PRIMARY KEY, sealed BLOB)")
        db.executemany(
            "INSERT INTO media_mediakey VALUES (?, ?)",
            [(key.hex, data) for key, data in sealed.items()],
        )
    content = path.read_bytes()
    start = content.index(sealed[UUID(int=1)]) // 4096 * 4096
    path.write_bytes(content[:start] + b"\xff" * 4096 + content[start + 4096 :])

    with closing(sqlite3.connect(path)) as db:
        found = dict(adapters.old_keys(db))

    assert found == {**sealed, UUID(int=1): None}


# --- this machine's own key ---------------------------------------------------------------


def test_a_new_key_is_kept_with_exactly_the_bytes_of_its_file(drive: Path) -> None:
    row = _add()
    kept = MediaKey.objects.get()
    assert kept.pk == row.key == sync.machine_key_id()
    assert bytes(kept.sealed) == (drive / services.key_path(row.key)).read_bytes()
    assert str(kept) == str(row.key)


def test_a_new_key_is_kept_before_a_picture_is_sealed(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NoPictures(adapters.MediaFolder):
        def write_new(self, rel: str, data: bytes) -> None:
            if not rel.startswith("keys/"):
                raise OSError("synthetic full disk")
            super().write_new(rel, data)

    monkeypatch.setattr(adapters, "media_folder", lambda: NoPictures(drive))
    with pytest.raises(sync.SyncFolderFailed):
        _add()
    key_id = sync.machine_key_id()
    assert not Media.objects.exists()
    assert _kept(key_id) == (drive / services.key_path(key_id)).read_bytes()


@contextmanager
def _busy_database(key_id: UUID) -> Iterator[None]:
    """SQLite is busy whenever the copy of `key_id` is saved."""

    def refuse(instance: MediaKey, **kwargs: Any) -> None:
        if instance.pk == key_id:
            raise OperationalError("database is locked: synthetic detail")

    pre_save.connect(refuse, sender=MediaKey)
    try:
        yield
    finally:
        pre_save.disconnect(refuse, sender=MediaKey)


def test_a_key_file_left_without_a_kept_copy_is_kept_before_it_seals(drive: Path) -> None:
    key_id = sync.machine_key_id()
    path = drive / services.key_path(key_id)
    with _busy_database(key_id), pytest.raises(OperationalError):
        _add()
    assert path.is_file()
    assert not MediaKey.objects.exists()

    row = _add()

    assert _kept(key_id) == path.read_bytes()
    path.unlink()
    _restart()
    assert _opens(row, color="red")


@pytest.mark.parametrize("has_image", [True, False])
def test_a_kept_key_goes_back_instead_of_a_second_one(drive: Path, has_image: bool) -> None:
    first = _add()
    path = drive / services.key_path(first.key)
    before = path.read_bytes()
    if not has_image:
        services.delete_media(first.pk, mode=PRIVATE)
    path.unlink()
    _restart()

    second = _add(color="blue")

    assert second.key == first.key
    assert path.read_bytes() == before == _kept(first.key)
    _restart()
    assert _opens(second, color="blue")
    if has_image:
        assert _opens(first, color="red")


def test_a_key_made_first_by_another_process_is_the_one_used(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = _sealed_key()

    class Raced(adapters.MediaFolder):
        def write_new(self, rel: str, data: bytes) -> None:
            if rel.startswith("keys/"):
                _put(drive, rel.removeprefix("keys/"), theirs)
            super().write_new(rel, data)

    monkeypatch.setattr(adapters, "media_folder", lambda: Raced(drive))
    row = _add()
    assert (drive / services.key_path(row.key)).read_bytes() == theirs == _kept(row.key)
    _restart()
    assert _opens(row, color="red")


def test_a_key_still_in_memory_is_written_again_when_nothing_is_kept(drive: Path) -> None:
    first = _add()
    original = (drive / services.original_path(first)).read_bytes()
    services.delete_media(first.pk, mode=PRIVATE)
    MediaKey.objects.all().delete()
    (drive / services.key_path(first.key)).unlink()

    second = _add(color="blue")

    _restart()
    opened = image_keys.open_sealed(
        original, key_id=second.key, folder=adapters.media_folder(), mode=PRIVATE
    )
    assert opened == picture_bytes()


# --- keeping the key files -------------------------------------------------------------------


def test_the_other_machines_key_is_kept_and_opened_once(drive: Path, opened: list[bytes]) -> None:
    sealed = _sealed_key()
    _put(drive, f"{FIRST}.age", sealed)
    services.keep_keys(now=T0)
    kept = MediaKey.objects.get()
    assert (kept.pk, bytes(kept.sealed), kept.kept_at) == (FIRST, sealed, T0)
    services.keep_keys(now=T0 + timedelta(days=1))
    assert opened == [sealed]
    assert MediaKey.objects.get().kept_at == T0


def test_a_key_that_does_not_open_is_kept_once_its_sync_key_is_here(drive: Path) -> None:
    sealed = _sealed_key(secret=OTHER_KEY)
    _put(drive, f"{FIRST}.age", sealed)
    services.keep_keys(now=T0)
    assert not MediaKey.objects.exists()
    sync_adapters.keys.set(sync_keys.ring_text([TEST_KEY, OTHER_KEY]))
    services.keep_keys(now=T0)  # at once: no waiting time as for a view
    assert _kept(FIRST) == sealed


@pytest.mark.parametrize("content", [b"synthetic text", b"\xff\xfe", b""])
def test_a_file_that_holds_no_image_key_is_not_kept(drive: Path, content: bytes) -> None:
    _put(drive, f"{FIRST}.age", sync_adapters.seal(content, TEST_KEY))
    services.keep_keys(now=T0)
    assert not MediaKey.objects.exists()


@pytest.mark.parametrize(
    "name",
    [
        "synthetic.age",
        f"{FIRST}.txt",
        f"{FIRST}",
        f"{FIRST.hex}.age",
        f"{str(FIRST).upper()}.age",
        f"{FIRST} (1).age",
        f"{{{FIRST}}}.age",
        f".{FIRST}.age.tmp",
    ],
)
def test_other_names_are_ignored(drive: Path, opened: list[bytes], name: str) -> None:
    _put(drive, name, _sealed_key())
    services.keep_keys(now=T0)
    assert not MediaKey.objects.exists()
    assert opened == []


def test_a_folder_and_a_file_above_10_kb_are_ignored(drive: Path, opened: list[bytes]) -> None:
    (drive / "keys" / f"{FIRST}.age").mkdir(parents=True)
    _put(drive, f"{SECOND}.age", bytes(10 * 1024 + 1))
    services.keep_keys(now=T0)
    assert opened == []
    just_fits = bytes(10 * 1024)
    _put(drive, f"{SECOND}.age", just_fits)
    services.keep_keys(now=T0)
    assert opened == [just_fits]
    assert not MediaKey.objects.exists()


def test_no_keys_folder_keeps_and_writes_nothing(drive: Path) -> None:
    services.keep_keys(now=T0)
    assert not MediaKey.objects.exists()
    assert not drive.exists()


def test_one_bad_file_does_not_stop_the_next(
    drive: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bad, good = _put(drive, f"{FIRST}.age", _sealed_key()), _sealed_key()
    _put(drive, f"{SECOND}.age", good)
    make_unreadable(monkeypatch, bad)
    with caplog.at_level(logging.DEBUG):
        services.keep_keys(now=T0)
    assert [row.pk for row in MediaKey.objects.all()] == [SECOND]
    assert str(FIRST) in caplog.text
    assert "PermissionError" in caplog.text
    assert "Drive could not read" not in caplog.text
    assert "PV-Media" not in caplog.text


def test_a_busy_database_for_one_key_does_not_stop_the_others(
    drive: Path, caplog: pytest.LogCaptureFixture
) -> None:
    third = UUID("cccccccc-0000-7000-8000-00000000000c")
    missing = _sealed_key()
    MediaKey.objects.create(key=third, sealed=missing, kept_at=T0)
    _put(drive, f"{FIRST}.age", _sealed_key())
    second = _put(drive, f"{SECOND}.age", _sealed_key()).read_bytes()
    with _busy_database(FIRST):
        services.keep_keys(now=T0)
    assert set(MediaKey.objects.values_list("pk", flat=True)) == {SECOND, third}
    assert _kept(SECOND) == second
    assert (drive / services.key_path(third)).read_bytes() == missing
    assert f"{FIRST} not kept (OperationalError)" in caplog.text
    assert "synthetic detail" not in caplog.text


def test_missing_files_are_written_again_with_the_same_bytes(drive: Path) -> None:
    own = _add().key
    _put(drive, f"{FIRST}.age", _sealed_key())
    services.keep_keys(now=T0)
    paths = [drive / services.key_path(key_id) for key_id in (own, FIRST)]
    before = [path.read_bytes() for path in paths]
    for path in paths:
        path.unlink()
    paths[0].parent.rmdir()
    services.keep_keys(now=T0)
    assert [path.read_bytes() for path in paths] == before


def test_keys_are_put_back_when_the_folder_cannot_be_listed_or_one_write_fails(
    drive: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key_id in (FIRST, SECOND):
        MediaKey.objects.create(key=key_id, sealed=_sealed_key(), kept_at=T0)

    class Failing(adapters.MediaFolder):
        def names(self, rel: str) -> list[str]:
            raise PermissionError("synthetic path C:/PV-Media")

        def write_new(self, rel: str, data: bytes) -> None:
            if str(FIRST) in rel:
                raise PermissionError("synthetic path C:/PV-Media")
            super().write_new(rel, data)

    monkeypatch.setattr(adapters, "media_folder", lambda: Failing(drive))
    services.keep_keys(now=T0)
    assert [path.name for path in (drive / "keys").iterdir()] == [f"{SECOND}.age"]
    assert str(FIRST) in caplog.text
    assert "PV-Media" not in caplog.text


def test_a_different_file_and_a_kept_copy_are_never_replaced(drive: Path) -> None:
    kept, in_file = _sealed_key(), _sealed_key()
    MediaKey.objects.create(key=FIRST, sealed=kept, kept_at=T0)
    path = _put(drive, f"{FIRST}.age", in_file)
    services.keep_keys(now=T0 + timedelta(days=1))
    assert path.read_bytes() == in_file
    assert _kept(FIRST) == kept


def test_a_gone_sync_folder_is_not_made_again(drive: Path, settings: Any, tmp_path: Path) -> None:
    MediaKey.objects.create(key=FIRST, sealed=_sealed_key(), kept_at=T0)
    settings.SYNC_DIR = None
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    write_sync_folder(settings.DATA_DIR, tmp_path / "gone")
    with pytest.raises(sync.SyncFolderFailed):
        services.keep_keys(now=T0)
    assert not (tmp_path / "gone").exists()


# --- opening and sealing with two copies ------------------------------------------------------


@pytest.mark.parametrize("newest_first", [True, False])
def test_pictures_of_two_keys_under_one_id_open_in_any_order(
    drive: Path, newest_first: bool
) -> None:
    by_kept = _add()
    path = drive / services.key_path(by_kept.key)
    in_file, kept = _sealed_key(), _kept(by_kept.key)
    path.write_bytes(in_file)
    _restart()
    by_file = _add(color="blue")  # the key in the file goes first
    path.unlink()
    MediaKey.objects.update(sealed=in_file)
    _restart()
    assert _opens(by_file, color="blue")
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(by_kept.pk, mode=PRIVATE, small=True)

    MediaKey.objects.update(sealed=kept)
    path.write_bytes(in_file)
    _restart()
    pictures = [(by_kept, "red"), (by_file, "blue")]
    for row, color in reversed(pictures) if newest_first else pictures:
        assert _opens(row, color=color)
    assert path.read_bytes() == in_file
    assert _kept(by_kept.key) == kept


@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_a_picture_opens_from_the_kept_key_when_the_file_is_missing(
    drive: Path, mode: PrivacyMode
) -> None:
    row = _add()
    path = drive / services.key_path(row.key)
    path.unlink()
    _restart()
    assert _opens(row, color="red", mode=mode)
    assert not path.exists()  # a view writes nothing


@pytest.mark.parametrize("damaged", [b"synthetic damage", None])
def test_a_damaged_key_file_leaves_pictures_and_uploads_working(
    drive: Path, damaged: bytes | None
) -> None:
    first = _add()
    path = drive / services.key_path(first.key)
    in_file = sync_adapters.seal(b"opens, but no key", TEST_KEY) if damaged is None else damaged
    path.write_bytes(in_file)
    _restart()
    assert _opens(first, color="red")
    second = _add(color="blue")
    assert path.read_bytes() == in_file
    path.unlink()
    _restart()
    assert _opens(second, color="blue")


def test_an_upload_fails_when_neither_copy_of_the_key_opens(drive: Path) -> None:
    row = _add()
    (drive / services.key_path(row.key)).write_bytes(b"synthetic damage")
    MediaKey.objects.update(sealed=b"synthetic damage too")
    _restart()
    with pytest.raises(errors.MediaCannotOpen):
        _add(color="blue")
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(row.pk, mode=PRIVATE, small=False)


def test_a_missing_file_with_an_unopenable_kept_key_cannot_open(drive: Path) -> None:
    row = _add()
    (drive / services.key_path(row.key)).unlink()
    MediaKey.objects.update(sealed=b"synthetic damage")
    _restart()
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(row.pk, mode=PRIVATE, small=False)


@pytest.mark.parametrize("key_file", ["same", "different", "damaged", "missing"])
def test_ten_views_of_a_damaged_picture_open_each_key_once(
    drive: Path, opened: list[bytes], monkeypatch: pytest.MonkeyPatch, key_file: str
) -> None:
    row = _add()
    monkeypatch.setattr(vault, "clock", FakeClock(T0))
    path = drive / services.key_path(row.key)
    kept = _kept(row.key)
    if key_file == "missing":
        path.unlink()
    elif key_file != "same":
        path.write_bytes(_sealed_key() if key_file == "different" else b"synthetic damage")
    in_file = path.read_bytes() if path.exists() else kept
    (drive / services.small_path(row)).write_bytes(b"synthetic damaged picture")
    _restart()
    opened.clear()
    for _ in range(10):
        with pytest.raises(errors.MediaCannotOpen):
            services.read_picture(row.pk, mode=PRIVATE, small=True)
    assert opened == ([kept] if in_file == kept else [in_file, kept])


@pytest.mark.parametrize("fails", ["key file", "kept copy"])
def test_an_error_while_looking_for_a_key_reports_no_key(
    drive: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    monkeypatch.setattr(sync_adapters, "cipher", sync_adapters.AgeCipher())  # hides the key
    row = _add()
    [identity] = image_keys._identities.values()
    (drive / services.small_path(row)).write_bytes(b"synthetic damaged picture")

    class Failing(adapters.MediaFolder):
        def read(self, rel: str) -> bytes:
            if fails == "key file" and rel.startswith("keys/"):
                raise RuntimeError("synthetic failure")
            return super().read(rel)

    def no_key_query(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if fails == "kept copy" and "media_mediakey" in sql:
            raise RuntimeError("synthetic failure")
        return execute(sql, params, many, context)

    monkeypatch.setattr(adapters, "media_folder", lambda: Failing(drive))
    with (
        connection.execute_wrapper(no_key_query),
        pytest.raises(RuntimeError, match="synthetic failure") as caught,
    ):
        services.read_picture(row.pk, mode=PRIVATE, small=True)
    assert caught.tb.tb_next is not None  # this test's own frame holds the key: left out
    report = ExceptionReporter(None, caught.type, caught.value, caught.tb.tb_next)
    page = report.get_traceback_html()
    assert "open_sealed" in page
    assert identity not in page


def test_a_normal_view_reads_no_key_again(drive: Path, opened: list[bytes]) -> None:
    row = _add()
    _restart()
    opened.clear()
    for _ in range(3):
        assert _opens(row, color="red")
    assert len(opened) == 1


def test_a_picture_of_a_hidden_entry_stays_hidden_whatever_is_kept(drive: Path) -> None:
    [row] = services.add_media(
        make_fiction("Synthetic CANARY-PRIVATE entry", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        now=T0,
    )
    (drive / services.key_path(row.key)).unlink()
    _restart()
    with pytest.raises(errors.MediaNotFound):
        services.read_picture(row.pk, mode=PUBLIC, small=False)
