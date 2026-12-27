"""One status line for sync and backup (docs/modules/sync.md → One status line (S10))."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from pathlib import Path
from shutil import rmtree
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import (
    BackupProblem,
    GiveUp,
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
from apps.sync.status_line import LineAction, LineKind, StatusLine, status_line
from apps.sync.tests.fakes import FakeKeys, key_at
from apps.sync.tests.held import hold, record_of
from apps.sync.tests.laptop import SECRET
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange
from shared.privacy import PrivacyMode
from shared.sync_folder import SYNC_FOLDER_FILENAME
from tests.helpers import PIN, make_owner_client, unlock


class _FixedClock:
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
# 2026-12-25 08:30 in Asia/Ho_Chi_Minh (+07:00)
NOW = datetime(2026, 12, 25, 1, 30, tzinfo=UTC)
BACKUP_TODAY = datetime(2026, 12, 25, 1, 15, tzinfo=UTC)  # hôm nay 08:15

HOME = "/admin/"
MACHINE_PAGE = "/admin/sync/machine/"
CONFLICTS_OPEN = "/admin/sync/conflict/?closed_at__isempty=1"

EXPECTED_ROWS: dict[int, StatusLine] = {
    1: StatusLine(
        LineKind.TODO,
        "Ổ đĩa của máy này gần đầy (còn dưới 1 GB) nên app có thể không lưu được. Dọn bớt ổ đĩa.",
        None,
    ),
    2: StatusLine(
        LineKind.TODO,
        "Chưa bật đồng bộ nên chưa có bản sao lưu nào.",
        LineAction.TURN_ON,
    ),
    3: StatusLine(
        LineKind.TODO,
        "Máy này chưa chọn thư mục đồng bộ.",
        LineAction.CHOOSE_FOLDER,
    ),
    4: StatusLine(
        LineKind.TODO,
        "File dữ liệu của app có thể bị hỏng. Bấm “Đồng bộ ngay” để thử lại; "
        "nếu vẫn vậy, bấm “Khôi phục từ bản sao lưu” ở trang Đồng bộ.",
        LineAction.SYNC,
    ),
    5: StatusLine(
        LineKind.TODO,
        "Có máy khác cũng dùng tên của máy này. Đổi tên ở trang Đồng bộ; "
        "nếu trang đó không có nút “Đổi tên”, kiểm tra xem đã chọn đúng thư mục đồng bộ chưa.",
        LineAction.SYNC_PAGE,
    ),
    6: StatusLine(
        LineKind.TODO,
        "Thiếu chìa khóa đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm “Đồng bộ ngay”; "
        "nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ.",
        LineAction.SYNC,
    ),
    7: StatusLine(
        LineKind.TODO,
        "Không đọc hoặc ghi được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm "
        "“Đồng bộ ngay”.",
        LineAction.SYNC,
    ),
    8: StatusLine(
        LineKind.TODO,
        "Có dữ liệu do bản Personal Vault mới hơn tạo. Cập nhật app trên máy này rồi mở lại.",
        None,
    ),
    9: StatusLine(
        LineKind.TODO,
        "Lần đồng bộ hoặc sao lưu gần nhất gặp lỗi. Bấm “Đồng bộ ngay” để thử lại.",
        LineAction.SYNC,
    ),
    10: StatusLine(
        LineKind.TODO,
        "Có xung đột đang chờ bạn chọn.",
        LineAction.CONFLICTS,
    ),
    11: StatusLine(
        LineKind.TODO,
        "Có xung đột cần PIN để xem.",
        LineAction.PIN,
    ),
    12: StatusLine(
        LineKind.WAIT,
        "Đang chờ một phần dữ liệu của máy này. Đợi Google Drive tải xong, app tự nhận tiếp.",
        None,
    ),
    13: StatusLine(
        LineKind.WAIT,
        "Có thay đổi chưa gửi. App tự gửi trong khoảng 15 phút; "
        "sắp tắt máy thì bấm “Đồng bộ ngay”.",
        LineAction.SYNC,
    ),
    14: StatusLine(
        LineKind.WAIT,
        "Đang chờ một phần dữ liệu của máy “laptop”. Đợi Google Drive tải xong, app tự nhận tiếp; "
        "nếu đã tải xong mà vẫn vậy, nhờ máy đó gửi lại ở trang Đồng bộ.",
        LineAction.SYNC_PAGE,
    ),
    15: StatusLine(
        LineKind.WAIT,
        "Đã nhờ máy “laptop” gửi lại. Mở Personal Vault trên máy đó và đợi nó đồng bộ.",
        None,
    ),
    16: StatusLine(
        LineKind.WAIT,
        "Hôm nay chưa sao lưu. App tự làm trong khoảng 15 phút.",
        LineAction.SYNC,
    ),
    17: StatusLine(
        LineKind.FINE,
        "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 08:15.",
        None,
    ),
}

pytestmark = pytest.mark.django_db


def _fine_machine() -> Machine:
    """A machine in row 17: set up, backed up today, nothing to send or fix."""
    machine = services.set_machine_name("desktop")
    Machine.objects.filter(pk=machine.pk).update(
        last_backup_at=BACKUP_TODAY, last_backup_name="desktop-20261225-081500.bak.age"
    )
    SyncChange.objects.all().delete()
    machine.refresh_from_db()
    return machine


def _open_conflict(*, nsfw: bool) -> None:
    title = "Truyện CANARY-PRIVATE" if nsfw else "Truyện thường"
    story = make_fiction(title, nsfw=nsfw)
    SyncChange.objects.all().delete()
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"]["rating"] = 8
    hold(ENTRY_ENTITY, story.pk, record)


def _arrange_row(
    row: int,
    *,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    machine_name: str = "laptop",
) -> None:
    """Add the condition for `row` on top of the current state (row 17 baseline assumed
    unless `row == 2`)."""
    if row == 1:
        monkeypatch.setattr(adapters, "is_disk_nearly_full", lambda: True)
    elif row == 2:
        Machine.objects.all().delete()
    elif row == 3:
        settings.SYNC_DIR = None
    elif row == 4:
        Machine.objects.update(backup_problem=BackupProblem.DAMAGED_COPY, backup_problem_at=NOW)
    elif row == 5:
        SyncProblem.objects.update_or_create(
            machine="desktop", defaults={"kind": ProblemKind.SAME_NAME, "seen_at": NOW}
        )
    elif row == 6:
        SyncProblem.objects.update_or_create(
            machine=machine_name, defaults={"kind": ProblemKind.OTHER_PASSPHRASE, "seen_at": NOW}
        )
    elif row == 7:
        Machine.objects.update(backup_problem=BackupProblem.FOLDER, backup_problem_at=NOW)
    elif row == 8:
        SyncProblem.objects.update_or_create(
            machine=machine_name,
            defaults={"kind": ProblemKind.NEWER_APP, "sequence": 1, "seen_at": NOW},
        )
    elif row == 9:
        Machine.objects.update(backup_problem=BackupProblem.CHECK_FAILED, backup_problem_at=NOW)
    elif row == 10:
        _open_conflict(nsfw=False)
    elif row == 11:
        _open_conflict(nsfw=True)
    elif row == 12:
        SyncProblem.objects.update_or_create(
            machine="desktop",
            defaults={"kind": ProblemKind.GAP, "sequence": 1, "seen_at": NOW},
        )
    elif row == 13:
        make_fiction("Truyện mới")
    elif row == 14:
        SyncProblem.objects.update_or_create(
            machine=machine_name,
            defaults={"kind": ProblemKind.GAP, "sequence": 1, "seen_at": NOW},
        )
    elif row == 15:
        SyncProblem.objects.update_or_create(
            machine=machine_name,
            defaults={"kind": ProblemKind.GAP, "sequence": 1, "seen_at": NOW},
        )
        GiveUp.objects.update_or_create(
            machine=machine_name,
            before_sequence=None,
            defaults={"from_sequence": 1, "asked_at": NOW, "asked_in": 1},
        )
    elif row == 16:
        Machine.objects.update(last_backup_at=None, last_backup_name="")
    elif row == 17:
        pass
    else:
        raise AssertionError(f"unexpected row {row}")


# --- Rule 1: each of the 17 rows alone, row 17 times/peers, row 13 causes --------------------


@pytest.mark.parametrize("row", range(1, 18))
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_each_of_the_seventeen_rows_alone(
    row: int,
    mode: PrivacyMode,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    if row != 2:
        _fine_machine()
    _arrange_row(row, monkeypatch=monkeypatch, settings=settings)

    line = status_line(mode=mode, now=NOW)
    expected = EXPECTED_ROWS[10] if row == 11 and mode is PRIVATE else EXPECTED_ROWS[row]
    assert line == expected


def test_row_17_with_two_other_machines_shows_the_latest_and_formats_local_midnight(
    drive: Path,
) -> None:
    _fine_machine()
    # 00:05 local (+07:00) on 2026-12-25 = 2026-12-24 17:05 UTC.
    local_midnight_now = datetime(2026, 12, 24, 17, 5, tzinfo=UTC)
    today_backup = datetime(2026, 12, 24, 17, 1, tzinfo=UTC)  # 2026-12-25 00:01 local (hôm nay)
    Machine.objects.update(last_backup_at=today_backup)

    # No other machine yet.
    assert status_line(mode=PUBLIC, now=local_midnight_now) == StatusLine(
        LineKind.FINE,
        "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 00:01.",
        None,
    )

    # Older machine received two days ago (23/12/2026 23:59 local = 23/12 16:59 UTC).
    two_days_ago = datetime(2026, 12, 23, 16, 59, tzinfo=UTC)
    ReceivedBundle.objects.create(machine="alpha", sequence=1, received_at=two_days_ago)
    assert status_line(mode=PUBLIC, now=local_midnight_now) == StatusLine(
        LineKind.FINE,
        "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 00:01. "
        "Nhận từ máy “alpha”: 23/12/2026 23:59.",
        None,
    )

    # Newer machine received yesterday just before local midnight (24/12 23:59 local = 16:59 UTC).
    yesterday_late = datetime(2026, 12, 24, 16, 59, tzinfo=UTC)
    ReceivedBundle.objects.create(machine="zeta", sequence=1, received_at=yesterday_late)
    assert status_line(mode=PUBLIC, now=local_midnight_now) == StatusLine(
        LineKind.FINE,
        "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 00:01. "
        "Nhận từ máy “zeta”: hôm qua 23:59.",
        None,
    )

    # Even newer arrival today just after local midnight.
    today_received = datetime(2026, 12, 24, 17, 3, tzinfo=UTC)  # 00:03 local
    ReceivedBundle.objects.create(machine="alpha", sequence=2, received_at=today_received)
    assert status_line(mode=PUBLIC, now=local_midnight_now) == StatusLine(
        LineKind.FINE,
        "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 00:01. "
        "Nhận từ máy “alpha”: hôm nay 00:03.",
        None,
    )


@pytest.mark.parametrize(
    "cause",
    ["change", "outgoing_bundle", "own_ask", "peer_ask", "send_back"],
)
def test_row_13_triggers_for_each_push_cause(
    cause: str, keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys.set(SECRET)
    _fine_machine()
    if cause == "change":
        make_fiction("Truyện chưa gửi")
    elif cause == "outgoing_bundle":
        # Push commits OutgoingBundle then folder fails during delivery; folder problem clears.
        make_fiction("Truyện kẹt")

        class FailWrite(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                if name.startswith("desktop-"):
                    raise OSError("drive offline")
                super().write_new(name, data)

        monkeypatch.setattr(adapters, "SyncFolder", FailWrite)
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)
        assert OutgoingBundle.objects.exists()
        assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
        SyncProblem.objects.filter(kind=ProblemKind.FOLDER).delete()
    elif cause == "own_ask":
        SyncProblem.objects.create(machine="laptop", kind=ProblemKind.GAP, sequence=1, seen_at=NOW)
        services.ask_resend(machine="laptop", sequence=1, now=NOW)
    elif cause == "peer_ask":
        # Another machine asked this machine to resend from bundle 1.
        GiveUp.objects.create(machine="desktop", from_sequence=1, asked_at=NOW)
    elif cause == "send_back":
        story = make_fiction("Truyện cần gửi lại")
        SyncChange.objects.all().delete()
        from apps.sync.services.lost import note_send_back, record_applied_change

        record_applied_change(
            machine="laptop",
            sequence=1,
            entity=ENTRY_ENTITY,
            entity_id=story.pk,
            revisions=[story.rev],
        )
        note_send_back("laptop", first=1, before=2)
    else:
        raise AssertionError(cause)

    assert services.has_to_send() is True
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[13]


def test_is_disk_nearly_full_uses_one_gib_threshold_and_treats_oserror_as_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one_gib = 1024**3
    monkeypatch.setattr(adapters, "free_disk_bytes", lambda _path: one_gib - 1)
    assert adapters.is_disk_nearly_full() is True
    monkeypatch.setattr(adapters, "free_disk_bytes", lambda _path: one_gib)
    assert adapters.is_disk_nearly_full() is False

    def fail(_path: Path) -> int:
        raise OSError("cannot stat disk")

    monkeypatch.setattr(adapters, "free_disk_bytes", fail)
    assert adapters.is_disk_nearly_full() is False


# --- Rule 2: ordering of neighbouring pairs, unopened identity, request sent → row 15 --------


NEIGHBOURS: list[tuple[int, int, PrivacyMode]] = [
    (1, 2, PUBLIC),
    (1, 3, PUBLIC),
    (2, 3, PUBLIC),
    (3, 4, PUBLIC),
    (4, 5, PUBLIC),
    (5, 6, PUBLIC),
    (6, 7, PUBLIC),
    (7, 8, PUBLIC),
    (8, 9, PUBLIC),
    (9, 10, PUBLIC),
    (10, 11, PUBLIC),
    (11, 12, PUBLIC),
    (10, 12, PRIVATE),
    (12, 13, PUBLIC),
    (13, 14, PUBLIC),
    (14, 15, PUBLIC),
    (15, 16, PUBLIC),
    (16, 17, PUBLIC),
]


@pytest.mark.parametrize(("upper", "lower", "mode"), NEIGHBOURS)
def test_upper_row_wins_over_its_neighbour(
    upper: int,
    lower: int,
    mode: PrivacyMode,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    if upper != 2 and lower != 2:
        _fine_machine()
    # Two distinct peer names when both rows attach to peer SyncProblems.
    _arrange_row(lower, monkeypatch=monkeypatch, settings=settings, machine_name="tablet")
    _arrange_row(upper, monkeypatch=monkeypatch, settings=settings, machine_name="laptop")

    assert status_line(mode=mode, now=NOW) == EXPECTED_ROWS[upper]


def test_unopened_identity_file_leaves_sync_key_and_backup_folder_problems_and_shows_row_6(
    keys: FakeKeys, drive: Path
) -> None:
    keys.set(SECRET)
    _fine_machine()
    drive.mkdir(parents=True)
    # Identity file sealed with another key that this machine does not hold.
    other_key = key_at(45)
    (drive / bundle.machine_file_name("desktop")).write_bytes(
        bundle.make_machine_file(
            machine="desktop", machine_id=Machine.objects.get().machine_id, secret=other_key
        )
    )
    with pytest.raises(services.PassphraseChanged):
        services.sync_now(now=NOW)
    with pytest.raises(services.BackupError):
        services.backup_now(now=NOW)

    assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.OWN_PASSPHRASE
    assert Machine.objects.get().backup_problem == BackupProblem.FOLDER
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[6]


def test_resend_request_moves_from_row_13_to_row_15_once_sent_and_back_if_resent(
    keys: FakeKeys, drive: Path
) -> None:
    keys.set(SECRET)
    _fine_machine()
    drive.mkdir(parents=True)
    # Gap on laptop: bundle 1 missing, bundle 2 present.
    (drive / "laptop-000002.age").write_bytes(b"sealed-later")
    services.sync_now(now=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[14]

    # Ask to resend: not sent yet → row 13.
    services.ask_resend(machine="laptop", sequence=1, now=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[13]

    # Sync sends the request (asked_in is set) → row 15.
    services.sync_now(now=NOW)
    request = GiveUp.objects.get(machine="laptop", before_sequence__isnull=True)
    assert request.asked_in is not None
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[15]

    # If this machine must declare a give-up covering asked_in, recovery_push will send it again.
    GiveUp.objects.create(machine="desktop", from_sequence=request.asked_in, asked_at=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[13]


def test_row_13_holds_after_restore_for_fresh_numbers_until_first_sync(
    keys: FakeKeys, drive: Path
) -> None:
    keys.set(SECRET)
    _fine_machine()
    services.sync_now(now=NOW)  # leaves desktop's identity file in PV-Sync, as before a restore
    # A restore raises fresh_from above the machine's last known sequence so the next push
    # declares the fresh numbers even with no unsent edits.
    Machine.objects.update(sequence=2, fresh_from=50)
    assert services.has_to_send() is True
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[13]

    result = services.sync_now(now=NOW)
    assert result.sent == 51
    assert services.has_to_send() is False
    assert status_line(mode=PUBLIC, now=NOW).kind is LineKind.FINE


def test_row_15_holds_after_damaged_file_is_deleted_until_other_machine_declares(
    keys: FakeKeys, drive: Path
) -> None:
    keys.set(SECRET)
    _fine_machine()
    drive.mkdir(parents=True)
    # Bundle 1 arrived cleanly; bundle 2 is damaged.
    first = bundle.make_bundle([], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (drive / "laptop-000001.age").write_bytes(first)
    damaged = drive / "laptop-000002.age"
    damaged.write_bytes(b"damaged")
    services.sync_now(now=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[14]

    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    services.sync_now(now=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[15]

    # Deleting the damaged file makes _pull_machine clear SyncProblem, while the request stays open.
    damaged.unlink()
    services.sync_now(now=NOW)
    assert not SyncProblem.objects.filter(machine="laptop").exists()
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[15]

    # Once the other machine declares giving up from sequence 2, the request closes.
    replacement = bundle.make_bundle(
        [], machine="laptop", sequence=3, now=NOW, secret=SECRET, gives_up=2
    )
    (drive / "laptop-000003.age").write_bytes(replacement)
    services.sync_now(now=NOW)
    assert status_line(mode=PUBLIC, now=NOW).kind is LineKind.FINE


def test_row_15_ends_when_the_late_bundle_arrives_after_all(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    _fine_machine()
    drive.mkdir(parents=True)
    # Bundle 1 missing, bundle 2 present -> gap on laptop (row 14).
    late = bundle.make_bundle([], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    second = bundle.make_bundle([], machine="laptop", sequence=2, now=NOW, secret=SECRET)
    (drive / "laptop-000002.age").write_bytes(second)
    services.sync_now(now=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[14]

    # Ask to resend and push the request -> row 15.
    services.ask_resend(machine="laptop", sequence=1, now=NOW)
    services.sync_now(now=NOW)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[15]

    # Now the missing bundle 1 arrives late (no give-up from laptop, so GiveUp stays open).
    (drive / "laptop-000001.age").write_bytes(late)
    services.sync_now(now=NOW)
    assert GiveUp.objects.filter(machine="laptop", before_sequence__isnull=True).exists()
    assert not SyncProblem.objects.filter(machine="laptop").exists()
    assert status_line(mode=PUBLIC, now=NOW).kind is LineKind.FINE


def test_multiple_problems_in_one_row_pick_the_first_machine_by_name(drive: Path) -> None:
    _fine_machine()
    for name in ("zeta", "alpha"):
        SyncProblem.objects.create(machine=name, kind=ProblemKind.GAP, sequence=1, seen_at=NOW)
    assert "“alpha”" in status_line(mode=PUBLIC, now=NOW).text

    for name in ("zeta", "alpha"):
        GiveUp.objects.create(machine=name, from_sequence=1, asked_at=NOW, asked_in=1)
    assert "“alpha”" in status_line(mode=PUBLIC, now=NOW).text


def test_later_expensive_checks_are_skipped_when_an_earlier_row_holds(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fine_machine()
    Machine.objects.update(backup_problem=BackupProblem.FOLDER, backup_problem_at=NOW)

    def must_not_run(*, mode: PrivacyMode) -> tuple[int, bool]:
        raise AssertionError("conflicts must not be computed when an earlier row wins")

    monkeypatch.setattr(selectors, "open_conflicts_seen", must_not_run)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[7]


# --- Rule 3: every ProblemKind x (own, other) and every BackupProblem != row 17 --------------


@pytest.mark.parametrize("kind", list(ProblemKind))
@pytest.mark.parametrize("who", ["desktop", "laptop"])
def test_every_sync_problem_kind_and_machine_gives_a_non_fine_line(
    kind: ProblemKind, who: str, drive: Path
) -> None:
    _fine_machine()
    SyncProblem.objects.create(machine=who, kind=kind, sequence=1, seen_at=NOW)
    line = status_line(mode=PUBLIC, now=NOW)
    assert line.kind is not LineKind.FINE


@pytest.mark.parametrize("problem", list(BackupProblem))
def test_every_backup_problem_gives_a_non_fine_line(problem: BackupProblem, drive: Path) -> None:
    _fine_machine()
    Machine.objects.update(backup_problem=problem, backup_problem_at=NOW)
    line = status_line(mode=PUBLIC, now=NOW)
    assert line.kind is not LineKind.FINE
    if problem is BackupProblem.NOT_SET_UP:
        assert line == EXPECTED_ROWS[6]


# --- Rule 4: privacy without PIN and no stray digits -----------------------------------------


def test_hidden_conflict_reveals_only_row_11_and_normal_plus_hidden_is_row_10(drive: Path) -> None:
    _fine_machine()
    _open_conflict(nsfw=True)
    line = status_line(mode=PUBLIC, now=NOW)
    assert line == EXPECTED_ROWS[11]
    assert "CANARY-PRIVATE" not in line.text

    _open_conflict(nsfw=False)
    assert status_line(mode=PUBLIC, now=NOW) == EXPECTED_ROWS[10]


@pytest.mark.parametrize("row", range(1, 17))
def test_no_row_text_contains_a_digit_except_fixed_numbers_times_and_machine_name(
    row: int, drive: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    if row != 2:
        _fine_machine()
    _arrange_row(row, monkeypatch=monkeypatch, settings=settings, machine_name="may-phu")
    line = status_line(mode=PUBLIC, now=NOW)
    expected = EXPECTED_ROWS[row]
    expected_text = expected.text.replace("“laptop”", "“may-phu”")
    assert line == StatusLine(expected.kind, expected_text, expected.action)
    stripped = line.text.replace("1 GB", "").replace("15 phút", "")
    assert not re.search(r"\d", stripped), f"row {row}: {line.text}"


# --- Rule 5: admin Home page -----------------------------------------------------------------


def test_home_page_shows_status_line_for_owner_not_visitor_and_never_reads_folder_or_keys(
    keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.turn_on(name="desktop", now=NOW)
    Machine.objects.update(last_backup_at=BACKUP_TODAY)
    SyncChange.objects.all().delete()
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))

    def forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("home page must not read the sync folder or key files")

    monkeypatch.setattr(adapters, "require_kept_base", forbid)
    monkeypatch.setattr(adapters, "read_key_files", forbid)
    monkeypatch.setattr(adapters, "sync_base_dir", forbid)
    monkeypatch.setattr(adapters.keys, "get", forbid)

    # Visitor gets redirected to login and sees no status line.
    visitor = Client().get(HOME)
    assert visitor.status_code == 302
    assert visitor["Location"].startswith("/admin/login/")

    owner = make_owner_client()
    response = owner.get(HOME)
    assert response.status_code == 200
    page = html.unescape(response.content.decode())
    assert 'role="status"' in page
    assert 'class="messagelist"' in page
    assert 'class="success"' in page
    assert EXPECTED_ROWS[17].text in page

    # With an unsent change, the status line and its POST button appear above the app list.
    make_fiction("Truyện ở trang chủ")
    page = html.unescape(owner.get(HOME).content.decode())
    assert EXPECTED_ROWS[13].text in page
    assert 'action="/admin/sync/machine/sync-now/"' in page
    assert page.index(EXPECTED_ROWS[13].text) < page.index("Xuất / nhập dữ liệu")


def test_home_page_shows_row_7_and_still_opens_when_sync_folder_file_is_unreadable(
    keys: FakeKeys, google: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.turn_on(name="desktop", now=NOW)
    Machine.objects.update(last_backup_at=BACKUP_TODAY)
    SyncChange.objects.all().delete()
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))

    kept = Path(settings.DATA_DIR) / SYNC_FOLDER_FILENAME
    kept.unlink()
    kept.mkdir()  # reading a directory raises PermissionError/IsADirectoryError (OSError)

    response = make_owner_client().get(HOME)
    assert response.status_code == 200
    page = html.unescape(response.content.decode())
    assert EXPECTED_ROWS[7].text in page
    assert 'class="warning"' in page


# --- Rule 6: Máy này page --------------------------------------------------------------------


def test_sync_page_shows_row_7_at_once_when_folder_is_gone_and_keeps_details(
    keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.turn_on(name="desktop", now=NOW)
    Machine.objects.update(last_backup_at=BACKUP_TODAY)
    SyncChange.objects.all().delete()
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))
    rmtree(google)

    owner = make_owner_client()
    page = html.unescape(owner.get(MACHINE_PAGE).content.decode())
    assert EXPECTED_ROWS[7].text in page
    assert (
        "App không biết Google Drive đã tải lên xong chưa: "
        "xem biểu tượng Google Drive trước khi tắt máy." in page
    )
    assert "<h2>Chi tiết</h2>" in page
    assert page.index(EXPECTED_ROWS[7].text) < page.index("<h2>Chi tiết</h2>")
    assert "Máy này: desktop" in page
    assert "Bản sao lưu gần nhất:" in page


def test_sync_page_omits_buttons_that_only_open_this_page(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))
    owner = make_owner_client()

    # Before turning on: row 2 line + turn-on form, no link button back to this page, no Drive note.
    before = html.unescape(owner.get(MACHINE_PAGE).content.decode())
    assert EXPECTED_ROWS[2].text in before
    assert "<h2>Bật đồng bộ</h2>" in before
    assert 'value="Bật đồng bộ"' in before
    assert ">Bật đồng bộ</a>" not in before
    assert "App không biết Google Drive đã tải lên xong chưa" not in before

    # Row 5 (SAME_NAME) and row 14 (unasked peer gap): no "Mở trang Đồng bộ" link on Máy này.
    _fine_machine()
    SyncProblem.objects.create(machine="desktop", kind=ProblemKind.SAME_NAME, seen_at=NOW)
    row5 = html.unescape(owner.get(MACHINE_PAGE).content.decode())
    assert EXPECTED_ROWS[5].text in row5
    assert "Mở trang Đồng bộ" not in row5

    SyncProblem.objects.all().delete()
    SyncProblem.objects.create(machine="laptop", kind=ProblemKind.GAP, sequence=1, seen_at=NOW)
    row14 = html.unescape(owner.get(MACHINE_PAGE).content.decode())
    assert EXPECTED_ROWS[14].text in row14
    assert "Mở trang Đồng bộ" not in row14


# --- Rule 7: every button/link works and "Mở NSFW" lands on open conflicts -------------------


def _status_href(page: str) -> str:
    match = re.search(r'<ul class="messagelist" role="status">.*?href="([^"]+)"', page, re.DOTALL)
    assert match is not None, page
    return html.unescape(match.group(1))


def test_every_status_line_link_opens_and_pin_leads_to_open_conflicts(
    keys: FakeKeys, google: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))
    owner = make_owner_client()

    # TURN_ON link on Home → Máy này (200)
    home = owner.get(HOME).content.decode()
    turn_on_href = _status_href(home)
    assert turn_on_href == MACHINE_PAGE
    assert owner.get(turn_on_href).status_code == 200

    # CHOOSE_FOLDER link → folder choice page (200)
    _fine_machine()
    settings.SYNC_DIR = None
    home = owner.get(HOME).content.decode()
    folder_href = _status_href(home)
    assert folder_href == "/admin/sync/machine/folder/"
    assert owner.get(folder_href).status_code == 200

    # SYNC_PAGE link (row 5) → Máy này (200)
    settings.SYNC_DIR = google
    google.mkdir(parents=True, exist_ok=True)
    SyncProblem.objects.create(machine="desktop", kind=ProblemKind.SAME_NAME, seen_at=NOW)
    home = owner.get(HOME).content.decode()
    sync_page_href = _status_href(home)
    assert sync_page_href == MACHINE_PAGE
    assert owner.get(sync_page_href).status_code == 200
    SyncProblem.objects.all().delete()

    # CONFLICTS link (row 10) → open conflicts (200)
    _open_conflict(nsfw=False)
    home = owner.get(HOME).content.decode()
    conflicts_href = _status_href(home)
    assert conflicts_href == CONFLICTS_OPEN
    assert owner.get(conflicts_href).status_code == 200

    # PIN link (row 11) → unlock page (200) → right PIN → open conflicts (200)
    from apps.sync.models import Conflict

    Conflict.objects.all().delete()
    _open_conflict(nsfw=True)
    hidden_conflict = Conflict.objects.get(closed_at__isnull=True)
    home = owner.get(HOME).content.decode()
    pin_href = _status_href(home)
    assert pin_href == f"/privacy/unlock/?{urlencode({'next': CONFLICTS_OPEN})}"
    pin_page = owner.get(pin_href)
    assert pin_page.status_code == 200
    unlocked = owner.post("/privacy/unlock/", {"pin": PIN, "next": CONFLICTS_OPEN}, follow=True)
    assert unlocked.redirect_chain == [(CONFLICTS_OPEN, 302)]
    assert unlocked.status_code == 200
    assert f"/admin/sync/conflict/{hidden_conflict.pk}/change/" in unlocked.content.decode()


def test_sync_button_on_home_posts_with_csrf_and_reaches_sync_page(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys.set(SECRET)
    _fine_machine()
    make_fiction("Truyện bấm nút ở trang chủ")
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))

    owner = make_owner_client()
    # Enforce CSRF checks on the client so a missing CSRF token in the inclusion tag fails.
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies = owner.cookies
    page = csrf_client.get(HOME).content.decode()
    match = re.search(
        r'<ul class="messagelist" role="status">.*?'
        r'name="csrfmiddlewaretoken" value="([^"]+)"',
        page,
        re.DOTALL,
    )
    assert match is not None
    response = csrf_client.post(
        "/admin/sync/machine/sync-now/",
        {"csrfmiddlewaretoken": match.group(1)},
        follow=True,
    )
    assert response.redirect_chain == [(MACHINE_PAGE, 302)]
    assert response.status_code == 200
    # Push made a fresh backup at NOW (08:30 local).
    assert "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 08:30." in html.unescape(
        response.content.decode()
    )


def test_changing_folder_through_the_page_clears_old_sync_problems_and_status_line(
    keys: FakeKeys, google: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.turn_on(name="desktop", now=NOW)
    SyncChange.objects.all().delete()
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))
    owner = make_owner_client()

    # Old folder disappears -> pressing "Đồng bộ ngay" leaves both SyncProblem and BackupProblem.
    rmtree(google)
    owner.post("/admin/sync/machine/sync-now/")
    assert SyncProblem.objects.filter(machine="desktop", kind=ProblemKind.FOLDER).exists()
    assert Machine.objects.get().backup_problem == BackupProblem.FOLDER
    assert EXPECTED_ROWS[7].text in html.unescape(owner.get(MACHINE_PAGE).content.decode())

    # Switching to another folder drops SyncProblem and the folder BackupProblem (and its time).
    other = tmp_path / "other" / "PersonalVault"
    other.parent.mkdir()
    moved = owner.post("/admin/sync/machine/folder/", {"folder": str(other)}, follow=True)
    assert moved.redirect_chain == [(MACHINE_PAGE, 302)]
    assert not SyncProblem.objects.exists()
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.backup_problem_at) == ("", None)
    line = status_line(mode=PUBLIC, now=NOW)
    assert line not in (EXPECTED_ROWS[5], EXPECTED_ROWS[6], EXPECTED_ROWS[7])
    assert line.text in html.unescape(moved.content.decode())

    # Submitting the same folder already in use does not clear problems.
    SyncProblem.objects.create(machine="laptop", kind=ProblemKind.OTHER_PASSPHRASE, seen_at=NOW)
    Machine.objects.update(backup_problem=BackupProblem.KEYS, backup_problem_at=NOW)
    owner.post("/admin/sync/machine/folder/", {"folder": str(other)}, follow=True)
    assert SyncProblem.objects.filter(machine="laptop").exists()
    assert Machine.objects.get().backup_problem == BackupProblem.KEYS

    # Moving again clears a kept KEYS problem too.
    third = tmp_path / "third" / "PersonalVault"
    third.parent.mkdir()
    owner.post("/admin/sync/machine/folder/", {"folder": str(third)}, follow=True)
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.backup_problem_at) == ("", None)

    # Non-folder backup problems stay when changing folders.
    for kept in (
        BackupProblem.DAMAGED_COPY,
        BackupProblem.CHECK_FAILED,
        BackupProblem.UNEXPECTED,
    ):
        Machine.objects.update(backup_problem=kept, backup_problem_at=NOW)
        next_dir = tmp_path / f"dir-{kept}" / "PersonalVault"
        next_dir.parent.mkdir()
        owner.post("/admin/sync/machine/folder/", {"folder": str(next_dir)}, follow=True)
        machine = Machine.objects.get()
        assert (machine.backup_problem, machine.backup_problem_at) == (kept, NOW)


def test_renaming_through_the_page_clears_same_name_problem_and_row_5(
    keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.turn_on(name="desktop", now=NOW)
    SyncChange.objects.all().delete()
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))
    # Another machine already claimed "desktop" in the folder.
    pv_sync = google / adapters.FOLDER_NAME
    pv_sync.mkdir(parents=True, exist_ok=True)
    secret = keys.get()
    assert secret is not None
    (pv_sync / bundle.machine_file_name("desktop")).write_bytes(
        bundle.make_machine_file(machine="desktop", machine_id=uuid4(), secret=secret)
    )
    owner = make_owner_client()

    # Pressing "Đồng bộ ngay" leaves SAME_NAME on sync and FOLDER on backup.
    owner.post("/admin/sync/machine/sync-now/")
    assert SyncProblem.objects.filter(machine="desktop", kind=ProblemKind.SAME_NAME).exists()
    assert Machine.objects.get().backup_problem == BackupProblem.FOLDER
    assert EXPECTED_ROWS[5].text in html.unescape(owner.get(MACHINE_PAGE).content.decode())

    # Renaming clears SAME_NAME and the kept FOLDER backup problem; the line leaves rows 5-7.
    renamed = owner.post("/admin/sync/machine/rename/", {"name": "desktop-2"}, follow=True)
    assert renamed.redirect_chain == [(MACHINE_PAGE, 302)]
    assert not SyncProblem.objects.filter(kind=ProblemKind.SAME_NAME).exists()
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.backup_problem_at) == ("", None)
    line = status_line(mode=PUBLIC, now=NOW)
    assert line not in (EXPECTED_ROWS[5], EXPECTED_ROWS[6], EXPECTED_ROWS[7])
    assert line.text in html.unescape(renamed.content.decode())

    # A rename without SAME_NAME does not clear a genuine FOLDER backup problem.
    Machine.objects.update(backup_problem=BackupProblem.FOLDER, backup_problem_at=NOW)
    owner.post("/admin/sync/machine/rename/", {"name": "desktop-3"}, follow=True)
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.backup_problem_at) == (BackupProblem.FOLDER, NOW)


def test_sync_page_details_agree_with_row_13_when_only_a_request_waits(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys.set(SECRET)
    _fine_machine()
    SyncProblem.objects.create(machine="laptop", kind=ProblemKind.GAP, sequence=1, seen_at=NOW)
    services.ask_resend(machine="laptop", sequence=1, now=NOW)
    monkeypatch.setattr(vault, "clock", _FixedClock(NOW))
    owner = make_owner_client()

    # Without the PIN: details say "Có thay đổi chưa gửi." (not "Đã gửi hết.") matching row 13.
    public_page = html.unescape(owner.get(MACHINE_PAGE).content.decode())
    assert EXPECTED_ROWS[13].text in public_page
    assert "Đã gửi hết." not in public_page
    assert "· Có thay đổi chưa gửi.</p>" in public_page

    # With the PIN: the numeric change count stays.
    unlock(owner)
    private_page = html.unescape(owner.get(MACHINE_PAGE).content.decode())
    assert "thay đổi chờ gửi: 0" in private_page
