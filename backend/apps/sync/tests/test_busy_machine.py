"""A busy machine is not a damaged file (docs/modules/sync.md → Slice 2, "Use cases"): age refuses
a file that looks too slow to open here, which a busy moment is enough for. The cipher tries again;
whoever asked for the opening says "busy", never "damaged", "missing a key" or "lost"."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.db import connection
from pyrage import DecryptError, passphrase  # type: ignore[import-untyped]
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters as media_adapters
from apps.media import services as media
from apps.media.models import Media, MediaKey
from apps.media.services import keys as image_keys
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.sync import adapters, bundle, services
from apps.sync.models import GiveUp, Machine, OutgoingBundle, ReceivedBundle, SyncProblem
from apps.sync.tests.damage import save_test_db
from apps.sync.tests.fakes import FakeCipher, FakeKeys
from apps.sync.tests.laptop import LAPTOP_ID, NOW, SECRET, forget, item, record_now
from apps.vault.models import ENTRY_ENTITY, Entry
from shared.privacy import PrivacyMode
from shared.sync_folder import read_sync_folder
from tests.helpers import make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
OTHER_KEY = "pv1-20261201090500-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
TEXT = "Máy đang quá bận nên chưa mở được tệp đã khóa. Đợi một lát rồi thử lại."
PAGE = "/admin/sync/machine/"
LATER = NOW + timedelta(minutes=1)


# --- the cipher ----------------------------------------------------------------------------


def _sealed_with(factor: int) -> bytes:
    """A whole age file with this work factor, made by hand: no key opens it."""

    def text(size: int) -> bytes:
        return b64encode(bytes(size)).rstrip(b"=")

    header = b"age-encryption.org/v1\n-> scrypt %s %d\n%s\n--- %s\n"
    return header % (text(16), factor, text(32), text(32)) + bytes(32)


def _refusal(factor: int) -> DecryptError:
    """The real refusal of a file that would take too long here, whatever this machine does."""
    with pytest.raises(DecryptError) as refused:
        passphrase.decrypt(_sealed_with(factor), SECRET)
    return refused.value


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.waits: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(adapters, "time", fake)
    return fake


@pytest.fixture
def age_answers(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[bytes]]:
    """Make age give these answers, the last one for ever; returns what it was asked to open."""

    def answer(*answers: bytes | Exception) -> list[bytes]:
        left, asked = list(answers), []

        def decrypt(data: bytes, secret: str) -> bytes:
            asked.append(data)
            given = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(given, Exception):
                raise given
            return given

        monkeypatch.setattr(adapters, "passphrase", SimpleNamespace(decrypt=decrypt))
        return asked

    return answer


def test_a_busy_moment_is_waited_out(
    clock: FakeTime, age_answers: Callable[..., list[bytes]]
) -> None:
    data = _sealed_with(20)
    asked = age_answers(_refusal(35), _refusal(35), b"the data")
    assert adapters.AgeCipher().decrypt(data, SECRET) == b"the data"
    assert asked == [data] * 3
    assert clock.waits == [0.1, 0.1]


def test_a_machine_busy_for_a_minute_says_so_and_not_before(
    clock: FakeTime, age_answers: Callable[..., list[bytes]]
) -> None:
    age_answers(_refusal(35))
    started = clock.now
    with pytest.raises(services.MachineBusy) as busy:
        adapters.AgeCipher().decrypt(_sealed_with(20), SECRET)
    assert 60 <= clock.now - started < 60.2
    assert busy.value.public_message == TEXT


def _given_up(cipher: adapters.AgeCipher, clock: FakeTime) -> None:
    """This cipher just waited its minute for nothing; the waits noted start from here."""
    with pytest.raises(services.MachineBusy):
        cipher.decrypt(_sealed_with(20), SECRET)
    assert len(clock.waits) >= 599
    clock.waits.clear()


def test_after_a_minute_for_nothing_the_next_opening_tries_once(
    clock: FakeTime, age_answers: Callable[..., list[bytes]]
) -> None:
    asked = age_answers(_refusal(35))
    cipher = adapters.AgeCipher()
    _given_up(cipher, clock)
    asked.clear()
    with pytest.raises(services.MachineBusy):
        cipher.decrypt(_sealed_with(20), SECRET)
    assert len(asked) == 1
    assert clock.waits == []


@pytest.mark.parametrize("between", [0, 1])
def test_a_page_of_many_files_waits_one_minute_in_all(
    clock: FakeTime, age_answers: Callable[..., list[bytes]], between: int
) -> None:
    """Also when the 50 files together last longer than the pause: each refusal counts anew."""
    age_answers(_refusal(35))
    cipher = adapters.AgeCipher()
    for _ in range(50):
        with pytest.raises(services.MachineBusy):
            cipher.decrypt(_sealed_with(20), SECRET)
        clock.now += between
    assert 60 <= sum(clock.waits) + 0.01 < 60.2


def test_after_a_minute_for_nothing_a_file_that_opens_is_opened(
    clock: FakeTime, age_answers: Callable[..., list[bytes]]
) -> None:
    cipher = adapters.AgeCipher()
    age_answers(_refusal(35))
    _given_up(cipher, clock)
    age_answers(b"the data")
    assert cipher.decrypt(_sealed_with(20), SECRET) == b"the data"


@pytest.mark.parametrize("since", ["10 quiet seconds", "a file that opened"])
def test_a_refusal_is_waited_out_again_once_the_machine_may_be_calm(
    clock: FakeTime, age_answers: Callable[..., list[bytes]], since: str
) -> None:
    cipher = adapters.AgeCipher()
    age_answers(_refusal(35))
    _given_up(cipher, clock)
    if since == "10 quiet seconds":
        clock.now += 10
    else:
        age_answers(b"the data")
        cipher.decrypt(_sealed_with(20), SECRET)
    age_answers(_refusal(35), _refusal(35), b"the data")
    assert cipher.decrypt(_sealed_with(20), SECRET) == b"the data"
    assert clock.waits == [0.1, 0.1]


def test_a_wrong_key_found_after_a_busy_moment_is_told_at_once(
    clock: FakeTime, age_answers: Callable[..., list[bytes]]
) -> None:
    asked = age_answers(_refusal(35), DecryptError("Decryption failed"))
    with pytest.raises(adapters.CannotOpen):
        adapters.AgeCipher().decrypt(_sealed_with(20), SECRET)
    assert len(asked) == 2
    assert clock.waits == [0.1]


@pytest.mark.parametrize(
    ("data", "is_tried_again"),
    [
        (_sealed_with(22), True),
        (_sealed_with(23), False),
        (_sealed_with(20).replace(b"-> scrypt", b"-> X25519"), False),
        (b"no header at all", False),
    ],
    ids=["22", "23", "no scrypt", "no header"],
)
def test_only_a_factor_this_app_could_have_sealed_with_is_tried_again(
    clock: FakeTime, age_answers: Callable[..., list[bytes]], data: bytes, is_tried_again: bool
) -> None:
    asked = age_answers(_refusal(35), b"the data")
    if is_tried_again:
        assert adapters.AgeCipher().decrypt(data, SECRET) == b"the data"
    else:
        with pytest.raises(adapters.CannotOpen):
            adapters.AgeCipher().decrypt(data, SECRET)
    assert len(asked) == (2 if is_tried_again else 1)


def test_the_real_age_words_its_refusal_as_the_cipher_expects() -> None:
    assert str(_refusal(35)).startswith("Excessive work parameter for passphrase.")


@pytest.mark.parametrize(
    "data",
    [_sealed_with(35), _sealed_with(2), _sealed_with(2)[:60], b"junk", b""],
    ids=["damaged factor", "wrong key", "cut file", "junk", "empty"],
)
def test_the_real_age_tells_a_file_that_never_opens_without_a_wait(
    clock: FakeTime, data: bytes
) -> None:
    with pytest.raises(adapters.CannotOpen):
        adapters.AgeCipher().decrypt(data, SECRET)
    assert clock.waits == []


# --- a cipher that is busy only for the files a test names -----------------------------------


class BusyCipher(FakeCipher):
    """Busy for the sealed bytes `is_busy` names. It notes what it refused, so that a test knows it
    reached the opening it is about."""

    def __init__(self) -> None:
        self.is_busy: Callable[[bytes], bool] = lambda data: False
        self.refused: list[bytes] = []
        self.secrets: list[str] = []
        self.sealed: list[bytes] = []
        self.opened: list[tuple[bytes, bool]] = []  # with: inside a transaction?

    def encrypt(self, data: bytes, secret: str) -> bytes:
        self.sealed.append(super().encrypt(data, secret))
        return self.sealed[-1]

    def decrypt(self, data: bytes, secret: str) -> bytes:
        self.secrets.append(secret)
        if self.is_busy(data):
            self.refused.append(data)
            raise services.MachineBusy
        self.opened.append((data, connection.in_atomic_block))
        return super().decrypt(data, secret)

    def be_busy_for(self, data: bytes) -> None:
        self.is_busy = lambda asked: asked == data
        self.refused.clear()

    def calm_down(self) -> None:
        self.is_busy = lambda data: False


@pytest.fixture
def cipher(fast_cipher: None, monkeypatch: pytest.MonkeyPatch) -> BusyCipher:
    fake = BusyCipher()
    monkeypatch.setattr(adapters, "cipher", fake)
    return fake


@pytest.fixture
def desktop(
    cipher: BusyCipher,
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """This machine, whose identity file is in `PV-Sync`; returns that folder."""
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    (settings.DATA_DIR / "app.lock").touch()  # as wherever the app ran once
    monkeypatch.setattr(media_adapters, "free_bytes", lambda path: 100 * 1024**3)
    monkeypatch.setattr(image_keys, "_identities", {})
    monkeypatch.setattr(image_keys, "_retry_key_after", {})
    keys.set(SECRET)
    services.set_machine_name("desktop")
    services.sync_now(now=NOW)
    return drive


def _files(*folders: Path) -> dict[Path, bytes]:
    return {
        path: path.read_bytes()
        for folder in folders
        for path in folder.rglob("*")
        if path.is_file()
    }


@pytest.mark.django_db
def test_a_busy_first_key_never_gives_way_to_the_next_one(cipher: BusyCipher) -> None:
    data = adapters.seal(b"the data", OTHER_KEY)
    cipher.be_busy_for(data)
    with pytest.raises(services.MachineBusy):
        adapters.unseal(data, f"{SECRET}\n{OTHER_KEY}")
    assert cipher.secrets == [SECRET]


# --- a sync --------------------------------------------------------------------------------


def _laptop_sends(drive: Path) -> UUID:
    """The laptop's identity file and its bundle 1 with one story, as Drive brings them."""
    story = make_fiction("Truyện CANARY-PRIVATE")
    record = record_now(ENTRY_ENTITY, story.pk)
    forget(story.pk)
    (drive / "laptop.machine.age").write_bytes(
        bundle.make_machine_file(machine="laptop", machine_id=LAPTOP_ID, secret=SECRET)
    )
    change = item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=record)
    (drive / "laptop-000001.age").write_bytes(
        bundle.make_bundle([change], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    )
    return story.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("name", ["laptop-000001.age", "laptop.machine.age", "desktop.machine.age"])
def test_a_busy_sync_keeps_no_problem_and_the_next_one_receives_it_all(
    desktop: Path, cipher: BusyCipher, name: str
) -> None:
    story = _laptop_sends(desktop)
    data = (desktop / name).read_bytes()
    cipher.be_busy_for(data)

    with pytest.raises(services.MachineBusy):
        services.sync_now(now=NOW)

    assert cipher.refused == [data]
    assert not SyncProblem.objects.exists()
    assert not ReceivedBundle.objects.exists()
    cipher.calm_down()
    result = services.sync_now(now=NOW)
    assert (result.received, result.applied) == (1, 1)
    assert Entry.objects.filter(pk=story).exists()


@pytest.mark.django_db(transaction=True)
def test_a_bundle_received_but_not_opened_again_is_applied_by_the_next_sync(
    desktop: Path, cipher: BusyCipher
) -> None:
    story = _laptop_sends(desktop)
    assert services.pull(now=NOW) == 1
    data = (desktop / "laptop-000001.age").read_bytes()
    cipher.be_busy_for(data)

    with pytest.raises(services.MachineBusy):
        services.sync_now(now=NOW)

    assert cipher.refused == [data]
    assert not SyncProblem.objects.exists()
    assert ReceivedBundle.objects.get().applied_at is None
    cipher.calm_down()
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.filter(pk=story).exists()


@pytest.mark.django_db(transaction=True)
def test_the_sync_button_says_that_the_machine_is_busy(desktop: Path, cipher: BusyCipher) -> None:
    _laptop_sends(desktop)
    data = (desktop / "laptop-000001.age").read_bytes()
    cipher.be_busy_for(data)
    response = make_owner_client().post(f"{PAGE}sync-now/", follow=True)
    assert cipher.refused == [data]
    assert [said.message for said in response.context["messages"]] == [TEXT]
    assert TEXT in response.content.decode()


@pytest.mark.django_db(transaction=True)
def test_no_file_is_opened_inside_a_transaction_while_bundles_are_applied(
    desktop: Path, cipher: BusyCipher
) -> None:
    _laptop_sends(desktop)
    data = (desktop / "laptop-000001.age").read_bytes()
    cipher.opened.clear()
    assert services.sync_now(now=NOW).applied == 1
    # Received, then applied: each opens the file, and neither holds SQLite's write lock.
    assert [inside for asked, inside in cipher.opened if asked == data] == [False, False]


def _sync_without_delivering(monkeypatch: pytest.MonkeyPatch, bundle_name: str) -> None:
    """Drive refuses this one file, so its bundle keeps waiting in the database."""
    real = adapters.SyncFolder.write_new

    def refused(self: adapters.SyncFolder, name: str, data: bytes) -> None:
        if name == bundle_name:
            raise PermissionError("Drive refused this file")
        real(self, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters.SyncFolder, "write_new", refused)
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=LATER)


@pytest.mark.django_db(transaction=True)
def test_a_waiting_bundle_is_not_given_up_for_a_file_that_was_not_opened(
    desktop: Path, cipher: BusyCipher, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Truyện CANARY-PRIVATE")
    path = desktop / "desktop-000001.age"
    _sync_without_delivering(monkeypatch, path.name)
    waiting = bytes(OutgoingBundle.objects.get(sequence=1).data)
    # Good, of this machine, under this number, and not the same bytes: only then is it opened.
    there = bundle.make_bundle([], machine="desktop", sequence=1, now=NOW, secret=SECRET)
    assert there != waiting
    path.write_bytes(there)
    cipher.be_busy_for(there)

    with pytest.raises(services.MachineBusy):
        services.sync_now(now=NOW)

    assert cipher.refused == [there]
    assert bytes(OutgoingBundle.objects.get(sequence=1).data) == waiting
    assert path.read_bytes() == there
    assert not GiveUp.objects.exists()
    cipher.calm_down()
    with pytest.raises(services.SameMachineName):  # what that file really is
        services.sync_now(now=NOW)


# --- a backup ------------------------------------------------------------------------------


def _noting(call: str, seen: list[str]) -> Callable[..., None]:
    real = getattr(adapters.BackupFolder, call)

    def noted(self: adapters.BackupFolder, *args: object) -> None:
        seen.append(call)
        real(self, *args)

    return noted


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("busy_for", ["the new copy", "the identity file"])
def test_a_busy_backup_writes_no_file_and_the_older_ones_stay(
    desktop: Path, cipher: BusyCipher, monkeypatch: pytest.MonkeyPatch, busy_for: str
) -> None:
    name = services.backup_now(now=NOW)
    folder = desktop.parent / "PV-Backup"
    before = _files(folder)
    touched: list[str] = []  # a file written and then deleted again would leave no trace
    for call in ("write_new", "delete"):
        monkeypatch.setattr(adapters.BackupFolder, call, _noting(call, touched))
    identity = (desktop / "desktop.machine.age").read_bytes()
    already = len(cipher.sealed)
    cipher.is_busy = lambda data: (
        data in cipher.sealed[already:] if busy_for == "the new copy" else data == identity
    )

    page = make_owner_client().post(f"{PAGE}backup-now/").content.decode()

    # The page that says so asks for the identity file once more, to know whether to offer a rename.
    assert len(cipher.refused) == (1 if busy_for == "the new copy" else 2)
    assert (identity in cipher.refused) == (busy_for == "the identity file")
    assert TEXT in page
    assert touched == []
    assert _files(folder) == before
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.last_backup_name) == ("unexpected", name)
    cipher.calm_down()
    assert services.backup_now(now=LATER) != name
    assert touched == ["write_new"]
    assert Machine.objects.get().backup_problem == ""


@pytest.mark.django_db(transaction=True)
def test_a_key_file_not_opened_never_stops_a_backup_and_the_next_one_keeps_it(
    desktop: Path, cipher: BusyCipher
) -> None:
    key_id = UUID(int=7)
    Media.objects.filter(pk=_add_picture().pk).update(key=key_id)  # as one from the laptop
    sealed = adapters.seal(media_adapters.key_cipher.new_identity().encode("ascii"), SECRET)
    (desktop.parent / "PV-Media" / media.key_path(key_id)).write_bytes(sealed)
    note = (
        "Chưa sao lưu được chìa khóa của một số ảnh: Google Drive đang tải, máy đang bận hoặc "
        "thiếu chìa khóa đồng bộ. App tự thử lại ở lần sao lưu tới."
    )
    client = make_owner_client()
    cipher.be_busy_for(sealed)
    name = services.backup_now(now=NOW)
    assert (desktop.parent / "PV-Backup" / name).is_file()
    assert cipher.refused == [sealed]
    assert not MediaKey.objects.filter(pk=key_id).exists()
    assert note in client.get(PAGE).content.decode()
    cipher.calm_down()
    services.backup_now(now=LATER)
    assert bytes(MediaKey.objects.get(pk=key_id).sealed) == sealed
    assert note not in client.get(PAGE).content.decode()


# --- a restore -----------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("restore", [services.restore_backup, services.restore_backup_giving_up])
@pytest.mark.parametrize(
    "busy_for", ["backup", "identity", "own bundle", "waiting bundle", "old image key"]
)
def test_a_busy_restore_says_so_gives_nothing_up_and_changes_nothing(
    desktop: Path,
    cipher: BusyCipher,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    restore: Callable[..., bool],
    busy_for: str,
) -> None:
    name = services.backup_now(now=NOW)
    [picture] = media.add_media(
        make_fiction("Truyện CANARY-PRIVATE", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        now=NOW,
    )
    assert services.sync_now(now=LATER).sent == 1  # so the backup lacks this bundle and the key
    waiting = b""
    if busy_for == "waiting bundle":  # only there: a restore first delivers it, before it goes on
        make_fiction("Truyện chưa gửi được CANARY-PRIVATE")
        _sync_without_delivering(monkeypatch, "desktop-000002.age")
        waiting = bytes(OutgoingBundle.objects.get().data)
    data_dir = Path(settings.DATA_DIR)
    save_test_db(data_dir / "vault.sqlite3")
    data = {
        "backup": (desktop.parent / "PV-Backup" / name).read_bytes(),
        "identity": (desktop / "desktop.machine.age").read_bytes(),
        "own bundle": (desktop / "desktop-000001.age").read_bytes(),
        "waiting bundle": waiting,
        "old image key": bytes(MediaKey.objects.get(pk=picture.key).sealed),
    }[busy_for]
    before = _files(data_dir, desktop.parent)
    cipher.be_busy_for(data)

    with pytest.raises(services.BackupError) as refused:
        restore(name, now=LATER, confirm=lambda choice: True)

    assert cipher.refused == [data]
    assert str(refused.value) == TEXT
    assert not isinstance(refused.value, services.MissingOwnBundles)  # what offers to give up
    assert _files(data_dir, desktop.parent) == before
    cipher.calm_down()
    assert restore(name, now=LATER, confirm=lambda choice: not choice.given_up)
    assert _files(data_dir, desktop.parent) != before
    if waiting:
        assert (desktop / "desktop-000002.age").read_bytes() == waiting


# --- the pages -----------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_another_folder_is_refused_on_a_page_that_opens(
    cipher: BusyCipher, keys: FakeKeys, google: Path, settings: Settings
) -> None:
    """The machine has sent nothing, so only its identity file tells that the folder is its own."""
    services.turn_on(name="desktop", now=NOW)
    services.backup_now(now=NOW)
    identity = (google / "PV-Sync" / "desktop.machine.age").read_bytes()
    other = google.with_name("Other")
    cipher.be_busy_for(identity)

    response = make_owner_client().post(f"{PAGE}folder/", {"folder": str(other)})

    assert set(cipher.refused) == {identity}
    assert response.status_code == 200
    page = response.content.decode()
    assert TEXT in page
    assert "Không có dữ liệu đồng bộ của máy này." in page  # the careful text for the other one
    assert read_sync_folder(Path(settings.DATA_DIR)) == google
    assert not other.exists()


@pytest.mark.django_db(transaction=True)
def test_an_old_version_page_says_that_the_machine_is_busy(
    desktop: Path, cipher: BusyCipher
) -> None:
    name = services.backup_now(now=NOW)
    data = (desktop.parent / "PV-Backup" / name).read_bytes()
    client = make_owner_client()
    unlock(client)
    cipher.be_busy_for(data)
    stamp = name.removeprefix("desktop-").removesuffix(".bak.age")
    page = client.get(f"{PAGE}old/{stamp}/", follow=True).content.decode()
    assert cipher.refused == [data]
    assert TEXT in page


def _add_picture() -> Media:
    [row] = media.add_media(
        make_fiction("Synthetic story").pk, mode=PRIVATE, files=[upload()], now=NOW
    )
    return row


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("address", ["/admin/media/media/", "/admin/media/media/{}/change/"])
def test_a_picture_page_says_so_and_the_next_view_shows_the_picture(
    desktop: Path, cipher: BusyCipher, address: str
) -> None:
    row = _add_picture()
    sealed = bytes(MediaKey.objects.get(pk=row.key).sealed)
    image_keys._identities.clear()  # the app started again
    client = make_owner_client()
    cipher.be_busy_for(sealed)

    response = client.get(address.format(row.pk))

    assert set(cipher.refused) == {sealed}
    assert response.status_code == 200
    assert TEXT in response.content.decode()
    cipher.calm_down()
    assert TEXT not in client.get(address.format(row.pk)).content.decode()
    assert client.get(f"/api/media/{row.pk}/small").status_code == 200


@pytest.mark.django_db(transaction=True)
def test_a_picture_answers_that_the_machine_is_busy_and_opens_at_the_next_view(
    desktop: Path, cipher: BusyCipher
) -> None:
    row = _add_picture()
    sealed = bytes(MediaKey.objects.get(pk=row.key).sealed)
    image_keys._identities.clear()
    (desktop.parent / "PV-Media" / media.original_path(row)).unlink()  # only the copy here is left
    client = make_owner_client()
    cipher.be_busy_for(sealed)

    response = client.get(f"/api/media/{row.pk}/file")

    assert cipher.refused == [sealed]  # once: the folder is not tried for the same key again
    assert (response.status_code, response.json()) == (400, {"detail": TEXT})
    cipher.calm_down()
    assert client.get(f"/api/media/{row.pk}/file").content == picture_bytes()
