"""The page "Kiểm tra ảnh" and its three API addresses (docs/modules/small-gaps.md →
4. Pictures, API, Texts, Privacy)."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.staticfiles import finders
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, services
from apps.media.models import ContentType, Media
from apps.media.services import check, check_run
from apps.media.services.check import Step
from apps.media.services.check_run import RunState
from apps.media.tests.factories import T0, picture_bytes, upload
from apps.sync import services as sync
from apps.sync.models import Machine
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, assert_pin_page, make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
LIST = "/admin/media/media/"
PAGE = f"{LIST}check/"
START = f"{PAGE}start/"
REPAIR = f"{PAGE}repair/"
API = "/api/media/check"
SECTION = "/api/nsfw/media/check"
CHECK_BUTTON, REPAIR_BUTTON = "Kiểm tra kỹ", "Sửa những ảnh sửa được"
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _two_days_later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(T0 + timedelta(days=2)))


@pytest.fixture
def here(drive: Path, settings: Any) -> Path:
    return Path(settings.DATA_DIR) / "media"


@pytest.fixture
def owner(drive: Path) -> Client:
    return make_owner_client()


def _add(
    name: str = "Truyện A", *, color: str = "red", nsfw: bool = False, now: datetime = T0
) -> Media:
    [row] = services.add_media(
        make_fiction(name, nsfw=nsfw).pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color=color))],
        now=now,
    )
    return row


def _hidden() -> Media:
    return _add("Truyện CANARY-PRIVATE", color="blue", nsfw=True)


def _text(client: Client, path: str = PAGE) -> str:
    """What the page's own part says, as one line."""
    response = client.get(path)
    assert response.status_code == 200
    html = response.content.decode()
    [part] = re.findall(r'<div id="media-check".*<!-- media-check -->', html, re.DOTALL)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", part)).split())


def _running(state: RunState = RunState.CHECKING, *, checked: int = 340, total: int = 1200) -> None:
    check_run._run = check_run.Run(state=state, checked=checked, total=total)


# --- the page ---------------------------------------------------------------------------------


def test_walkthrough_9_a_file_gone_from_drive_shows_and_is_back_after_repair(
    owner: Client, drive: Path, inline: Any
) -> None:
    rows = [_add(f"Truyện {color}", color=color) for color in ("red", "blue", "green")]
    gone = drive / services.original_path(rows[1])
    sealed = gone.read_bytes()
    gone.unlink()
    assert f'href="{PAGE}"' in owner.get(LIST).content.decode()
    text = _text(owner)
    assert "3 ảnh. 1 ảnh thiếu trên Google Drive, máy này còn giữ." in text
    assert (
        "Truyện blue (Truyện) Ảnh gốc Thiếu trên Google Drive, máy này còn giữ "
        "“Sửa” chép lại lên Google Drive"
    ) in text
    assert REPAIR_BUTTON in text
    with inline():
        response = owner.post(REPAIR, {"pv_mode": "PUBLIC"})
    assert (response.status_code, response["Location"]) == (302, PAGE)
    assert gone.read_bytes() == sealed
    text = _text(owner)
    assert "Đã sửa 1 ảnh." in text
    assert "3 ảnh, không thấy ảnh nào thiếu hay hỏng." in text
    assert REPAIR_BUTTON not in text


def test_each_state_is_told_with_what_to_do(owner: Client, drive: Path, here: Path) -> None:
    def put(home: Path, row: Media, data: bytes | None) -> None:
        path = home / services.small_path(row)
        path.unlink() if data is None else path.write_bytes(data)

    names = ("Lost", "Gone there", "Bad there", "Bad here", "Not here")
    lost, gone_there, bad_there, bad_here, not_here = (
        _add(name, color=color)
        for name, color in zip(names, ("red", "blue", "green", "yellow", "purple"), strict=True)
    )
    new = _add("New", color="orange", now=T0 + timedelta(days=2))
    for home in (here, drive):
        put(home, lost, None)
        put(home, new, None)
    put(drive, gone_there, None)
    put(drive, bad_there, b"")
    put(here, bad_here, b"")
    put(here, not_here, None)
    text = _text(owner)
    assert (
        "6 ảnh. 1 ảnh không có bản nào tốt ở máy này và Google Drive. "
        "1 ảnh thiếu trên Google Drive, máy này còn giữ. "
        "1 ảnh hỏng trên Google Drive, máy này còn giữ. "
        "1 ảnh hỏng trên máy này, Google Drive còn. "
        "1 ảnh chưa có trên máy này, Google Drive còn. "
        "1 ảnh mới, có thể Google Drive chưa tải xong."
    ) in text
    lines = (
        "Lost (Truyện) Ảnh nhỏ Không có bản nào tốt ở máy này và Google Drive "
        "Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. Không còn ở đâu nữa thì xóa ảnh này, "
        "xóa hẳn nó trong Thùng rác, rồi thêm lại.",
        "Bad there (Truyện) Ảnh nhỏ Hỏng trên Google Drive, máy này còn giữ "
        "“Sửa” chép lại lên Google Drive",
        "Gone there (Truyện) Ảnh nhỏ Thiếu trên Google Drive, máy này còn giữ "
        "“Sửa” chép lại lên Google Drive",
        "Bad here (Truyện) Ảnh nhỏ Hỏng trên máy này, Google Drive còn “Sửa” tải lại về máy này",
        "Not here (Truyện) Ảnh nhỏ Chưa có trên máy này, Google Drive còn “Sửa” tải lại về máy này",
        "New (Truyện) Ảnh nhỏ Ảnh mới, có thể Google Drive chưa tải xong. "
        "Chờ một lát rồi mở lại trang này.",
    )
    places = [text.index(line) for line in lines]
    assert places == sorted(places)
    assert "xóa ảnh này" not in text[places[-1] :]  # a new picture: never the advice to delete


def test_a_picture_in_the_trash_is_marked_and_not_linked(owner: Client, drive: Path) -> None:
    live, trashed = _add("Truyện A"), _add("Truyện B", color="blue")
    services.trash_media(trashed.pk, mode=PRIVATE, now=T0)
    for row in (live, trashed):
        (drive / services.original_path(row)).unlink()
    assert "Truyện B (Truyện) (trong thùng rác) Ảnh gốc" in _text(owner)
    html = owner.get(PAGE).content.decode()
    assert f'href="{LIST}{live.pk}/change/"' in html
    assert str(trashed.pk) not in html


@pytest.mark.parametrize("gone", ["picture", "entry"])
def test_a_lost_picture_in_the_trash_has_its_own_advice(
    owner: Client, drive: Path, here: Path, gone: str
) -> None:
    row = _add()
    if gone == "picture":
        services.trash_media(row.pk, mode=PRIVATE, now=T0)
    else:
        vault.trash_entry(row.entry_id, mode=PRIVATE, now=T0)
    for home in (here, drive):
        (home / services.original_path(row)).unlink()
    text = _text(owner)
    assert (
        "Truyện A (Truyện) (trong thùng rác) Ảnh gốc "
        "Không có bản nào tốt ở máy này và Google Drive "
        "Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. "
        "Không còn ở đâu nữa thì xóa hẳn ảnh này trong Thùng rác rồi thêm lại."
    ) in text
    assert "xóa ảnh này" not in text


def test_files_that_no_key_could_open_are_not_called_fine(
    owner: Client, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _add()
    (drive / services.original_path(row)).write_bytes(b"synthetic damage")

    def no_store(sealed: bytes) -> bytes:
        raise sync.KeyStoreUnreadable

    monkeypatch.setattr(sync, "open_secret", no_store)
    text = _text(owner)
    assert sync.KeyStoreUnreadable.public_message in text
    assert "1 ảnh." in text
    assert "không thấy ảnh nào" not in text
    assert REPAIR_BUTTON not in text


def test_nothing_wrong_and_no_picture_at_all(owner: Client) -> None:
    assert "Chưa có ảnh nào." in _text(owner)
    _add()
    text = _text(owner)
    assert "1 ảnh, không thấy ảnh nào thiếu hay hỏng." in text
    assert CHECK_BUTTON in text
    assert REPAIR_BUTTON not in text


def test_only_lost_pictures_offer_no_repair(owner: Client, drive: Path, here: Path) -> None:
    row = _add()
    for home in (here, drive):
        (home / services.original_path(row)).unlink()
    assert REPAIR_BUTTON not in _text(owner)


def test_the_first_200_lines_stand_and_the_rest_is_counted(owner: Client) -> None:
    entry = make_fiction("Truyện A")
    Media.objects.bulk_create(
        Media(entry_id=entry.pk, sha256=f"{number:064x}", content_type=ContentType.PNG,
              size=1, width=1, height=1, created_at=T0)
        for number in range(100)
    )  # fmt: skip
    text = _text(owner)
    assert text.count("Truyện A (Truyện)") == 200
    assert "dòng nữa" not in text
    _add("Truyện B")
    extra = Media.objects.exclude(entry=entry).get()
    (Path(adapters.media_folder().path) / services.original_path(extra)).unlink()
    text = _text(owner)
    assert text.count("Ảnh gốc") + text.count("Ảnh nhỏ") == 200
    assert "Còn 1 dòng nữa." in text
    data = owner.get(API).json()
    assert len(data["lines"]) == 200
    assert data["more"] == 1


@pytest.mark.parametrize("why", ["not on", "none chosen"])
def test_without_the_folder_the_page_says_why_and_offers_no_repair(
    owner: Client, here: Path, settings: Any, why: str
) -> None:
    fine, missing = _add("Truyện A"), _add("Truyện B", color="blue")
    if why == "not on":
        Machine.objects.all().delete()
        message = sync.NotSetUp.public_message
    else:
        settings.SYNC_DIR = None
        message = sync.NoSyncFolder.public_message
    text = _text(owner)
    assert message in text
    assert "2 ảnh, đã giữ đủ trên máy này." in text
    (here / services.original_path(missing)).unlink()
    text = _text(owner)
    assert "2 ảnh. 1 ảnh chưa có trên máy này." in text
    assert "Truyện B (Truyện) Ảnh gốc Chưa có trên máy này" in text
    assert "Google Drive còn" not in text
    assert "Thiếu" not in text
    assert REPAIR_BUTTON not in text
    assert str(fine.pk) not in owner.get(PAGE).content.decode()
    refused = owner.post(REPAIR, {"pv_mode": "PUBLIC"}, follow=True).content.decode()
    assert message in unescape(refused)


def test_opening_the_page_starts_nothing(owner: Client, inline: Any) -> None:
    _add()
    with inline() as started:
        for path in (PAGE, API):
            assert owner.get(path).status_code == 200
        for path in (START, REPAIR):
            assert owner.get(path).status_code == 405
        assert owner.post(PAGE).status_code == 405
    assert started == []


def test_the_thorough_check_from_the_page(owner: Client, here: Path, inline: Any) -> None:
    row = _add()
    path = here / services.original_path(row)
    path.write_bytes(bytes(path.stat().st_size))  # the same size: only opening it tells
    assert "không thấy ảnh nào thiếu hay hỏng" in _text(owner)
    with inline():
        assert owner.post(START, {"pv_mode": "PUBLIC"}).status_code == 302
    text = _text(owner)
    assert "Đã kiểm tra kỹ xong." in text
    assert "1 ảnh hỏng trên máy này, Google Drive còn." in text


@pytest.mark.parametrize(
    ("state", "with_pin", "without"),
    [
        (RunState.CHECKING, "Đang kiểm tra: 340 trên 1.200 ảnh.", "Đang kiểm tra…"),
        (RunState.REPAIRING, "Đang sửa: 340 trên 1.200 ảnh.", "Đang sửa…"),
    ],
)
def test_the_page_of_a_running_work_has_a_number_only_with_the_pin(
    owner: Client, drive: Path, state: RunState, with_pin: str, without: str
) -> None:
    (drive / services.original_path(_add())).unlink()
    _running(state)
    text = _text(owner)
    assert without in text
    for number in ("340", "1.200", "1200"):
        assert number not in text
    assert "340 trên" not in owner.get(PAGE).content.decode()
    assert f'data-check-address="{API}"' in owner.get(PAGE).content.decode()
    for button in (CHECK_BUTTON, REPAIR_BUTTON):
        assert button not in text
    for path in (START, REPAIR):
        again = owner.post(path, {"pv_mode": "PUBLIC"}, follow=True).content.decode()
        assert "Đang kiểm tra rồi. Chờ xong rồi bấm lại." in again
    unlock(owner)
    assert with_pin in _text(owner)
    assert f'data-check-address="{SECTION}"' in owner.get(PAGE).content.decode()


def test_work_that_ends_during_the_look_is_told_by_the_next_question(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lines from before the end never stand beside "xong": the page would ask no more."""
    _add()
    _running()
    look = services.quick_look

    def ending(**mode: Any) -> services.Look:
        found = look(**mode)
        check_run._run = check_run.Run(state=RunState.DONE)
        return found

    monkeypatch.setattr(services, "quick_look", ending)
    assert "Đang kiểm tra…" in _text(owner)
    assert "Đang kiểm tra" not in _text(owner)


def test_the_script_never_swaps_in_a_page_of_the_other_mode(owner: Client) -> None:
    """A page made without the PIN has no idle guard: the names of NSFW entries, put into it
    while the PIN is open in another tab, would stay there after "Đóng NSFW"."""
    path = finders.find("media/check.js")
    assert isinstance(path, str)
    script = Path(path).read_text(encoding="utf-8")
    html = owner.get(PAGE).content.decode()
    assert re.search(r'<script src="[^"]*media/check\.js" defer></script>', html)
    show_again = script[script.index("async function showAgain") :]
    before_the_swap = show_again[: show_again.index("part.replaceWith(")]
    for name in ("mode", "checkAddress"):
        assert f"updated.dataset.{name} !== part.dataset.{name}" in before_the_swap
    assert "window.location.reload();\n      return;" in before_the_swap
    assert ".innerHTML" not in script
    assert '<div id="media-check" data-mode="PUBLIC"' in html
    unlock(owner)
    assert '<div id="media-check" data-mode="PRIVATE"' in owner.get(PAGE).content.decode()


def test_the_page_needs_the_right_to_change_pictures(owner: Client, inline: Any) -> None:
    account = get_user_model().objects.get()  # the app has one account only
    account.is_superuser = False
    account.save()
    account.user_permissions.add(Permission.objects.get(codename="view_media"))
    with inline() as started:
        assert owner.get(PAGE).status_code == 403
        for path in (START, REPAIR):
            assert owner.post(path, {"pv_mode": "PUBLIC"}).status_code == 403
    assert started == []
    assert f'href="{PAGE}"' not in owner.get(LIST).content.decode()


# --- the two modes ------------------------------------------------------------------------------


def test_without_the_pin_the_page_and_the_api_say_nothing_of_nsfw(
    owner: Client, drive: Path
) -> None:
    _add()
    before = _text(owner), owner.get(API).json()
    hidden = _hidden()
    (drive / services.original_path(hidden)).unlink()
    assert (_text(owner), owner.get(API).json()) == before
    unlock(owner)
    assert owner.get(API).json() == before[1]  # the normal address, with the PIN too
    assert "2 ảnh. 1 ảnh thiếu trên Google Drive" in _text(owner)
    assert "Truyện CANARY-PRIVATE" in _text(owner)


@pytest.mark.parametrize("end", ["mended", "an error", "the folder went"])
def test_a_repair_with_the_pin_looks_like_a_thorough_check_without_it(
    owner: Client, drive: Path, monkeypatch: pytest.MonkeyPatch, inline: Any, end: str
) -> None:
    """ "Đang sửa…" beside "không thấy ảnh nào thiếu hay hỏng" would tell of hidden pictures."""
    _add()
    (drive / services.original_path(_hidden())).unlink()
    begun: list[Any] = []
    monkeypatch.setattr(check_run, "_spawn", lambda run, steps: begun.append((run, steps)))

    def told() -> list[Any]:
        html = owner.get(PAGE).content.decode()
        [part] = re.findall(r'<div id="media-check"[^>]*>', html)
        progress = services.check_progress(mode=PrivacyMode.PUBLIC)
        return [progress, part, _text(owner), owner.get(API).json()]

    def during_and_after(start: Callable[[], None]) -> list[Any]:
        with inline():
            start()
        during = told()
        check_run.work(*begun.pop())
        return [during, told()]

    checked = during_and_after(services.start_check)
    assert "Đang kiểm tra…" in checked[0][2]
    assert "Đã kiểm tra kỹ xong." in checked[1][2]

    if end != "mended":

        def fail(self: adapters.MediaFolder, rel: str, data: bytes) -> None:
            raise RuntimeError if end == "an error" else sync.SyncFolderFailed

        monkeypatch.setattr(adapters.MediaFolder, "write_new", fail)
    assert during_and_after(lambda: services.start_repair(mode=PRIVATE)) == checked
    expected = RunState.DONE if end == "mended" else RunState.STOPPED
    assert services.check_progress(mode=PRIVATE).state is expected


def test_the_section_answers_with_nsfw_pictures_only(owner: Client, drive: Path) -> None:
    normal, hidden = _add(), _hidden()
    for row in (normal, hidden):
        (drive / services.small_path(row)).unlink()
    unlock(owner)
    [line] = owner.get(SECTION).json()["lines"]
    assert line == {
        "id": str(hidden.pk),
        "entry_id": str(hidden.entry_id),
        "home": "drive",
        "file": "small",
        "state": "missing_on_drive",
    }
    assert owner.get(SECTION).json()["counts"]["pictures"] == 1
    [line] = owner.get(API).json()["lines"]
    assert line["id"] == str(normal.pk)


@pytest.mark.parametrize("section", [False, True])
def test_a_repair_through_the_api_mends_what_its_address_shows(
    owner: Client, drive: Path, inline: Any, section: bool
) -> None:
    normal, hidden = _add(), _hidden()
    for row in (normal, hidden):
        (drive / services.original_path(row)).unlink()
    unlock(owner)
    with inline():
        address = "/api/nsfw/media/repair" if section else "/api/media/repair"
        assert owner.post(address).status_code == 202
    assert (drive / services.original_path(hidden)).exists() is section
    assert (drive / services.original_path(normal)).exists() is not section


def test_a_page_made_without_the_pin_mends_as_it_was_shown(
    owner: Client, drive: Path, inline: Any
) -> None:
    hidden = _hidden()
    (drive / services.original_path(hidden)).unlink()
    unlock(owner)
    with inline():
        owner.post(REPAIR, {"pv_mode": "PUBLIC"})
    assert not (drive / services.original_path(hidden)).exists()
    with inline():
        owner.post(REPAIR, {"pv_mode": "PRIVATE"})
    assert (drive / services.original_path(hidden)).exists()


@pytest.mark.parametrize("path", [START, REPAIR])
def test_a_page_made_with_the_pin_does_nothing_once_it_ended(
    owner: Client, inline: Any, path: str
) -> None:
    with inline() as started:
        assert_pin_page(owner.post(path, {"pv_mode": "PRIVATE"}), back_to=PAGE)
    assert started == []


def test_the_pin_ends_while_the_work_runs(
    owner: Client, drive: Path, pin_ends: Callable[[Client], None]
) -> None:
    hidden = _hidden()
    (drive / services.original_path(hidden)).unlink()
    unlock(owner)
    _running()
    assert "340 trên 1.200" in _text(owner)
    pin_ends(owner)
    assert_pin_page(owner.get(PAGE), back_to=PAGE)
    html = owner.get(PAGE).content.decode()
    assert "Đang kiểm tra…" in html
    for secret in ("340 trên", "CANARY", str(hidden.pk)):
        assert secret not in html
    assert "340" not in _text(owner)
    assert owner.get(SECTION).status_code == 403


# --- the API -----------------------------------------------------------------------------------


def test_the_api_gives_the_look_and_the_state_of_the_work(
    owner: Client, drive: Path, here: Path
) -> None:
    row = _add()
    (drive / services.original_path(row)).unlink()
    (here / services.small_path(row)).unlink()
    data = owner.get(API).json()
    assert data == {
        "state": "idle",
        "checked": None,
        "total": None,
        "message": "",
        "problem": "",
        "counts": {
            "pictures": 1, "no_good_copy": 0, "missing_on_drive": 1, "damaged_on_drive": 0,
            "damaged_here": 0, "missing_here": 1, "still_coming": 0,
        },
        "lines": [
            {"id": str(row.pk), "entry_id": str(row.entry_id), "home": "drive",
             "file": "original", "state": "missing_on_drive"},
            {"id": str(row.pk), "entry_id": str(row.entry_id), "home": "here",
             "file": "small", "state": "missing_here"},
        ],
        "more": 0,
    }  # fmt: skip


@pytest.mark.parametrize("state", [RunState.CHECKING, RunState.REPAIRING])
def test_the_api_looks_at_no_file_while_a_work_runs(
    owner: Client, drive: Path, monkeypatch: pytest.MonkeyPatch, state: RunState
) -> None:
    """It is asked every two seconds: only the progress then, no folder listed, no row read."""
    (drive / services.original_path(_add())).unlink()
    _running(state)

    def look(**mode: Any) -> None:
        raise AssertionError("a poll looked at the files")

    monkeypatch.setattr(services, "quick_look", look)
    waiting: dict[str, Any] = {
        "state": state.value, "checked": None, "total": None, "message": "", "problem": "",
        "counts": None, "lines": [], "more": 0,
    }  # fmt: skip
    assert owner.get(API).json() == waiting
    unlock(owner)
    assert owner.get(API).json() == waiting
    assert owner.get(SECTION).json() == {**waiting, "checked": 340, "total": 1200}


def test_the_api_starts_the_check_and_refuses_a_second_one(
    owner: Client, monkeypatch: pytest.MonkeyPatch, inline: Any
) -> None:
    row = _add()
    with inline():
        response = owner.post(API)
        assert (response.status_code, response.content) == (202, b"")
    assert owner.get(API).json()["state"] == "done"
    assert str(row.pk) not in owner.get(API).content.decode()
    _running()
    for path in (API, "/api/media/repair"):
        response = owner.post(path)
        assert response.status_code == 409
        assert response.json() == {"detail": "Đang kiểm tra rồi. Chờ xong rồi bấm lại."}


def test_the_api_without_a_folder_says_so(owner: Client, settings: Any) -> None:
    _add()
    settings.SYNC_DIR = None
    assert owner.get(API).json()["problem"] == sync.NoSyncFolder.public_message
    response = owner.post("/api/media/repair")
    assert (response.status_code, response.json()["detail"]) == (
        400,
        sync.NoSyncFolder.public_message,
    )


def test_check_is_no_picture_id(owner: Client) -> None:
    assert owner.get(API).status_code == 200
    assert owner.patch(API, {}, content_type="application/json").status_code == 405
    assert owner.delete(API).status_code == 405


def test_the_look_of_a_poll_runs_beside_the_worker(
    owner: Client, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state asked for while the work goes on is the one of that moment."""
    _add()
    _add(color="blue")
    unlock(owner)
    seen: list[tuple[int, int]] = []

    def watched(steps: Any) -> Any:
        step: Step
        for step in steps:
            yield step
            data = owner.get(SECTION).json()
            seen.append((data["checked"], data["total"]))

    monkeypatch.setattr(check_run, "_spawn", lambda run, steps: check_run.work(run, watched(steps)))
    check_run._begin(RunState.CHECKING, check.check_all())
    assert seen == [(1, 2), (2, 2)]
