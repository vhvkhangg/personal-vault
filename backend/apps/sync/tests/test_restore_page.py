"""The restore page over HTTP, with the settings and addresses of its own server laid over the
test ones (docs/modules/sync.md → Restore from the app (S8)). The server itself, as a real
process, is in `test_restore_process.py`."""

from __future__ import annotations

import html
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from shutil import copytree
from typing import Any

import pytest
from django.test import Client
from django.urls import get_resolver
from pytest_django.fixtures import Settings
from pytest_django.plugin import DjangoDbBlocker

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, services, views
from apps.sync.services.lock import using_folder
from apps.sync.services.restore_job import JobState, RestoreJob
from apps.sync.tests.damage import save_test_db
from apps.sync.tests.fakes import FakeDriveFinder, FakeKeys, FakeProcessEnd, wait_until
from apps.sync.tests.laptop import NOW, SECRET
from shared.sync_folder import read_sync_folder, write_sync_folder

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = "/khoi-phuc/"
START, ANSWER, LEAVE, FOLDER = (f"{PAGE}{name}/" for name in ("start", "answer", "leave", "folder"))
PREPARING = "Việc này có thể mất vài phút"
REFRESH_SECONDS = 2
NO_DATA_REASON = (
    "Trang này mở vì trên máy này chưa có dữ liệu của Personal Vault. Muốn lấy lại dữ liệu cũ, "
    "hãy khôi phục bản mới nhất."
)
DAMAGED_REASON = (
    "Trang này mở vì file dữ liệu của Personal Vault trên máy này bị hỏng. Nên khôi phục bản mới "
    "nhất; file hỏng được cất lại, không bị xóa."
)
START_NEW = (
    "“Bắt đầu mới” mở Personal Vault chưa có dữ liệu nào. Chọn nút này khi đây là máy thứ hai của "
    "bạn hoặc bạn muốn làm lại từ đầu. Các bản sao lưu vẫn còn nguyên."
)
OPEN_ANYWAY = (
    "“Cứ mở Personal Vault” thử mở app bằng file hỏng: app có thể thiếu dữ liệu hoặc báo lỗi. Nếu "
    "không mở được, trang này sẽ hiện lại."
)
# With the address: the page may be the answer to a form, whose own address takes no GET.
REFRESH = f'<meta http-equiv="refresh" content="{REFRESH_SECONDS}; url={PAGE}">'


@dataclass
class Computer:
    """The desktop synced once more after its backup; its data dir holds its database."""

    data: Path
    google: Path
    backup: str
    client: Client

    @property
    def live(self) -> Path:
        return self.data / "vault.sqlite3"

    def _read(self, response: Any) -> str:
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        page = response.content.decode()
        assert "--" not in page  # no option of the command, no HTML comment
        assert "CANARY-PRIVATE" not in page
        return html.unescape(page)

    def see(self) -> str:
        return self._read(self.client.get(PAGE))

    def post(self, address: str, **values: str) -> str:
        """Send a form; the page that follows."""
        response = self.client.post(address, values)
        if response.status_code == 302:
            assert response["Location"] == PAGE
            return self.see()
        return self._read(response)

    def start(self, **values: str) -> str:
        """Start a restore and wait until it asks or fails; the page then."""
        self.post(START, **{"name": self.backup, **values})
        return self.settle()

    def settle(self) -> str:
        working = {JobState.PREPARING, JobState.INSTALLING}
        wait_until(lambda: services.current_restore.current().state not in working)
        return self.see()


@pytest.fixture(autouse=True)
def _one_job_per_test(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    job = RestoreJob()
    monkeypatch.setattr(services, "current_restore", job)
    yield
    wait_until(lambda: job.current().state is not JobState.PREPARING)
    job.decline(job.current().id)


@pytest.fixture
def computer(keys: FakeKeys, google: Path, settings: Settings, restore_server: None) -> Computer:
    data = Path(settings.DATA_DIR)
    google.mkdir()
    write_sync_folder(data, google)
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction("Truyện một CANARY-PRIVATE")
    backup = services.backup_now(now=NOW)
    make_fiction("Truyện hai CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(minutes=1)).sent == 1
    save_test_db(data / "vault.sqlite3")
    return Computer(data, google, backup, Client())


def _hidden(page: str, name: str) -> str:
    """The value of the first hidden field of that name."""
    # The page is read back already, so the value itself may hold quotes.
    found = re.search(rf'<input type="hidden" name="{name}" value="(.*?)">', page)
    assert found is not None, name
    return found[1]


def _stories(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        count: int = db.execute("SELECT count(*) FROM vault_entry").fetchone()[0]
        return count


# --- a whole restore -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "leaving"),
    [
        ("whole", "Quay lại Personal Vault"),
        ("damaged", "Cứ mở Personal Vault"),
        ("gone", "Bắt đầu mới"),
    ],
)
def test_choosing_preparing_agreeing_and_restored(
    computer: Computer, process_end: FakeProcessEnd, old: str, leaving: str
) -> None:
    if old == "damaged":
        computer.live.write_bytes(b"not a database " * 500)
    elif old == "gone":
        computer.live.unlink()

    page = computer.see()
    offered = re.findall(r'<input type="radio" name="name" value="([^"]+)"( checked)?>', page)
    newest = f"desktop-20261201-160100{computer.backup[-8:]}"  # made by the later sync
    assert offered == [(newest, " checked"), (computer.backup, "")]
    assert "desktop" in page
    assert "01/12/2026" in page
    assert "Khôi phục bản này" in page
    assert leaving in page

    asked = computer.start()
    assert "Khôi phục</button>" in asked
    assert "Không khôi phục</button>" in asked
    assert ("Máy này sẽ trở thành “desktop”" in asked) is (old != "whole")
    assert ("được cất sang file before-restore" in asked) is (old != "gone")
    assert leaving not in asked

    computer.post(ANSWER, job=_hidden(asked, "job"), answer="yes")
    waiting = computer.settle()
    assert '<a href="/admin/login/">' in waiting  # the app opens by itself
    assert process_end.ended.wait(10)
    assert process_end.codes == [11]
    assert process_end.after > REFRESH_SECONDS  # every open tab gets the waiting page first
    assert _stories(computer.live) == 2
    assert computer.see() == waiting  # until the process is gone


def test_a_restore_that_ended_says_so_while_something_keeps_the_app_from_opening(
    computer: Computer, process_end: FakeProcessEnd
) -> None:
    asked = computer.start()
    computer.post(ANSWER, job=_hidden(asked, "job"), answer="yes")
    wait_until(lambda: services.current_restore.current().state is JobState.DONE)
    with using_folder():
        for page in (computer.see(), computer.post(LEAVE)):
            assert services.SyncBusy.public_message in page
            assert "Đã khôi phục." in page
            assert "Đang chuẩn bị" not in page
            assert REFRESH in page
    assert process_end.codes == []
    assert '<a href="/admin/login/">' in computer.see()
    assert process_end.ended.wait(10)


def test_the_page_refreshes_itself_only_while_it_works(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    reached, go_on = threading.Event(), threading.Event()
    real = adapters.unseal

    def slow(data: bytes, secret: str) -> bytes:
        reached.set()
        assert go_on.wait(10)
        return real(data, secret)

    monkeypatch.setattr(adapters, "unseal", slow)
    assert 'http-equiv="refresh"' not in computer.see()
    working = computer.post(START, name=computer.backup)
    assert reached.wait(10)
    assert REFRESH in working
    assert PREPARING in working
    assert "<button" not in working
    assert computer.post(START, name=computer.backup) == working  # a second tab
    assert computer.post(LEAVE) == working  # refused meanwhile
    assert computer.post(FOLDER, folder=str(computer.google)) == working
    go_on.set()
    assert 'http-equiv="refresh"' not in computer.settle()


def test_no_leaves_the_data_as_it_was(computer: Computer, process_end: FakeProcessEnd) -> None:
    before = computer.live.read_bytes()
    asked = computer.start()
    page = computer.post(ANSWER, job=_hidden(asked, "job"), answer="no")
    assert "Khôi phục bản này" in page
    assert computer.live.read_bytes() == before
    assert not list(computer.data.glob("*before-restore*"))
    assert not list(computer.data.glob("pv-restore-*"))

    computer.post(LEAVE)
    assert process_end.ended.wait(10)
    assert process_end.codes == [11]
    assert computer.live.read_bytes() == before


def test_an_answer_that_is_not_for_this_question_changes_nothing(computer: Computer) -> None:
    asked = computer.start()
    job = _hidden(asked, "job")
    for values in ({"job": "another", "answer": "yes"}, {"job": job, "answer": "maybe"}, {}):
        again = computer.post(ANSWER, **values)
        assert _hidden(again, "job") == job
    assert services.current_restore.current().state is JobState.ASKING


def test_leaving_says_why_when_it_cannot(computer: Computer, process_end: FakeProcessEnd) -> None:
    with using_folder():
        assert services.SyncBusy.public_message in computer.post(LEAVE)
    assert process_end.codes == []


# --- why it is open, and what leaving means -----------------------------------------------------


def _damage_or_remove(path: Path, old: str) -> None:
    if old == "damaged":
        path.write_bytes(b"not a database " * 500)
    else:
        path.unlink()


@pytest.mark.parametrize(
    ("old", "reason", "explanation", "label"),
    [
        ("gone", NO_DATA_REASON, START_NEW, "Bắt đầu mới"),
        ("damaged", DAMAGED_REASON, OPEN_ANYWAY, "Cứ mở Personal Vault"),
    ],
)
def test_the_page_says_why_it_is_open_and_what_leaving_does(
    computer: Computer, old: str, reason: str, explanation: str, label: str
) -> None:
    _damage_or_remove(computer.live, old)
    page = computer.see()
    assert page.index(reason) < page.index("Khôi phục bản này") < page.index(explanation)
    assert page.index(explanation) < page.index(f'<button type="submit">{label}</button>')


@pytest.mark.parametrize(
    ("old", "reason", "explanation"),
    [("gone", NO_DATA_REASON, START_NEW), ("damaged", DAMAGED_REASON, OPEN_ANYWAY)],
)
def test_why_it_is_open_is_still_said_after_a_failed_try(
    computer: Computer, old: str, reason: str, explanation: str
) -> None:
    _damage_or_remove(computer.live, old)
    for path in (computer.google / "PV-Backup").iterdir():
        path.write_bytes(b"not a backup")
    failed = computer.start()
    assert services.current_restore.current().state is JobState.FAILED
    assert failed.index('role="alert"') < failed.index(reason) < failed.index(explanation)


def test_the_question_says_that_changes_are_left_behind_and_names_none(
    computer: Computer,
) -> None:
    make_fiction("Truyện chưa gửi CANARY-PRIVATE", nsfw=True)
    save_test_db(computer.live)  # in the old database only
    asked = computer.start()  # `see` refuses a page that holds the canary
    assert "Trên máy này có thay đổi chưa đồng bộ và không có trong bản sao lưu này" in asked


def test_a_whole_database_has_no_reason_and_no_explanation(computer: Computer) -> None:
    page = computer.see()
    assert "Quay lại Personal Vault" in page
    for text in (NO_DATA_REASON, DAMAGED_REASON, START_NEW, OPEN_ANYWAY):
        assert text not in page


def test_the_address_a_waiting_page_asks_for_is_404_while_the_server_ends(
    computer: Computer, process_end: FakeProcessEnd
) -> None:
    response = computer.client.get("/admin/login/")
    assert (response.status_code, response["Location"]) == (302, PAGE)
    assert "no-store" in response["Cache-Control"]
    assert computer.client.post("/admin/login/").status_code == 405

    computer.post(LEAVE)

    assert services.current_restore.current().state is JobState.LEAVING
    ending = computer.client.get("/admin/login/")
    assert ending.status_code == 404
    assert "no-store" in ending["Cache-Control"]
    assert process_end.ended.wait(10)


# --- what stands in the way --------------------------------------------------------------------


def test_missing_own_bundles_are_named_and_can_be_given_up(computer: Computer) -> None:
    (computer.google / "PV-Sync" / "desktop-000001.age").unlink()
    failed = computer.start()
    assert "gói đồng bộ của máy này: 000001." in failed
    again, give_up = failed.index("Thử lại</button>"), failed.index("Bỏ hẳn các gói này và khôi")
    assert again < give_up
    assert "kể cả gói vẫn đọc được" in failed

    assert "000001" in computer.start()  # "Thử lại"
    failed = computer.see()
    computer.post(START, give_up=_hidden(failed, "give_up"))
    asked = computer.settle()
    assert "Bỏ hẳn gói 000001 của máy này." in asked
    computer.post(ANSWER, job=_hidden(asked, "job"), answer="yes")
    computer.settle()
    assert _stories(computer.live) == 1


@pytest.fixture
def lost_folder(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The kept folder is gone and nothing is found; the files are somewhere else."""
    other = computer.google.with_name("Other")
    copytree(computer.google, other)
    write_sync_folder(computer.data, computer.google.with_name("Gone"))
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
    return other


@pytest.mark.parametrize("has_database", [True, False])
def test_a_folder_can_be_named_when_none_can_be_read(
    computer: Computer, lost_folder: Path, has_database: bool
) -> None:
    if not has_database:
        computer.live.unlink()
    page = computer.see()
    assert "Không đọc được thư mục đồng bộ." in page
    assert "Thử lại" in page
    assert 'name="folder"' in page
    assert "Khôi phục bản này" not in page

    refused = computer.post(FOLDER, folder="PersonalVault")
    assert services.NotFullPath.public_message in refused
    assert 'value="PersonalVault"' in refused  # to correct it
    assert services.EmptyFolderPath.public_message in computer.post(FOLDER)

    page = computer.post(FOLDER, folder=f'"{lost_folder}"')  # as Explorer copies it
    assert computer.backup in page
    asked = computer.start(folder=_hidden(page, "folder"))
    assert "Không khôi phục</button>" in asked
    assert read_sync_folder(computer.data) == lost_folder


def test_a_failure_after_the_named_folder_was_kept_can_be_tried_again(
    computer: Computer, lost_folder: Path
) -> None:
    (lost_folder / "PV-Sync" / "desktop-000001.age").unlink()
    page = computer.post(FOLDER, folder=str(lost_folder))
    failed = computer.start(folder=_hidden(page, "folder"))
    assert "000001" in failed
    assert "Khôi phục bản này" in failed  # the list comes from the folder now kept
    computer.post(START, give_up=_hidden(failed, "give_up"))
    assert "Bỏ hẳn gói 000001" in computer.settle()


def test_no_backup_found_offers_the_folder_field(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer.live.unlink()
    (computer.data / "sync-folder.txt").unlink()
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
    page = computer.see()
    assert "Chưa thấy thư mục Google Drive có bản sao lưu." in page
    assert 'name="folder"' in page
    assert "Bắt đầu mới" in page


def test_a_machine_whose_folder_holds_no_backup_is_told(computer: Computer) -> None:
    for path in (computer.google / "PV-Backup").iterdir():
        path.unlink()
    page = computer.see()
    assert "Chưa thấy bản sao lưu nào của máy này trong thư mục đồng bộ." in page
    assert "Thử lại" in page
    assert "Khôi phục bản này" not in page


# --- who may ask ---------------------------------------------------------------------------------


def test_the_usual_addresses_lead_to_the_page_and_every_other_one_is_404(
    computer: Computer,
) -> None:
    for address in ("/", "/admin/", "/admin/login/"):
        response = computer.client.get(address)
        assert (response.status_code, response["Location"]) == (302, PAGE)
        assert "no-store" in response["Cache-Control"]
    for address in ("/api/fiction", "/privacy/unlock/", "/khoi-phuc", "/x/"):
        assert computer.client.get(address).status_code == 404


def test_the_server_has_these_addresses_and_no_other() -> None:
    """Nobody logs in here: a new address needs a look at what it gives away."""
    patterns = get_resolver("config.restore_urls").url_patterns
    assert [(str(found.pattern), found.callback) for found in patterns] == [
        ("", views.home),
        ("admin/", views.home),
        ("admin/login/", views.app_address),
        ("khoi-phuc/", views.show),
        ("khoi-phuc/start/", views.start),
        ("khoi-phuc/answer/", views.answer),
        ("khoi-phuc/leave/", views.leave),
        ("khoi-phuc/folder/", views.look_folder),
    ]


def test_the_page_reads_without_django_ever_opening_a_database(
    computer: Computer, django_db_blocker: DjangoDbBlocker
) -> None:
    with django_db_blocker.block():
        assert computer.backup in computer.see()


def test_a_form_of_another_site_is_refused(computer: Computer, process_end: FakeProcessEnd) -> None:
    strict = Client(enforce_csrf_checks=True)
    for address in (START, ANSWER, LEAVE, FOLDER):
        assert strict.post(address, {"name": computer.backup}).status_code == 403
        assert strict.get(address).status_code == 405
    assert services.current_restore.current().state is JobState.CHOOSING
    assert process_end.codes == []


def test_a_foreign_host_is_refused(computer: Computer) -> None:
    ask: list[Callable[[], int]] = [
        lambda: computer.client.get(PAGE, headers={"host": "evil.example"}).status_code,
        lambda: computer.client.get("/", headers={"host": "evil.example"}).status_code,
    ]
    assert [one() for one in ask] == [400, 400]
