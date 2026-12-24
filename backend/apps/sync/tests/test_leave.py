"""Ending the process so that `scripts/start.cmd` runs the other server, and the button that does
it from the app (docs/modules/sync.md → Restore from the app (S8))."""

from __future__ import annotations

import html
import threading
from pathlib import Path

import pytest
from django.test import Client

from apps.sync import adapters, services
from apps.sync.services.lock import changing_folder, using_folder
from apps.sync.tests.fakes import FakeKeys, FakeProcessEnd
from tests.helpers import make_owner_client

SYNC_PAGE = "/admin/sync/machine/"
CONFIRM = f"{SYNC_PAGE}restore/"
QUESTION = (
    "Personal Vault sẽ đóng lại và mở trang khôi phục. Chưa có gì thay đổi cho tới khi bạn chọn "
    "một bản sao lưu và đồng ý. Khôi phục lấy lại bản sao lưu cộng với mọi thứ đã đồng bộ; thay "
    "đổi chưa đồng bộ sẽ không có trong đó, nên hãy bấm “Đồng bộ ngay” trước nếu muốn giữ."
)
BROKEN = (
    "Personal Vault đã chạy nhưng báo lỗi. Đóng cửa sổ Personal Vault rồi mở lại; nếu dữ liệu bị "
    "hỏng, trang khôi phục sẽ mở."
)


class SlowEnd(FakeProcessEnd):
    """Waits for the test, and notes whether the folder could be used meanwhile."""

    def __init__(self) -> None:
        super().__init__()
        self.go_on = threading.Event()
        self.was_folder_held = False

    def end(self, code: int, *, after: float) -> None:
        assert after > 0  # the answer must reach the browser first
        try:
            with changing_folder():
                pass
        except services.SyncBusy:
            self.was_folder_held = True
        assert self.go_on.wait(10)
        super().end(code, after=after)


@pytest.fixture
def slow_end(monkeypatch: pytest.MonkeyPatch) -> SlowEnd:
    slow = SlowEnd()
    monkeypatch.setattr(adapters, "process_end", slow)
    return slow


def test_leaving_ends_the_process_once_while_it_holds_the_folder(slow_end: SlowEnd) -> None:
    services.leave_for(services.ExitCode.OPEN_RESTORE)
    services.leave_for(services.ExitCode.OPEN_RESTORE)  # a second click
    slow_end.go_on.set()
    assert slow_end.ended.wait(10)
    assert slow_end.codes == [10]
    assert slow_end.was_folder_held


def test_leaving_is_refused_at_once_while_the_folder_is_used(process_end: FakeProcessEnd) -> None:
    with using_folder(), pytest.raises(services.SyncBusy):
        services.leave_for(services.ExitCode.OPEN_RESTORE)
    assert process_end.codes == []
    with changing_folder():
        pass  # nothing holds it


# --- the button in the app ---------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("is_on", [False, True])
def test_the_sync_page_leads_to_a_question_that_changes_nothing(
    process_end: FakeProcessEnd, keys: FakeKeys, drive: Path, is_on: bool
) -> None:
    if is_on:
        services.set_machine_name("desktop")
    owner = make_owner_client()
    page = html.unescape(owner.get(SYNC_PAGE).content.decode())
    assert f'<a href="{CONFIRM}">Khôi phục từ bản sao lưu</a>' in page
    question = owner.get(CONFIRM)
    assert QUESTION in html.unescape(question.content.decode())
    assert process_end.codes == []


@pytest.mark.django_db
def test_agreeing_ends_the_app_and_waits_for_the_restore_page(process_end: FakeProcessEnd) -> None:
    answer = make_owner_client().post(CONFIRM)
    assert answer.status_code == 200
    assert "no-store" in answer["Cache-Control"]
    page = answer.content.decode()
    script = page.split("<script>", 1)[1]
    assert 'const address = "/khoi\\u002Dphuc/";' in script  # as `escapejs` writes the hyphen
    assert "fetch(address" in script
    # To what was really answered: asked again, a server that is ending may give a 404.
    assert script.index("answer.status === 200") < script.index("location.replace(answer.url)")
    assert "location.replace(address)" not in script
    assert '<a href="/khoi-phuc/">' in page  # without a script
    # The other server may never open.
    assert "Nếu vẫn không mở được, xem thông báo trong cửa sổ Personal Vault." in page
    assert process_end.ended.wait(10)
    assert process_end.codes == [10]


@pytest.mark.django_db
def test_the_waiting_page_says_when_the_app_answers_with_an_error(
    process_end: FakeProcessEnd,
) -> None:
    page = make_owner_client().post(CONFIRM).content.decode()
    assert f'<p id="broken" class="notice" role="alert" hidden>{BROKEN}</p>' in html.unescape(page)
    script = page.split("<script>", 1)[1]
    failed = script.index("answer.status >= 500")
    shown = script.index('document.getElementById("broken").hidden = false;')
    # Shown, and no further question: `return` leaves before the next one is scheduled.
    assert failed < shown < script.index("return;", shown) < script.rindex("setTimeout(look")
    assert process_end.ended.wait(10)


@pytest.mark.django_db
def test_the_button_says_why_while_the_folder_is_used(process_end: FakeProcessEnd) -> None:
    owner = make_owner_client()
    with using_folder():
        page = owner.post(CONFIRM).content.decode()
    assert services.SyncBusy.public_message in page
    assert QUESTION in html.unescape(page)  # the button is still there
    assert process_end.codes == []


@pytest.mark.django_db
def test_the_button_needs_the_owner_and_a_token(process_end: FakeProcessEnd) -> None:
    for answer in (Client().get(CONFIRM), Client().post(CONFIRM)):
        assert answer.status_code == 302
        assert answer["Location"].startswith("/admin/login/")
    owner = make_owner_client()
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = owner.cookies
    assert strict.post(CONFIRM).status_code == 403
    assert process_end.codes == []
