"""Which folder is accepted, what the page says about it, turning on and changing it
(docs/modules/sync.md → Turning on from the page (S5b)), at the service level."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import copytree, rmtree
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.core.management import CommandError, call_command
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import services as media
from apps.media.tests.factories import upload
from apps.sync import adapters, bundle, services
from apps.sync import keys as sync_keys
from apps.sync.models import Machine
from apps.sync.tests.fakes import FakeDriveFinder, FakeKeys, files_under, make_unreadable
from shared.privacy import PrivacyMode
from shared.sync_folder import SYNC_FOLDER_FILENAME, read_sync_folder, write_sync_folder

NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
KEY = "pv1-20261222083000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
OTHER_KEY = "pv1-20261222083500-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
FIRST_TEXT = "Đây là máy đầu tiên: app sẽ tạo thư mục và chìa khóa."


def _write_key(base: Path, key: str = KEY) -> None:
    base.mkdir(parents=True, exist_ok=True)
    adapters.write_key_file(base, sync_keys.key_file_name(key), sync_keys.key_file_text(key))


def _write_identity(
    base: Path, name: str, *, machine_id: UUID | None = None, secret: str = KEY
) -> Path:
    path = base / adapters.FOLDER_NAME / bundle.machine_file_name(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        bundle.make_machine_file(machine=name, machine_id=machine_id or uuid4(), secret=secret)
    )
    return path


def _world(keys: FakeKeys, root: Path) -> tuple[Any, ...]:
    """Everything a refusal must leave as it was: files (the kept folder's too), ring, database."""
    machines = list(Machine.objects.values_list("pk", "name", "machine_id", "sequence"))
    contents = [(name, (root / name).read_bytes()) for name in files_under(root)]
    return contents, sorted(p for p in root.rglob("*") if p.is_dir()), keys.get(), machines


# --- which path is accepted ----------------------------------------------------------------


@pytest.mark.parametrize("wrap", ["{}", "  {}  ", '"{}"', ' "{}" ', "'{}'", '" {} "'])
def test_a_pasted_path_loses_its_spaces_and_quotes(google: Path, wrap: str) -> None:
    assert services.accepted_folder(wrap.format(google)) == google


def test_a_folder_that_exists_and_one_whose_parent_exists_are_accepted(google: Path) -> None:
    assert services.accepted_folder(str(google)) == google
    google.mkdir()
    assert services.accepted_folder(str(google)) == google


@pytest.mark.parametrize(
    ("make", "error", "message"),
    [
        (lambda root: "  ", "EmptyFolderPath", "Dán đường dẫn thư mục vào ô."),
        (lambda root: '""', "EmptyFolderPath", "Dán đường dẫn thư mục vào ô."),
        (
            lambda root: "My Drive\\PersonalVault",
            "NotFullPath",
            "Đường dẫn phải đầy đủ, bắt đầu bằng ổ đĩa. Ví dụ: G:\\My Drive\\PersonalVault.",
        ),
        (
            lambda root: f"{root}\\a\tb",
            "NotFullPath",
            "Đường dẫn phải đầy đủ, bắt đầu bằng ổ đĩa. Ví dụ: G:\\My Drive\\PersonalVault.",
        ),
        (
            lambda root: f"\\\\?\\{root}\\Ideaverse",
            "NotFullPath",
            "Đường dẫn phải đầy đủ, bắt đầu bằng ổ đĩa. Ví dụ: G:\\My Drive\\PersonalVault.",
        ),
        (
            lambda root: str(root / "no" / "PersonalVault"),
            "FolderNotFound",
            "Không thấy thư mục này, cả thư mục chứa nó cũng không có. Kiểm tra lại đường dẫn.",
        ),
        (
            lambda root: str(root / "file.txt"),
            "FolderIsFile",
            "Đường dẫn này là một file, không phải thư mục.",
        ),
        *(
            (
                make,
                "FolderHoldsData",
                "Thư mục đồng bộ và thư mục dữ liệu của app không được trùng hay nằm trong nhau, "
                "vì dữ liệu chưa khóa sẽ lên Google Drive. Chọn thư mục khác.",
            )
            for make in (
                lambda root: str(root / "data"),
                lambda root: str(root / "DATA" / "inside"),
                lambda root: str(root),
            )
        ),
        *(
            (
                make,
                "FolderInVault",
                "Không dùng thư mục trong vault Obsidian: app chỉ đọc vault, không ghi vào đó. "
                "Chọn thư mục khác.",
            )
            for make in (
                lambda root: str(root / "Ideaverse"),
                lambda root: str(root / "Ideaverse" / "Sync"),
            )
        ),
    ],
)
@pytest.mark.django_db
def test_every_other_path_is_refused_with_its_message_and_nothing_written(
    keys: FakeKeys,
    google: Path,
    tmp_path: Path,
    settings: Settings,
    make: Callable[[Path], str],
    error: str,
    message: str,
) -> None:
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    (tmp_path / "Ideaverse").mkdir()
    settings.IDEAVERSE_DIR = tmp_path / "Ideaverse"
    before = _world(keys, tmp_path)
    with pytest.raises(services.SetupError) as refused:
        services.accepted_folder(make(tmp_path))
    assert type(refused.value).__name__ == error
    assert refused.value.public_message == message
    if error != "EmptyFolderPath":
        with pytest.raises(type(refused.value)):  # the button checks everything again
            services.turn_on(folder=Path(make(tmp_path)), now=NOW)
    assert _world(keys, tmp_path) == before


@pytest.mark.parametrize("name", ["a|b", "a?", 'a"b', "a<b>"])
def test_a_name_windows_forbids_is_not_a_folder_to_wait_for(google: Path, name: str) -> None:
    with pytest.raises(services.FolderNotFound):
        services.accepted_folder(str(google.with_name(name)))


@pytest.mark.django_db
def test_a_failing_disk_gives_a_fixed_error_never_a_crash(
    keys: FakeKeys, google: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.turn_on(name="desktop", now=NOW)
    before = _world(keys, tmp_path)
    failing = google.with_name("Failing")

    def broken(name: str) -> None:
        real = getattr(Path, name)

        def call(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self == failing or failing in self.parents:
                raise OSError(1117, "I/O device error", str(self))
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, call)

    for name in ("resolve", "stat", "iterdir", "mkdir"):
        broken(name)
    assert services.folder_choices(extra=failing).folders[0].text == (
        "Chưa đọc được thư mục này. Đợi Google Drive tải xong rồi bấm “Tìm lại”."
    )
    with pytest.raises(services.FolderUnreadable):
        services.change_folder(folder=failing, now=NOW)
    monkeypatch.undo()
    assert Machine.objects.get().name == "desktop"
    assert files_under(tmp_path) == [name for name, _ in before[0]]


@pytest.mark.django_db
def test_a_try_run_takes_no_folder_outside_its_stand_in_drive(
    keys: FakeKeys, google: Path, tmp_path: Path, settings: Settings
) -> None:
    stand_in = google.parents[1]
    settings.STAND_IN_DRIVE = stand_in
    real = tmp_path / "real" / "My Drive"
    real.mkdir(parents=True)
    before = _world(keys, tmp_path)
    for outside in (real / "PersonalVault", stand_in / ".." / "real" / "My Drive"):
        with pytest.raises(services.SetupError) as refused:
            services.accepted_folder(str(outside))
        assert refused.value.public_message == (
            "Bản chạy thử chỉ dùng được thư mục Google Drive giả của nó."
        )
        with pytest.raises(type(refused.value)):  # the button checks everything again
            services.turn_on(folder=outside, name="desktop", now=NOW)
    assert _world(keys, tmp_path) == before

    with pytest.raises(services.FolderHoldsData):  # the data dir is still told apart
        services.accepted_folder(str(settings.DATA_DIR))
    assert services.accepted_folder(str(google)) == google


@pytest.mark.django_db
def test_a_fixed_folder_is_the_only_one_accepted(
    keys: FakeKeys, drive: Path, tmp_path: Path
) -> None:
    assert services.accepted_folder(str(drive.parent)) == drive.parent
    before = _world(keys, tmp_path)
    with pytest.raises(services.FixedFolder) as refused:
        services.accepted_folder(str(tmp_path / "other"))
    assert refused.value.public_message == ("Bản chạy thử dùng thư mục cố định, không đổi được.")
    with pytest.raises(services.FixedFolder):
        services.turn_on(folder=tmp_path / "other", now=NOW)
    assert _world(keys, tmp_path) == before


# --- what the page says --------------------------------------------------------------------


@pytest.mark.django_db
def test_an_empty_or_missing_folder_means_the_first_machine(google: Path) -> None:
    [choice] = services.folder_choices().folders
    assert (choice.path, choice.text) == (google, FIRST_TEXT)
    assert not google.exists()  # looking makes nothing
    (google / "PV-Sync").mkdir(parents=True)
    assert services.folder_choices().folders[0].text == FIRST_TEXT


@pytest.mark.django_db
def test_other_machines_are_named_in_order(google: Path) -> None:
    _write_identity(google, "desktop-7f3a9c")
    assert services.folder_choices().folders[0].text == (
        "Máy này sẽ nối với máy “desktop-7f3a9c” đã có trong thư mục."
    )
    _write_identity(google, "an-may")
    assert services.folder_choices().folders[0].text == (
        "Máy này sẽ nối với các máy “an-may”, “desktop-7f3a9c” đã có trong thư mục."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("what", ["key", "backup"])
def test_data_without_an_identity_file_will_be_shared(google: Path, what: str) -> None:
    if what == "key":
        _write_key(google)
    else:
        (google / "PV-Backup").mkdir(parents=True)
        (google / "PV-Backup" / "x.bak.age").write_bytes(b"x")
    assert services.folder_choices().folders[0].text == (
        "Thư mục đã có dữ liệu đồng bộ: máy này sẽ dùng chung."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("part", ["", "PV-Sync"])
def test_a_folder_that_cannot_be_read_says_so(
    google: Path, monkeypatch: pytest.MonkeyPatch, part: str
) -> None:
    (google / "PV-Sync").mkdir(parents=True)
    make_unreadable(monkeypatch, google / part)
    assert services.folder_choices().folders[0].text == (
        "Chưa đọc được thư mục này. Đợi Google Drive tải xong rồi bấm “Tìm lại”."
    )


@pytest.mark.django_db
def test_changing_says_whether_this_machine_is_in_the_folder(keys: FakeKeys, google: Path) -> None:
    services.turn_on(name="desktop", now=NOW)
    empty = google.with_name("Empty")
    assert services.folder_choices(extra=empty).folders[0].text == FIRST_TEXT
    services.sync_now(now=NOW)
    other = google.with_name("Other")
    copytree(google, other)
    texts = {c.path: c.text for c in services.folder_choices(extra=other).folders}
    assert texts[other] == "Có dữ liệu đồng bộ của máy này."
    assert services.folder_choices(extra=empty).folders[0].text == (
        "Không có dữ liệu đồng bộ của máy này."
    )


@pytest.mark.django_db
def test_the_folder_looked_at_comes_first_then_the_kept_one_then_the_found_ones(
    google: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, looked, second = (google.with_name(name) for name in ("Kept", "Looked", "Second"))
    kept.mkdir()
    write_sync_folder(Path(settings.DATA_DIR), kept)
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder(google, second, kept, looked))
    assert [c.path for c in services.folder_choices(extra=looked).folders] == [
        looked,
        kept,
        google,
        second,
    ]


@pytest.mark.django_db
def test_a_kept_folder_that_is_gone_is_not_offered_again(google: Path, settings: Settings) -> None:
    write_sync_folder(Path(settings.DATA_DIR), google.parents[2] / "gone" / "PersonalVault")
    assert [c.path for c in services.folder_choices().folders] == [google]


@pytest.mark.django_db
def test_a_fixed_folder_is_offered_alone(
    drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder(tmp_path / "found"))
    choices = services.folder_choices(extra=tmp_path / "extra")
    assert [c.path for c in choices.folders] == [drive.parent]


@pytest.mark.django_db
def test_the_proposed_name_avoids_the_names_in_every_folder_listed(
    google: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = UUID("7f3a9c12-3456-4789-abcd-ef0123456789")
    monkeypatch.setattr("apps.sync.services.folder.uuid.uuid4", lambda: fixed)
    assert services.folder_choices().proposed_name == "desktop-7f3a9c"
    other = google.with_name("Other")
    _write_identity(other, "desktop-7f3a9c")
    assert services.folder_choices(extra=other).proposed_name == "desktop-7f3a9c12"


# --- turning on ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_turning_on_without_a_folder_takes_the_first_found_and_keeps_it(
    keys: FakeKeys, google: Path, settings: Settings
) -> None:
    services.turn_on(name="desktop", now=NOW)
    [key_file] = google.glob("PV-Chia-khoa*.txt")
    assert sync_keys.keys_in_file(key_file.read_text(encoding="utf-8")) == [keys.get()]
    assert read_sync_folder(Path(settings.DATA_DIR)) == google


@pytest.mark.django_db
def test_no_folder_anywhere_is_refused(
    keys: FakeKeys, google: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
    before = _world(keys, tmp_path)
    with pytest.raises(services.NoSyncFolder):
        services.turn_on(name="desktop", now=NOW)
    assert _world(keys, tmp_path) == before


@pytest.mark.django_db
def test_turning_on_without_a_folder_never_remakes_a_gone_one(keys: FakeKeys, google: Path) -> None:
    services.turn_on(name="desktop", now=NOW)
    rmtree(google)
    with pytest.raises(services.SyncFolderFailed):
        services.turn_on(now=NOW)
    assert not google.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("stop_at", ["kept file", "database"])
def test_pressing_again_finishes_a_stop_half_way_with_the_same_key(
    keys: FakeKeys, google: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch, stop_at: str
) -> None:
    def stop(*args: Any, **kwargs: Any) -> None:
        raise PermissionError("no space")

    with monkeypatch.context() as patch:
        if stop_at == "kept file":
            patch.setattr(adapters, "write_sync_folder", stop)
            expected: type[Exception] = services.FolderNotSaved
        else:
            patch.setattr(Machine.objects, "create", stop)
            expected = PermissionError
        with pytest.raises(expected):
            services.turn_on(folder=google, name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() is None
    [key_file] = google.glob("PV-Chia-khoa*.txt")

    machine = services.turn_on(folder=google, name="desktop", now=NOW + timedelta(minutes=5))
    assert machine.name == "desktop"
    assert list(google.glob("PV-Chia-khoa*.txt")) == [key_file]
    assert sync_keys.keys_in_file(key_file.read_text(encoding="utf-8")) == [keys.get()]
    assert read_sync_folder(Path(settings.DATA_DIR)) == google


def test_a_kept_file_that_cannot_be_written_has_its_message() -> None:
    assert services.FolderNotSaved.public_message == (
        "Không lưu được thư mục đã chọn trên máy này. Kiểm tra ổ đĩa còn chỗ trống rồi bấm lại."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["no key", "wrong key", "unreadable", "name", "taken"])
def test_each_refusal_leaves_everything_as_it_was(
    keys: FakeKeys, google: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    identity = _write_identity(google, "laptop")
    if case != "no key":
        _write_key(google, OTHER_KEY if case == "wrong key" else KEY)
    before = _world(keys, tmp_path)
    expected: dict[str, type[Exception]] = {
        "no key": services.KeyNotFoundYet,
        "wrong key": services.OtherMachinePassphrase,
        "unreadable": services.FolderUnreadable,
        "name": services.InvalidMachineName,
        "taken": services.NameTaken,
    }
    name = {"name": "máy bàn", "taken": " Laptop "}.get(case, "desktop")
    with monkeypatch.context() as patch:
        if case == "unreadable":
            make_unreadable(patch, identity)
        with pytest.raises(expected[case]):
            services.turn_on(folder=google, name=name, now=NOW)
    assert _world(keys, tmp_path) == before


# --- the name ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_typed_name_is_trimmed_and_lower_cased_and_an_empty_one_is_proposed(
    keys: FakeKeys, google: Path
) -> None:
    assert services.turn_on(name="  May-Ban ", now=NOW).name == "may-ban"
    assert services.rename_machine(" DESKTOP ").name == "desktop"
    renamed = services.rename_machine("  ")
    assert renamed.name == f"desktop-{renamed.machine_id.hex[:6]}"
    Machine.objects.all().delete()
    machine = services.turn_on(name=" ", now=NOW)
    assert machine.name == f"desktop-{machine.machine_id.hex[:6]}"


@pytest.mark.django_db
def test_a_taken_name_is_refused_but_the_machines_own_is_fine(keys: FakeKeys, google: Path) -> None:
    services.turn_on(name="desktop", now=NOW)
    _write_identity(google, "laptop", secret=keys.get() or "")
    assert services.rename_machine("desktop").name == "desktop"
    with pytest.raises(services.NameTaken) as refused:
        services.rename_machine("laptop")
    assert refused.value.public_message == (
        "Tên “laptop” đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ laptop-7f3a9c."
    )
    assert services.rename_machine("may-hai").name == "may-hai"


@pytest.mark.django_db
def test_renaming_needs_a_readable_folder_and_no_sent_bundle(
    keys: FakeKeys, google: Path, settings: Settings
) -> None:
    services.turn_on(name="desktop", now=NOW)
    away = google.with_name("Away")
    google.rename(away)
    with pytest.raises(services.SyncFolderFailed):
        services.rename_machine("laptop")
    (Path(settings.DATA_DIR) / SYNC_FOLDER_FILENAME).unlink()
    assert services.rename_machine("laptop").name == "laptop"  # no folder: nothing to check
    Machine.objects.update(sequence=1)
    with pytest.raises(services.MachineNameLocked):
        services.rename_machine("desktop")


@pytest.mark.django_db
def test_two_machines_with_one_name_get_out_by_renaming(keys: FakeKeys, google: Path) -> None:
    services.turn_on(name="desktop", now=NOW)
    _write_identity(google, "desktop", secret=keys.get() or "")
    make_fiction()
    with pytest.raises(services.SameMachineName):
        services.sync_now(now=NOW)
    services.rename_machine("laptop")
    assert services.sync_now(now=NOW).sent == 1
    assert (google / "PV-Sync" / "laptop-000001.age").exists()


# --- changing the folder -------------------------------------------------------------------


@pytest.mark.django_db
def test_before_the_first_bundle_any_folder_and_nothing_copied_or_removed(
    keys: FakeKeys, google: Path, settings: Settings
) -> None:
    machine = services.turn_on(name="desktop", now=NOW)
    old_files = files_under(google)
    other = google.with_name("Other")
    changed = services.change_folder(folder=other, now=NOW)
    assert (changed.pk, changed.name) == (machine.pk, "desktop")
    assert read_sync_folder(Path(settings.DATA_DIR)) == other
    assert files_under(google) == old_files
    assert files_under(other) == []
    services.sync_now(now=NOW)  # the app copies its key itself
    assert [p.name for p in other.glob("PV-Chia-khoa*.txt")] == [
        p.name for p in google.glob("PV-Chia-khoa*.txt")
    ]


@pytest.mark.django_db
def test_a_picture_keeps_the_folder_until_the_folder_is_gone(
    keys: FakeKeys, google: Path, tmp_path: Path, settings: Settings
) -> None:
    services.turn_on(name="desktop", now=NOW)
    media.add_media(make_fiction().pk, mode=PRIVATE, files=[upload()])
    other = google.with_name("Other")
    before = _world(keys, tmp_path)
    with pytest.raises(services.PicturesInOldFolder) as refused:
        services.change_folder(folder=other, now=NOW)
    assert refused.value.public_message == (
        "Ảnh của máy này đang nằm trong thư mục hiện tại. Bấm “Đồng bộ ngay” trước, rồi chép "
        "cả thư mục sang chỗ mới và chọn lại."
    )
    assert _world(keys, tmp_path) == before
    rmtree(google)
    services.change_folder(folder=other, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == other


@pytest.fixture
def sent(keys: FakeKeys, google: Path) -> Path:
    """A machine that already sent bundle 1."""
    services.turn_on(name="desktop", now=NOW)
    make_fiction("Truyện một")
    assert services.sync_now(now=NOW).sent == 1
    return google


@pytest.mark.django_db
def test_a_moved_folder_goes_on_with_the_next_number(sent: Path, settings: Settings) -> None:
    moved = sent.parent.with_name("h") / "PersonalVault"
    moved.parent.mkdir()
    sent.rename(moved)
    services.change_folder(folder=moved, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == moved
    make_fiction("Truyện hai")
    assert services.sync_now(now=NOW).sent == 2
    assert (moved / "PV-Sync" / "desktop-000002.age").exists()
    assert not sent.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["missing", "other id", "no key", "unreadable"])
def test_after_the_first_bundle_only_this_machines_folder(
    keys: FakeKeys, sent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    other = sent.with_name("Other")
    ring = keys.get() or ""
    if case == "missing":
        _write_identity(other, "laptop", secret=ring)
    else:
        secret = KEY if case == "no key" else ring
        machine_id = None if case == "other id" else Machine.objects.get().machine_id
        identity = _write_identity(other, "desktop", machine_id=machine_id, secret=secret)
    expected: dict[str, type[Exception]] = {
        "missing": services.NotThisMachineFolder,
        "other id": services.NotThisMachineFolder,
        "no key": services.PassphraseChanged,
        "unreadable": services.FolderUnreadable,
    }
    changes: tuple[Callable[[], object], ...] = (
        lambda: services.change_folder(folder=other, now=NOW),
        # A database brought to a new computer, which keeps no folder yet: the same rules.
        lambda: services.turn_on(folder=other, now=NOW),
    )
    for change in changes:
        before = _world(keys, tmp_path)
        with monkeypatch.context() as patch:
            if case == "unreadable":
                make_unreadable(patch, identity)
            with pytest.raises(expected[case]):
                change()
        assert _world(keys, tmp_path) == before
        (tmp_path / "data" / SYNC_FOLDER_FILENAME).unlink(missing_ok=True)


@pytest.mark.django_db
@pytest.mark.parametrize("is_there", [True, False])
def test_turning_on_again_never_changes_the_folder(
    keys: FakeKeys, google: Path, tmp_path: Path, is_there: bool
) -> None:
    """A second tab still shows "Bật đồng bộ" with another folder."""
    services.turn_on(folder=google, name="desktop", now=NOW)
    if not is_there:
        rmtree(google)
    before = _world(keys, tmp_path)
    with pytest.raises(services.AlreadyTurnedOn) as refused:
        services.turn_on(folder=google.with_name("Other"), now=NOW)
    assert refused.value.public_message == (
        "Máy này đã bật đồng bộ rồi. Muốn dùng thư mục khác thì bấm “Đổi thư mục”."
    )
    assert _world(keys, tmp_path) == before


@pytest.mark.django_db
def test_turning_on_again_with_the_same_folder_finishes_a_stop_before_the_ring(
    keys: FakeKeys, google: Path
) -> None:
    machine = services.turn_on(folder=google, name="desktop", now=NOW)
    ring = keys.get()
    keys.stored = None
    assert services.turn_on(folder=google, name="other", now=NOW).name == machine.name
    assert keys.get() == ring


@pytest.mark.django_db
def test_a_restored_database_without_a_kept_folder_may_turn_on_with_one(
    keys: FakeKeys, sent: Path, settings: Settings
) -> None:
    (Path(settings.DATA_DIR) / SYNC_FOLDER_FILENAME).unlink()
    call_command("sync_setup", "--folder", str(sent))
    assert read_sync_folder(Path(settings.DATA_DIR)) == sent


def test_the_wrong_folder_message_says_how_to_move() -> None:
    assert services.NotThisMachineFolder.public_message == (
        "Thư mục này không có dữ liệu đồng bộ của máy này. Chọn đúng thư mục Google Drive đang "
        "dùng; muốn chuyển chỗ thì chép cả thư mục đang dùng sang đó rồi chọn lại."
    )


@pytest.mark.django_db
def test_a_copied_folder_opens_with_the_key_files_it_brings(
    keys: FakeKeys, sent: Path, settings: Settings
) -> None:
    other = sent.with_name("Other")
    copytree(sent, other)
    keys.stored = None  # Credential Manager lost it; the folder still holds the key
    services.change_folder(folder=other, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == other
    assert keys.get() is not None


@pytest.mark.django_db
def test_the_same_folder_changes_nothing(keys: FakeKeys, sent: Path, tmp_path: Path) -> None:
    before = _world(keys, tmp_path)
    services.change_folder(folder=sent, now=NOW)
    assert _world(keys, tmp_path) == before


@pytest.mark.django_db
def test_a_gone_folder_is_not_made_again_by_choosing_it_after_a_bundle(sent: Path) -> None:
    rmtree(sent)
    with pytest.raises(services.NotThisMachineFolder):
        services.change_folder(folder=sent, now=NOW)
    assert not sent.exists()


@pytest.mark.django_db
def test_changing_needs_a_machine_and_a_fixed_folder_stays(
    keys: FakeKeys, drive: Path, tmp_path: Path
) -> None:
    with pytest.raises(services.NotSetUp):
        services.change_folder(folder=drive.parent, now=NOW)
    services.turn_on(name="desktop", now=NOW)
    with pytest.raises(services.FixedFolder):
        services.change_folder(folder=tmp_path / "other", now=NOW)


@pytest.mark.django_db
def test_never_beside_a_running_sync(keys: FakeKeys, google: Path, tmp_path: Path) -> None:
    services.turn_on(name="desktop", now=NOW)
    before = _world(keys, tmp_path)
    tried: list[bool] = []
    real_get = keys.get
    changes: tuple[Callable[[], object], ...] = (
        lambda: services.turn_on(folder=google.with_name("Other"), now=NOW),
        lambda: services.change_folder(folder=google.with_name("Other"), now=NOW),
        lambda: services.rename_machine("laptop"),
    )

    def get_while_syncing() -> str | None:
        if not tried:
            tried.append(True)
            for change in changes:
                with pytest.raises(services.SyncBusy):
                    change()
        return real_get()

    keys.get = get_while_syncing  # type: ignore[method-assign]
    services.sync_now(now=NOW)
    assert tried
    keys.get = real_get  # type: ignore[method-assign]
    assert _world(keys, tmp_path)[3] == before[3]
    assert not google.with_name("Other").exists()


# --- the command ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_sync_setup_uses_the_folder_given_then_the_one_in_use(
    keys: FakeKeys, google: Path, settings: Settings
) -> None:
    chosen = google.with_name("Chosen")
    call_command("sync_setup", "--name", "desktop", "--folder", f'"{chosen}"')
    assert read_sync_folder(Path(settings.DATA_DIR)) == chosen
    call_command("sync_setup")
    assert read_sync_folder(Path(settings.DATA_DIR)) == chosen


@pytest.mark.django_db
def test_sync_setup_finds_a_folder_itself_and_reports_a_refused_path(
    keys: FakeKeys, google: Path, settings: Settings
) -> None:
    with pytest.raises(CommandError, match="Đường dẫn phải đầy đủ"):
        call_command("sync_setup", "--folder", "PersonalVault")
    assert not Machine.objects.exists()
    call_command("sync_setup")
    assert read_sync_folder(Path(settings.DATA_DIR)) == google
