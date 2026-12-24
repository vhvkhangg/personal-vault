"""The "Đồng bộ ngay" button, `manage.py sync_now` and the status they show
(docs/modules/sync.md → Slice 3)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from django.contrib import messages
from django.core.management import CommandError, call_command
from django.db import DatabaseError
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, selectors, services
from apps.sync import keys as sync_keys
from apps.sync.models import (
    BackupProblem,
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
from apps.sync.services.lock import sync_lock
from apps.sync.tests.fakes import FakeKeys, files_under, make_unreadable
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

SECRET = "pv1-20261201090000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
BUTTON = "/admin/sync/machine/sync-now/"
SHUT_DOWN_LATER = "Đợi Google Drive tải lên xong rồi hãy tắt máy."
MORE_TO_SEE = "Còn việc cần xem, ghi ở bên dưới."
KEYS_NOT_FOUND = (
    "Chưa thấy chìa khóa đồng bộ của máy này. Mở Google Drive, đợi nó tải xong rồi thử lại; nếu "
    "vẫn thiếu, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
)


def _set_up(keys: FakeKeys) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")


@pytest.mark.django_db
@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_the_button_syncs_in_both_modes(keys: FakeKeys, drive: Path, mode: PrivacyMode) -> None:
    _set_up(keys)
    make_fiction("Truyện CANARY-PRIVATE")
    client = make_owner_client()
    assert Client().post(BUTTON)["Location"].startswith("/admin/login/")
    assert not drive.exists()  # nothing ran without the login
    if mode is PrivacyMode.PRIVATE:
        unlock(client)
    assert client.get(BUTTON).status_code == 405  # a write: POST only
    response = client.post(BUTTON)
    assert response["Location"] == "/admin/sync/machine/"
    assert (drive / "desktop-000001.age").exists()
    page = client.get("/admin/sync/machine/").content.decode()
    assert "Đồng bộ ngay" in page
    assert "số 1" in page
    assert "CANARY-PRIVATE" not in page
    assert SECRET not in page


@pytest.mark.django_db
def test_the_button_before_set_up_changes_nothing(keys: FakeKeys, drive: Path) -> None:
    client = make_owner_client()
    unlock(client)
    assert _press(client) == []  # the page itself offers to turn sync on
    assert not drive.exists()
    assert 'value="Bật đồng bộ"' in client.get("/admin/sync/machine/").content.decode()


# --- what the button answers (S8c) ------------------------------------------------------------


def _press(client: Client) -> list[tuple[int, str]]:
    """The level and text of each message at the top of the page that follows."""
    response = client.post(BUTTON, follow=True)
    assert response.status_code == 200
    return [(said.level, str(said.message)) for said in response.context["messages"]]


def _bundle_of_the_laptop(drive: Path) -> None:
    drive.mkdir(exist_ok=True)
    data = bundle.make_bundle([], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (drive / "laptop-000001.age").write_bytes(data)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("has_change", "has_bundle", "text"),
    [
        (True, True, f"Đồng bộ xong: đã gửi và nhận phần mới. {SHUT_DOWN_LATER}"),
        (True, False, f"Đồng bộ xong: đã gửi phần mới. {SHUT_DOWN_LATER}"),
        (False, True, "Đồng bộ xong: đã nhận phần mới."),
        (False, False, "Đồng bộ xong: không có gì mới."),
    ],
)
def test_the_button_says_what_was_sent_and_received(
    keys: FakeKeys, drive: Path, has_change: bool, has_bundle: bool, text: str
) -> None:
    _set_up(keys)
    services.sync_now(now=NOW)  # what a new database holds goes first
    if has_change:
        make_fiction("Truyện CANARY-PRIVATE")
    if has_bundle:
        _bundle_of_the_laptop(drive)
    assert _press(make_owner_client()) == [(messages.SUCCESS, text)]


@pytest.mark.django_db
@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_changes_that_still_wait_make_it_a_warning_in_both_modes(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch, mode: PrivacyMode
) -> None:
    class WrittenMeanwhile(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            super().write_new(name, data)
            if name.startswith("desktop-"):
                make_fiction("Truyện nữa CANARY-PRIVATE", nsfw=True)

    _set_up(keys)
    make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    monkeypatch.setattr(adapters, "SyncFolder", WrittenMeanwhile)
    client = make_owner_client()
    if mode is PrivacyMode.PRIVATE:
        unlock(client)
    assert _press(client) == [
        (
            messages.WARNING,
            f"Đồng bộ xong: đã gửi phần mới. {SHUT_DOWN_LATER} Vẫn còn thay đổi chưa gửi.",
        )
    ]


@pytest.mark.django_db
def test_a_problem_of_sync_makes_it_a_warning(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    services.sync_now(now=NOW)
    drive.mkdir(exist_ok=True)
    (drive / "laptop-000002.age").write_bytes(b"x")  # 1 has not arrived
    assert _press(make_owner_client()) == [
        (messages.WARNING, f"Đồng bộ xong: không có gì mới. {MORE_TO_SEE}")
    ]


@pytest.mark.django_db
def test_a_problem_of_the_backup_makes_it_a_warning(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    services.sync_now(now=NOW)
    Machine.objects.update(backup_problem=BackupProblem.FOLDER, backup_problem_at=NOW)
    assert _press(make_owner_client()) == [
        (messages.WARNING, f"Đồng bộ xong: không có gì mới. {MORE_TO_SEE}")
    ]


@pytest.mark.django_db
def test_a_machine_that_lost_its_keys_is_told_why_nothing_ran(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    keys.stored = None
    # Not "turn sync on": the page of a machine that is set up has no such button.
    assert _press(make_owner_client()) == [(messages.ERROR, KEYS_NOT_FOUND)]
    with pytest.raises(services.KeysNotFound):  # also where a kept secret is opened
        services.open_secret(b"sealed")


@pytest.mark.django_db
def test_the_button_says_received_when_an_earlier_bundle_is_only_applied(
    keys: FakeKeys, drive: Path
) -> None:
    _set_up(keys)
    services.sync_now(now=NOW)
    _bundle_of_the_laptop(drive)
    assert services.pull(now=NOW) == 1  # received before this run, applied in it
    assert _press(make_owner_client()) == [(messages.SUCCESS, "Đồng bộ xong: đã nhận phần mới.")]


@pytest.mark.django_db
def test_a_second_sync_at_once_is_told_to_wait(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    client = make_owner_client()
    with sync_lock():
        assert _press(client) == [(messages.ERROR, services.SyncBusy.public_message)]


@pytest.mark.django_db
@pytest.mark.parametrize("unreadable", ["", "laptop.machine.age"])
def test_sync_now_stops_with_the_folder_error_when_pv_sync_cannot_be_read(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch, unreadable: str
) -> None:
    # PV-Sync itself, or one identity file's metadata, fails to read for a moment: never
    # mistaken for an empty folder, so no identity file and no bundle is written.
    _set_up(keys)
    adapters.write_key_file(
        drive.parent, sync_keys.key_file_name(SECRET), sync_keys.key_file_text(SECRET)
    )
    drive.mkdir()
    (drive / bundle.machine_file_name("laptop")).write_bytes(
        bundle.make_machine_file(machine="laptop", machine_id=uuid4(), secret=SECRET)
    )
    make_fiction()
    before = files_under(drive.parent)
    make_unreadable(monkeypatch, drive / unreadable if unreadable else drive)

    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    assert files_under(drive.parent) == before
    assert Machine.objects.get().sequence == 0
    assert not OutgoingBundle.objects.exists()
    assert keys.get() == SECRET


@pytest.mark.django_db
def test_the_button_returns_fixed_feedback_on_a_database_error(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingDrive(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise DatabaseError("CANARY-PRIVATE")
            super().write_new(name, data)

    _set_up(keys)
    monkeypatch.setattr(adapters, "SyncFolder", FailingDrive)
    make_fiction()
    client = make_owner_client()
    client.raise_request_exception = False
    unlock(client)

    response = client.post(BUTTON)
    assert response.status_code == 503
    page = response.content.decode()
    assert "lỗi không lường trước" in page
    assert "CANARY-PRIVATE" not in page


@pytest.mark.django_db
def test_admin_shows_what_arrived_and_the_problems(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    ReceivedBundle.objects.create(machine="laptop", sequence=1, received_at=NOW)
    ReceivedBundle.objects.create(machine="laptop", sequence=2, received_at=NOW, applied_at=NOW)
    SyncProblem.objects.create(machine="laptop", kind=ProblemKind.GAP, sequence=3, seen_at=NOW)
    status = selectors.machine_status(mode=PrivacyMode.PRIVATE)
    assert [(o.name, o.received, o.waiting) for o in status.others] == [("laptop", 2, 1)]
    assert [p.machine for p in status.problems] == ["laptop"]
    assert "3" in status.problems[0].message
    client = make_owner_client()
    unlock(client)
    page = client.get("/admin/sync/machine/").content.decode()
    assert "đang chờ gói số 3" in page


@pytest.mark.django_db
def test_the_sync_history_is_the_same_in_both_modes(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    ReceivedBundle.objects.create(machine="laptop", sequence=1, received_at=NOW)
    SyncProblem.objects.create(machine="laptop", kind=ProblemKind.GAP, sequence=2, seen_at=NOW)
    status = selectors.machine_status(mode=PrivacyMode.PUBLIC)
    with_pin = selectors.machine_status(mode=PrivacyMode.PRIVATE)
    assert len(status.others) == len(status.problems) == 1
    assert (status.others, status.problems) == (with_pin.others, with_pin.problems)


@pytest.mark.django_db
def test_the_command_reports_numbers_and_problems(
    keys: FakeKeys, drive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_up(keys)
    make_fiction("Truyện CANARY-PRIVATE")
    call_command("sync_now")
    out = capsys.readouterr().out
    assert "Đã gửi gói số 1." in out
    assert "CANARY-PRIVATE" not in out
    assert SECRET not in out
    (drive / "laptop-000002.age").write_bytes(b"x")  # 1 has not arrived
    call_command("sync_now")
    assert "laptop: đang chờ gói số 1" in capsys.readouterr().out


@pytest.mark.django_db
def test_the_command_says_what_is_missing(keys: FakeKeys, drive: Path) -> None:
    with pytest.raises(CommandError, match="Bật đồng bộ"):
        call_command("sync_now")
    _set_up(keys)
    drive.mkdir(parents=True)
    other = bundle.make_machine_file(machine="desktop", machine_id=uuid4(), secret=SECRET)
    (drive / "desktop.machine.age").write_bytes(other)
    with pytest.raises(CommandError, match="tên máy"):
        call_command("sync_now")


@pytest.mark.django_db
def test_nothing_of_a_received_record_is_kept_or_shown(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    item = {"entity": "vault.tag", "id": str(uuid4()), "base_rev": None, "rev": str(uuid4()),
            "operation": "upsert", "record": {"name": "Tag CANARY-PRIVATE"}}  # fmt: skip
    drive.mkdir(parents=True)
    laptop = bundle.make_bundle([item], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (drive / "laptop-000001.age").write_bytes(laptop)
    (drive / "laptop-000003.age").write_bytes(laptop)  # a gap, so a problem is kept too
    assert services.pull(now=NOW) == 1
    kept = [str(vars(row)) for row in [*ReceivedBundle.objects.all(), *SyncProblem.objects.all()]]
    assert kept
    assert not any("CANARY-PRIVATE" in row for row in kept)
    client = make_owner_client()
    unlock(client)
    assert "CANARY-PRIVATE" not in client.get("/admin/sync/machine/").content.decode()
