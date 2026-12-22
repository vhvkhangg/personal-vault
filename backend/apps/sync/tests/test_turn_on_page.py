"""Turning sync on, renaming and changing the folder from admin → Đồng bộ → Máy này
(docs/modules/sync.md → Turning on from the page (S5b))."""

from __future__ import annotations

import html
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.template.response import TemplateResponse
from django.test import Client, RequestFactory
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, selectors, services
from apps.sync import keys as sync_keys
from apps.sync.admin import MachineAdmin
from apps.sync.models import Machine
from apps.sync.tests.fakes import FakeDriveFinder, FakeKeys, files_under, make_unreadable
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from shared.sync_folder import SYNC_FOLDER_FILENAME, read_sync_folder
from tests.helpers import make_owner_client, unlock

PAGE = "/admin/sync/machine/"
TURN_ON, LOOK, RENAME, FOLDER = (
    f"{PAGE}{name}/" for name in ("turn-on", "look-folder", "rename", "folder")
)
KEY = "pv1-20261222083000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
OTHER_KEY = "pv1-20261222083500-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
FIRST_TEXT = "Đây là máy đầu tiên: app sẽ tạo thư mục và chìa khóa."
NO_DRIVE = (
    "Chưa thấy Google Drive for desktop trên máy này. Cài và đăng nhập Google Drive rồi bấm "
    "“Tìm lại”, hoặc dán đường dẫn một thư mục khác."
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _text(response: Any) -> str:
    """What the page says, with `&quot;` and the like read back."""
    return html.unescape(response.content.decode())


def _chosen(page: str) -> list[str]:
    """The values of the ticked radio buttons."""
    return [
        tag.split('value="', 1)[1].split('"', 1)[0]
        for tag in page.split("<input")
        if 'type="radio"' in tag.split(">", 1)[0] and "checked" in tag.split(">", 1)[0]
    ]


def _write_key(base: Path, key: str = KEY) -> None:
    base.mkdir(parents=True, exist_ok=True)
    adapters.write_key_file(base, sync_keys.key_file_name(key), sync_keys.key_file_text(key))


def _write_identity(base: Path, name: str, *, secret: str = KEY) -> Path:
    path = base / adapters.FOLDER_NAME / bundle.machine_file_name(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bundle.make_machine_file(machine=name, machine_id=uuid4(), secret=secret))
    return path


# --- before sync is on -----------------------------------------------------------------------


def test_the_first_machine_turns_on_with_one_button(
    owner: Client, keys: FakeKeys, google: Path, settings: Settings
) -> None:
    response = owner.get(PAGE)
    page = _text(response)
    proposed = response.context["turn_on_form"].initial["name"]
    assert proposed.startswith("desktop-")
    assert _chosen(page) == [str(google)]
    for text in (FIRST_TEXT, "Thư mục", "Tên máy này", "Bật đồng bộ", "Tìm lại", f'"{proposed}"',
                 "Để máy kia nhận ra máy này. Ví dụ: laptop-7f3a9c.", "Dùng thư mục khác",
                 "Đường dẫn thư mục", "Dán đường dẫn, ví dụ E:\\Dong bo\\PersonalVault.",
                 "Xem thư mục này"):  # fmt: skip
        assert text in page
    assert "Đồng bộ ngay" not in page
    assert "Sao lưu ngay" not in page
    assert not google.exists()  # a GET writes nothing
    assert files_under(Path(settings.DATA_DIR)) == []

    done = owner.post(TURN_ON, {"folder": str(google), "name": proposed}, follow=True)
    assert done.redirect_chain == [(PAGE, 302)]
    page = _text(done)
    assert f"Đã bật đồng bộ cho máy “{proposed}”. Bấm “Đồng bộ ngay” để đồng bộ lần đầu." in page
    assert Machine.objects.get().name == proposed
    assert read_sync_folder(Path(settings.DATA_DIR)) == google
    [key_file] = google.glob("PV-Chia-khoa*.txt")
    assert sync_keys.keys_in_file(key_file.read_text(encoding="utf-8")) == [keys.get()]
    assert (keys.get() or "?") not in page
    assert str(google) in page
    assert "Đồng bộ ngay" in page
    assert "Tìm lại" not in page


def test_real_use_says_the_first_sync_runs_by_itself(
    owner: Client, keys: FakeKeys, google: Path, settings: Settings
) -> None:
    settings.SYNC_AUTOMATIC = True
    done = owner.post(TURN_ON, {"folder": str(google), "name": "desktop-7f3a9c"}, follow=True)
    assert (
        "Đã bật đồng bộ cho máy “desktop-7f3a9c”. Lần đồng bộ đầu tự chạy trong 15 phút tới; "
        "muốn chạy ngay thì bấm “Đồng bộ ngay”." in _text(done)
    )


def test_the_second_machine_joins_with_the_same_button(
    owner: Client, keys: FakeKeys, google: Path
) -> None:
    _write_key(google)
    _write_identity(google, "desktop-7f3a9c")
    assert "Máy này sẽ nối với máy “desktop-7f3a9c” đã có trong thư mục." in _text(owner.get(PAGE))
    owner.post(TURN_ON, {"folder": str(google), "name": "laptop"})
    assert Machine.objects.get().name == "laptop"
    assert keys.get() == KEY
    assert len(list(google.glob("PV-Chia-khoa*.txt"))) == 1


def test_a_pasted_folder_is_looked_at_first_and_then_used(
    owner: Client, keys: FakeKeys, google: Path, tmp_path: Path, settings: Settings
) -> None:
    pasted = tmp_path / "Dong bo" / "PersonalVault"
    pasted.parent.mkdir()
    before = files_under(tmp_path)
    looked = owner.post(LOOK, {"path": f'"{pasted}"'})
    page = _text(looked)
    assert looked.status_code == 200
    assert _chosen(page) == [str(pasted)]
    assert page.index(str(pasted)) < page.index(str(google))
    assert FIRST_TEXT in page
    assert not pasted.exists()
    assert files_under(tmp_path) == before
    owner.post(TURN_ON, {"folder": str(pasted), "name": "desktop"})
    assert read_sync_folder(Path(settings.DATA_DIR)) == pasted


@pytest.mark.parametrize("is_refused", [True, False])
def test_looking_at_a_folder_keeps_the_name_already_typed(
    owner: Client, keys: FakeKeys, google: Path, is_refused: bool
) -> None:
    first = owner.get(PAGE)
    proposed = first.context["turn_on_form"].initial["name"]
    assert f'<input type="hidden" name="name" value="{proposed}">' in _text(first)
    path = "nothing" if is_refused else str(google.with_name("Dong bo"))
    page = _text(owner.post(LOOK, {"path": path, "name": "May cua Toi"}))
    assert page.count('value="May cua Toi"') == 2  # the field, and the next look


def test_a_stale_tab_cannot_change_the_folder_with_the_turn_on_button(
    owner: Client, keys: FakeKeys, google: Path, settings: Settings
) -> None:
    owner.post(TURN_ON, {"folder": str(google), "name": "desktop"})
    other = google.with_name("Other")
    page = _text(owner.post(TURN_ON, {"folder": str(other), "name": "laptop"}))
    assert services.AlreadyTurnedOn.public_message in page
    assert f'href="{FOLDER}"' in page  # the button the message names
    assert read_sync_folder(Path(settings.DATA_DIR)) == google
    assert not other.exists()


def test_no_drive_shows_the_text_and_the_path_field(
    owner: Client, keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
    page = _text(owner.get(PAGE))
    assert NO_DRIVE in page
    assert "Xem thư mục này" in page
    assert "Tìm lại" in page
    assert 'type="radio"' not in page


def test_a_refused_path_keeps_what_was_typed(owner: Client, keys: FakeKeys, google: Path) -> None:
    page = _text(owner.post(LOOK, {"path": "PersonalVault <b>"}))
    assert services.NotFullPath.public_message in page
    assert 'value="PersonalVault <b>"' in page
    assert _chosen(page) == [str(google)]
    assert "<b>" not in owner.post(LOOK, {"path": "Personal<b>"}).content.decode()


@pytest.mark.parametrize("case", ["no key", "wrong key", "unreadable", "name", "taken"])
def test_each_refusal_shows_its_text_and_keeps_the_typed_values(
    owner: Client,
    keys: FakeKeys,
    google: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    pasted = tmp_path / "Pasted"
    identity = _write_identity(pasted, "laptop")
    if case != "no key":
        _write_key(pasted, OTHER_KEY if case == "wrong key" else KEY)
    name = {"name": "Máy bàn", "taken": "Laptop"}.get(case, "May-Moi")
    message = {
        "no key": services.KeyNotFoundYet.public_message,
        "wrong key": services.OtherMachinePassphrase.public_message,
        "unreadable": (
            "Không đọc được thư mục đồng bộ. Đợi Google Drive tải xong rồi bấm lại; chưa lưu gì."
        ),
        "name": services.InvalidMachineName.public_message,
        "taken": "Tên “laptop” đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ laptop-7f3a9c.",
    }[case]
    before = files_under(tmp_path)
    with monkeypatch.context() as patch:
        if case == "unreadable":
            make_unreadable(patch, identity)
        response = owner.post(TURN_ON, {"folder": str(pasted), "name": name})
    page = _text(response)
    assert response.status_code == 200
    assert message in page
    assert _chosen(page) == [str(pasted)]
    assert f'value="{name}"' in page
    assert not Machine.objects.exists()
    assert keys.get() is None
    assert files_under(tmp_path) == before


def test_a_development_run_offers_only_its_fixed_folder(
    owner: Client, keys: FakeKeys, drive: Path, tmp_path: Path
) -> None:
    page = _text(owner.get(PAGE))
    assert _chosen(page) == [str(drive.parent)]
    assert "Dùng thư mục khác" not in page
    refused = _text(owner.post(TURN_ON, {"folder": str(tmp_path / "other"), "name": "desktop"}))
    assert services.FixedFolder.public_message in refused
    assert not Machine.objects.exists()
    owner.post(TURN_ON, {"folder": str(drive.parent), "name": "desktop"})
    assert "Đổi thư mục" not in _text(owner.get(PAGE))


# --- once sync is on -------------------------------------------------------------------------


def test_renaming_from_the_page_until_the_first_bundle(
    owner: Client, keys: FakeKeys, google: Path
) -> None:
    services.turn_on(name="desktop", now=vault.clock.now())
    assert "Đổi tên" in _text(owner.get(PAGE))
    done = _text(owner.post(RENAME, {"name": " Laptop "}, follow=True))
    assert "Đã đổi tên máy thành “laptop”." in done
    refused = owner.post(RENAME, {"name": "Máy Bàn"})
    assert services.InvalidMachineName.public_message in _text(refused)
    assert 'value="Máy Bàn"' in _text(refused)
    Machine.objects.update(sequence=1)
    assert "Đổi tên" not in _text(owner.get(PAGE))
    locked = _text(owner.post(RENAME, {"name": "desktop"}))
    assert services.MachineNameLocked.public_message in locked
    assert Machine.objects.get().name == "laptop"


def test_a_moved_drive_is_chosen_again_with_one_button(
    owner: Client, keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    services.turn_on(name="desktop", now=vault.clock.now())
    make_fiction()
    services.sync_now(now=vault.clock.now())
    moved = google.parents[1].with_name("h") / "PersonalVault"
    moved.parent.mkdir()
    google.rename(moved)
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder(moved))
    assert f"Không thấy thư mục đồng bộ “{google}”." in _text(owner.get(PAGE))

    page = _text(owner.get(FOLDER))
    assert _chosen(page) == [str(moved)]
    assert "Có dữ liệu đồng bộ của máy này." in page
    assert "Dùng thư mục này" in page
    assert "Tên máy này" not in page
    done = owner.post(FOLDER, {"folder": str(moved)}, follow=True)
    assert done.redirect_chain == [(PAGE, 302)]
    assert "Đã đổi thư mục đồng bộ." in _text(done)
    assert read_sync_folder(Path(settings.DATA_DIR)) == moved


def test_a_refused_change_renders_the_choice_page_again(
    owner: Client, keys: FakeKeys, google: Path, tmp_path: Path, settings: Settings
) -> None:
    services.turn_on(name="desktop", now=vault.clock.now())
    Machine.objects.update(sequence=1)
    other = tmp_path / "Other"
    looked = _text(owner.post(LOOK, {"path": str(other)}))
    assert _chosen(looked) == [str(other)]
    assert "Không có dữ liệu đồng bộ của máy này." in looked
    assert "Dùng thư mục này" in looked
    refused = _text(owner.post(FOLDER, {"folder": str(other)}))
    assert services.NotThisMachineFolder.public_message in refused
    assert _chosen(refused) == [str(other)]
    typed = _text(owner.post(FOLDER, {"folder": "nothing"}))
    assert services.NotFullPath.public_message in typed
    assert 'value="nothing"' in typed
    assert read_sync_folder(Path(settings.DATA_DIR)) == google
    assert not other.exists()


def test_a_database_brought_to_a_new_computer_asks_for_the_folder(
    owner: Client, keys: FakeKeys, google: Path, settings: Settings
) -> None:
    services.turn_on(name="desktop", now=vault.clock.now())
    (Path(settings.DATA_DIR) / SYNC_FOLDER_FILENAME).unlink()
    page = _text(owner.get(PAGE))
    assert "Chọn thư mục" in page
    assert "Đổi thư mục" not in page
    owner.post(FOLDER, {"folder": str(google)})
    assert read_sync_folder(Path(settings.DATA_DIR)) == google


def test_the_folder_page_without_a_machine_goes_to_turning_on(
    owner: Client, keys: FakeKeys, google: Path
) -> None:
    response = owner.get(FOLDER)
    assert (response.status_code, response["Location"]) == (302, PAGE)


# --- the key line ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ring", "files", "readable", "expected"),
    [
        ([KEY], [KEY], True, "có ở máy này và trong thư mục đồng bộ"),
        ([KEY, OTHER_KEY], [KEY, OTHER_KEY], True, "có ở máy này và trong thư mục đồng bộ"),
        (
            [KEY, OTHER_KEY],
            [KEY],
            True,
            "có ở máy này, chưa có trong thư mục đồng bộ (app tự chép ở lần đồng bộ tới)",
        ),
        (
            ["an old line"],
            [KEY],
            True,
            "có trong thư mục đồng bộ, chưa có ở máy này (app tự lấy ở lần đồng bộ tới)",
        ),
        ([KEY], [KEY], False, "có ở máy này; chưa đọc được thư mục đồng bộ"),
        ([], [], True, "chưa có"),
        (["an old line"], [], False, "chưa có"),
    ],
)
def test_the_key_line_says_where_the_key_is_and_writes_nothing(
    owner: Client,
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ring: list[str],
    files: list[str],
    readable: bool,
    expected: str,
) -> None:
    services.set_machine_name("desktop")
    for key in files:
        _write_key(drive.parent, key)
    keys.stored = sync_keys.ring_text(ring) or None
    before = files_under(tmp_path), keys.get()
    if not readable:
        make_unreadable(monkeypatch, drive.parent)
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).key_text == expected
    page = _text(owner.get(PAGE))
    assert f"Chìa khóa: {expected}" in page
    assert not any(key in page for key in (KEY, OTHER_KEY, "an old line"))
    assert (files_under(tmp_path), keys.get()) == before


# --- privacy -----------------------------------------------------------------------------------


@pytest.mark.parametrize("url", [TURN_ON, LOOK, RENAME, FOLDER])
@pytest.mark.parametrize("is_on", [False, True])
def test_public_mode_reaches_none_of_it(
    keys: FakeKeys, google: Path, tmp_path: Path, url: str, is_on: bool
) -> None:
    if is_on:
        services.turn_on(name="desktop", now=vault.clock.now())
    before = files_under(tmp_path)
    client = make_owner_client()
    for response in (
        client.get(url),
        client.get(PAGE),
        client.post(url, {"folder": str(google), "path": str(google), "name": "laptop"}),
    ):
        assert response.status_code == 302
        assert response["Location"].startswith("/privacy/unlock/")
        assert "PersonalVault" not in response["Location"] + response.content.decode()
    assert files_under(tmp_path) == before
    assert list(Machine.objects.values_list("name", flat=True)) == (["desktop"] if is_on else [])


def test_public_mode_status_holds_no_folder(keys: FakeKeys, google: Path) -> None:
    services.turn_on(name="desktop", now=vault.clock.now())
    status = selectors.machine_status(mode=PrivacyMode.PUBLIC)
    assert (status.folder, status.key_text) == ("", "")
    assert status.folder_state is selectors.FolderState.NONE


@pytest.mark.parametrize(
    ("view", "method"),
    [("turn_on_view", "post"), ("look_folder_view", "post"), ("rename_view", "post"),
     ("folder_view", "get"), ("folder_view", "post")],
)  # fmt: skip
def test_each_view_refuses_public_mode_itself(
    keys: FakeKeys, google: Path, view: str, method: str
) -> None:
    """The middleware redirects first: the view's own gate must hold without it."""
    services.turn_on(name="desktop", now=vault.clock.now())
    form = {"folder": str(google.with_name("Other")), "path": str(google), "name": "laptop"}
    request = getattr(RequestFactory(), method)(PAGE, form)
    with pytest.raises(PermissionDenied):
        getattr(MachineAdmin(Machine, admin.site), view)(request)
    assert Machine.objects.get().name == "desktop"


@pytest.mark.parametrize("is_on", [False, True])
def test_the_page_in_public_mode_never_looks_at_a_folder(
    keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch, is_on: bool
) -> None:
    make_owner_client()
    if is_on:
        services.turn_on(name="desktop", now=vault.clock.now())

    def looked(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("looked at a folder in PUBLIC mode")

    for name in ("folder_choices", "can_rename"):
        monkeypatch.setattr(services, name, looked)
    request = RequestFactory().get(PAGE)
    request.user = get_user_model().objects.get()
    response = MachineAdmin(Machine, admin.site).changelist_view(request)
    assert isinstance(response, TemplateResponse)
    assert response.context_data is not None
    assert not {"turn_on_form", "path_form", "rename_form"} & response.context_data.keys()


@pytest.mark.parametrize("url", [TURN_ON, LOOK, RENAME])
def test_a_button_is_a_post(owner: Client, keys: FakeKeys, google: Path, url: str) -> None:
    assert owner.get(url).status_code == 405


def test_every_button_needs_the_csrf_token(owner: Client, keys: FakeKeys, google: Path) -> None:
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = owner.cookies
    for url in (TURN_ON, LOOK, RENAME, FOLDER):
        response = strict.post(url, {"folder": str(google), "path": str(google), "name": "x"})
        assert response.status_code == 403
    assert not Machine.objects.exists()


def test_no_path_and_no_key_reach_the_log(
    owner: Client,
    keys: FakeKeys,
    google: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(13, "denied", str(google))

    with caplog.at_level(logging.DEBUG):
        owner.post(LOOK, {"path": str(tmp_path / "no" / "PersonalVault")})
        with monkeypatch.context() as patch:
            patch.setattr(adapters, "write_sync_folder", refuse)
            page = _text(owner.post(TURN_ON, {"folder": str(google), "name": "desktop"}))
        assert services.FolderNotSaved.public_message in page
        owner.post(TURN_ON, {"folder": str(google), "name": "desktop"})
        google.rename(google.with_name("Away"))
        owner.get(PAGE)
        owner.get(FOLDER)
        owner.post(f"{PAGE}sync-now/")
    assert "PersonalVault" not in caplog.text
    assert (keys.get() or "?") not in caplog.text
