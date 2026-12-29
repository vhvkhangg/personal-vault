"""The admin page "Thùng rác" (docs/modules/vault.md → Slice 6 → The page "Thùng rác").

Tests written first: walkthroughs, ordering, paging, kind filter, stale checks,
delete_guards refusals, privacy, outbox, escaping, CSRF, and a second registered kind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.fiction.models import Chapter, ChapterKind
from apps.fiction.services import add_chapter
from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.people.models import Credit, CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.vault import delete_guards, services, trash_kinds
from apps.vault.admin_kit import PAGE_CLOSED_MESSAGE
from apps.vault.models import Entry, EntryTag, NameLanguage, SyncChange, SyncOperation, Tag
from apps.vault.selectors import EntryNotFound, VaultError, record_token
from apps.vault.tests.factories import make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, assert_pin_page, lock_in_another_tab, make_owner_client, unlock

pytestmark = pytest.mark.django_db

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE

# 2026-12-29 09:40 UTC == 29/12/2026 16:40 in Asia/Ho_Chi_Minh (UTC+7).
T_SPEC = datetime(2026, 12, 29, 9, 40, tzinfo=UTC)
T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)

TRASH_URL = "/admin/trash/"
RESTORE_URL = "/admin/trash/restore/"
CONFIRM_DELETE_URL = "/admin/trash/delete/confirm/"
DELETE_URL = "/admin/trash/delete/"
CONFIRM_EMPTY_URL = "/admin/trash/empty/confirm/"
EMPTY_URL = "/admin/trash/empty/"

EMPTY_TEXT = "Thùng rác trống."
ITEM_STALE_TEXT = "Mục này vừa thay đổi. Xem lại Thùng rác rồi bấm lại."
TRASH_STALE_TEXT = "Thùng rác vừa thay đổi. Xem lại rồi bấm lại."


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _title(html: str) -> str:
    match = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
    assert match is not None
    return match.group(1).strip()


def _form_inputs(html: str, *, action: str) -> list[dict[str, str]]:
    """Extract hidden input dicts for every `<form ... action="...">` block in `html`."""
    pattern = re.compile(
        rf'<form\b[^>]*action="{re.escape(action)}"[^>]*>(.*?)</form>',
        re.DOTALL,
    )
    inputs_re = re.compile(r'<input\b[^>]*type="hidden"[^>]*>')
    name_re = re.compile(r'name="([^"]+)"')
    val_re = re.compile(r'value="([^"]*)"')
    forms: list[dict[str, str]] = []
    for block in pattern.findall(html):
        fields: dict[str, str] = {}
        for tag in inputs_re.findall(block):
            name_m = name_re.search(tag)
            val_m = val_re.search(tag)
            if name_m is not None:
                fields[name_m.group(1)] = val_m.group(1) if val_m is not None else ""
        forms.append(fields)
    return forms


def _row_form(html: str, *, action: str, item_id: UUID) -> dict[str, str]:
    for form in _form_inputs(html, action=action):
        if form.get("id") == str(item_id):
            return form
    raise AssertionError(f"No form with action={action!r} and id={item_id}")


def _empty_confirm_form(html: str) -> dict[str, str]:
    forms = _form_inputs(html, action=CONFIRM_EMPTY_URL)
    assert len(forms) == 1
    return forms[0]


def _empty_submit_form(html: str) -> dict[str, str]:
    forms = _form_inputs(html, action=EMPTY_URL)
    assert len(forms) == 1
    return forms[0]


def _delete_submit_form(html: str) -> dict[str, str]:
    forms = _form_inputs(html, action=DELETE_URL)
    assert len(forms) == 1
    return forms[0]


def _table_row_ids(html: str) -> list[str]:
    return [form["id"] for form in _form_inputs(html, action=RESTORE_URL)]


def _strip_csrf(html: str) -> str:
    return re.sub(r'(name="csrfmiddlewaretoken" value=)"[^"]+"', r"\1", html)


def _trash(entry: Entry, *, at: datetime = T0) -> Entry:
    return services.trash_entry(entry.pk, mode=PRIVATE, now=at)


class _GuardRefusal(VaultError):
    public_message = "Không thể xử lý mục này vì đang bị ràng buộc."


class _RestoreRefusal(VaultError):
    public_message = "Không thể khôi phục mục này vì trùng với mục đang có."


@contextmanager
def _with_delete_guard(kind: str, blocked_ids: set[UUID]) -> Iterator[None]:
    saved = dict(delete_guards._guards)

    def guard(entry_id: UUID) -> None:
        if entry_id in blocked_ids:
            raise _GuardRefusal

    delete_guards.register(kind, guard)
    try:
        yield
    finally:
        delete_guards._guards.clear()
        delete_guards._guards.update(saved)


@contextmanager
def _with_restore_guard(kind: str, blocked_ids: set[UUID]) -> Iterator[None]:
    saved = dict(delete_guards._restore_guards)

    def guard(entry_id: UUID, mode: PrivacyMode) -> None:
        del mode
        if entry_id in blocked_ids:
            raise _RestoreRefusal

    delete_guards.register_restore(kind, guard)
    try:
        yield
    finally:
        delete_guards._restore_guards.clear()
        delete_guards._restore_guards.update(saved)


# --- Home link, login and empty page --------------------------------------------------


def test_admin_home_has_trash_link_for_logged_in_owner(owner: Client) -> None:
    response = owner.get("/admin/")
    assert response.status_code == 200
    html = response.content.decode()
    assert f'href="{TRASH_URL}"' in html
    assert ">Thùng rác</a>" in html


def test_not_logged_in_gets_login_page_everywhere() -> None:
    anon = Client()
    home = anon.get("/admin/")
    assert home.status_code == 302
    assert home["Location"].startswith("/admin/login/")

    listing = anon.get(TRASH_URL)
    assert listing.status_code == 302
    assert listing["Location"] == f"/admin/login/?next={TRASH_URL}"

    for url in (RESTORE_URL, CONFIRM_DELETE_URL, DELETE_URL, CONFIRM_EMPTY_URL, EMPTY_URL):
        res_get = anon.get(url)
        assert res_get.status_code == 302, url
        assert res_get["Location"].startswith("/admin/login/"), url
        res_post = anon.post(url, {"pv_mode": "PUBLIC"})
        assert res_post.status_code == 302, url
        assert res_post["Location"].startswith("/admin/login/"), url


def test_empty_trash_page_has_exact_text_title_and_no_empty_button(owner: Client) -> None:
    response = owner.get(TRASH_URL)
    assert response.status_code == 200
    html = response.content.decode()
    assert _title(html) == "Thùng rác"
    assert EMPTY_TEXT in html
    assert "Dọn thùng rác" not in html


# --- Walk-throughs 1 to 3, Quay lại, and GET of actions -------------------------------


def test_walkthrough_1_restore_story_word_for_word(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(T_SPEC + timedelta(minutes=5)))
    story = make_fiction("Truyện A")
    services.add_name(
        story.pk, mode=PUBLIC, text="Tên khác A", language=NameLanguage.VI, primary=False, now=T0
    )
    tag = Tag.objects.get(name="HE")
    services.tag_entry(story.pk, tag.pk, mode=PUBLIC, now=T0)
    _trash(story, at=T_SPEC)

    page = owner.get(TRASH_URL)
    assert page.status_code == 200
    html = page.content.decode()
    assert _title(html) == "Thùng rác"
    assert "Tên" in html
    assert "Loại" in html
    assert "Xóa lúc" in html
    assert "Truyện A" in html
    assert "Truyện" in html
    assert "29/12/2026 16:40" in html
    assert str(story.pk) not in page.request["QUERY_STRING"]

    form = _row_form(html, action=RESTORE_URL, item_id=story.pk)
    assert form["pv_mode"] == "PUBLIC"
    restored = owner.post(RESTORE_URL, form, follow=True)
    assert restored.status_code == 200
    after_html = restored.content.decode()
    assert "Đã khôi phục “Truyện A”." in after_html
    assert EMPTY_TEXT in after_html

    story.refresh_from_db()
    assert story.deleted_at is None
    assert sorted(story.names.values_list("text", flat=True)) == ["Truyện A", "Tên khác A"]
    assert list(EntryTag.objects.filter(entry=story).values_list("tag_id", flat=True)) == [tag.pk]


def test_walkthrough_2_delete_one_for_good_and_back_button(owner: Client) -> None:
    story = make_fiction("Truyện A")
    _trash(story, at=T_SPEC)

    listing = owner.get(TRASH_URL).content.decode()
    ask_form = _row_form(listing, action=CONFIRM_DELETE_URL, item_id=story.pk)
    question = owner.post(CONFIRM_DELETE_URL, ask_form)
    assert question.status_code == 200
    q_html = question.content.decode()
    assert _title(q_html) == "Thùng rác"
    assert (
        "Xóa hẳn “Truyện A” (Truyện)? Mọi thứ thuộc về nó cũng mất, "
        "ảnh thì mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )
    assert "Quay lại" in q_html

    # Clicking "Quay lại" (GET back to trash list) changes nothing.
    back_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*>Quay lại</a>', q_html)
    assert back_match is not None
    back = owner.get(back_match.group(1))
    assert back.status_code == 200
    assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=False).exists()

    # Confirming "Xóa hẳn" deletes the story for good.
    confirm_form = _delete_submit_form(q_html)
    assert confirm_form["pv_mode"] == "PUBLIC"
    done = owner.post(DELETE_URL, confirm_form, follow=True)
    assert done.status_code == 200
    done_html = done.content.decode()
    assert "Đã xóa hẳn." in done_html
    assert EMPTY_TEXT in done_html
    assert not Entry.objects.filter(pk=story.pk).exists()


def test_walkthrough_3_empty_all_word_for_word_and_back_button(owner: Client) -> None:
    stories = [make_fiction(f"Truyện {i}") for i in range(12)]
    for i, story in enumerate(stories):
        _trash(story, at=T0 + timedelta(minutes=i))

    listing = owner.get(TRASH_URL).content.decode()
    ask_form = _empty_confirm_form(listing)
    question = owner.post(CONFIRM_EMPTY_URL, ask_form)
    assert question.status_code == 200
    q_html = question.content.decode()
    assert _title(q_html) == "Thùng rác"
    assert (
        "Xóa hẳn cả 12 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )
    assert "Quay lại" in q_html

    # Clicking "Quay lại" changes nothing.
    back_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*>Quay lại</a>', q_html)
    assert back_match is not None
    assert owner.get(back_match.group(1)).status_code == 200
    assert Entry.objects.filter(deleted_at__isnull=False).count() == 12

    confirm_form = _empty_submit_form(q_html)
    assert confirm_form["pv_mode"] == "PUBLIC"
    done = owner.post(EMPTY_URL, confirm_form, follow=True)
    assert done.status_code == 200
    done_html = done.content.decode()
    assert "Đã dọn thùng rác." in done_html
    assert EMPTY_TEXT in done_html
    assert Entry.objects.filter(deleted_at__isnull=False).count() == 0


def test_get_of_every_action_is_refused_and_changes_nothing(owner: Client) -> None:
    story = make_fiction("Truyện giữ nguyên")
    _trash(story, at=T0)
    for url in (RESTORE_URL, CONFIRM_DELETE_URL, DELETE_URL, CONFIRM_EMPTY_URL, EMPTY_URL):
        res = owner.get(url)
        assert res.status_code == 405, url
    assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=False).exists()


# --- Order, 100 a page, kind filter, same-moment tie, nameless entry ------------------


def test_order_newest_first_and_same_moment_tie_order(owner: Client) -> None:
    oldest = make_fiction("Cũ nhất")
    same_a = make_fiction("Cùng lúc A")
    same_b = make_fiction("Cùng lúc B")
    newest = make_fiction("Mới nhất")
    _trash(oldest, at=T0)
    _trash(same_a, at=T0 + timedelta(minutes=1))
    _trash(same_b, at=T0 + timedelta(minutes=1))
    _trash(newest, at=T0 + timedelta(minutes=2))

    html = owner.get(TRASH_URL).content.decode()
    expected_tie = sorted([same_a.pk, same_b.pk], reverse=True)
    assert _table_row_ids(html) == [
        str(newest.pk),
        str(expected_tie[0]),
        str(expected_tie[1]),
        str(oldest.pk),
    ]


def test_pagination_100_a_page_with_101_lines(owner: Client) -> None:
    entries: list[Entry] = []
    for i in range(101):
        entry = make_entry(kind="fiction.fiction")
        services.add_name(
            entry.pk,
            mode=PUBLIC,
            text=f"Mục {i:03d}",
            language=NameLanguage.VI,
            primary=True,
            now=T0,
        )
        _trash(entry, at=T0 + timedelta(seconds=i))
        entries.append(entry)

    page1 = owner.get(TRASH_URL).content.decode()
    ids1 = _table_row_ids(page1)
    assert len(ids1) == 100
    assert ids1[0] == str(entries[-1].pk)
    assert ids1[-1] == str(entries[1].pk)
    assert "Trang 1/2" in page1

    page2 = owner.get(f"{TRASH_URL}?page=2").content.decode()
    ids2 = _table_row_ids(page2)
    assert ids2 == [str(entries[0].pk)]
    assert "Trang 2/2" in page2

    # Out-of-range page clamps to the last page.
    clamped = owner.get(f"{TRASH_URL}?page=99").content.decode()
    assert _table_row_ids(clamped) == [str(entries[0].pk)]


def test_kind_filter_shows_only_present_kinds_and_unknown_shows_nothing(owner: Client) -> None:
    story = make_fiction("Truyện lọc")
    movie = make_film("Phim lọc")
    _trash(story, at=T0)
    _trash(movie, at=T0 + timedelta(minutes=1))

    html = owner.get(TRASH_URL).content.decode()
    assert 'value="fiction.fiction"' in html
    assert "Truyện" in html
    assert 'value="film.film"' in html
    assert "Phim" in html
    assert 'value="people.person"' not in html
    assert 'value="finance.wallet"' not in html

    only_stories = owner.get(f"{TRASH_URL}?kind=fiction.fiction").content.decode()
    assert _table_row_ids(only_stories) == [str(story.pk)]
    assert "Truyện lọc" in only_stories
    assert "Phim lọc" not in only_stories

    unknown = owner.get(f"{TRASH_URL}?kind=unknown.kind")
    assert unknown.status_code == 302
    assert unknown["Location"] == TRASH_URL


def test_exhausted_hidden_or_unknown_kind_redirects_to_full_trash_keeping_messages(
    owner: Client,
) -> None:
    story = make_fiction("Truyện duy nhất")
    movie = make_film("Phim còn lại")
    hidden_person = make_person("Người CANARY-PRIVATE", nsfw=True)
    _trash(story, at=T0)
    _trash(movie, at=T0 + timedelta(minutes=1))
    _trash(hidden_person, at=T0 + timedelta(minutes=2))

    # Unknown kind and hidden NSFW kind answer identically: 302 to full trash.
    unknown = owner.get(f"{TRASH_URL}?kind=unknown.kind")
    hidden = owner.get(f"{TRASH_URL}?kind=people.person")
    assert unknown.status_code == hidden.status_code == 302
    assert unknown["Location"] == hidden["Location"] == TRASH_URL

    # Restoring the last story while filtered to stories returns to full trash, keeps the
    # flash message, and shows the remaining film (never "Tất cả" above an empty list).
    filtered = owner.get(f"{TRASH_URL}?kind=fiction.fiction").content.decode()
    restored = owner.post(
        RESTORE_URL, _row_form(filtered, action=RESTORE_URL, item_id=story.pk), follow=True
    )
    assert restored.request["PATH_INFO"] == TRASH_URL
    assert restored.request["QUERY_STRING"] == ""
    html = restored.content.decode()
    assert "Đã khôi phục “Truyện duy nhất”." in html
    assert "Phim còn lại" in html
    assert _table_row_ids(html) == [str(movie.pk)]

    # Deleting the last remaining film while filtered to films returns to the empty trash text.
    filtered_films = owner.get(f"{TRASH_URL}?kind=film.film").content.decode()
    q_html = owner.post(
        CONFIRM_DELETE_URL, _row_form(filtered_films, action=CONFIRM_DELETE_URL, item_id=movie.pk)
    ).content.decode()
    deleted = owner.post(DELETE_URL, _delete_submit_form(q_html), follow=True)
    assert deleted.request["PATH_INFO"] == TRASH_URL
    assert deleted.request["QUERY_STRING"] == ""
    after_html = deleted.content.decode()
    assert "Đã xóa hẳn." in after_html
    assert EMPTY_TEXT in after_html


def test_entry_without_name_reads_as_em_dash(owner: Client) -> None:
    unnamed = make_entry(kind="fiction.fiction")
    _trash(unnamed, at=T0)

    listing = owner.get(TRASH_URL).content.decode()
    assert ">—<" in listing

    ask_form = _row_form(listing, action=CONFIRM_DELETE_URL, item_id=unnamed.pk)
    q_html = owner.post(CONFIRM_DELETE_URL, ask_form).content.decode()
    assert (
        "Xóa hẳn “—” (Truyện)? Mọi thứ thuộc về nó cũng mất, "
        "ảnh thì mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )

    restore_form = _row_form(listing, action=RESTORE_URL, item_id=unnamed.pk)
    restored = owner.post(RESTORE_URL, restore_form, follow=True).content.decode()
    assert "Đã khôi phục “—”." in restored


# --- Stale line & delete_guards refusals ----------------------------------------------


@pytest.mark.parametrize("change", ["restored", "purged", "edited"])
def test_stale_line_refuses_restore_confirm_and_delete(owner: Client, change: str) -> None:
    story = make_fiction("Truyện tab khác")
    _trash(story, at=T0)

    listing = owner.get(TRASH_URL).content.decode()
    restore_form = _row_form(listing, action=RESTORE_URL, item_id=story.pk)
    ask_form = _row_form(listing, action=CONFIRM_DELETE_URL, item_id=story.pk)
    q_html = owner.post(CONFIRM_DELETE_URL, ask_form).content.decode()
    delete_form = _delete_submit_form(q_html)

    if change == "restored":
        services.restore_entry(story.pk, mode=PUBLIC, now=T0 + timedelta(minutes=1))
    elif change == "purged":
        services.purge_entry(story.pk, mode=PUBLIC)
    else:
        Entry.objects.filter(pk=story.pk).update(rev=new_id())

    for url, payload in (
        (RESTORE_URL, restore_form),
        (CONFIRM_DELETE_URL, ask_form),
        (DELETE_URL, delete_form),
    ):
        before_outbox = SyncChange.objects.count()
        res = owner.post(url, payload, follow=True)
        assert res.status_code == 200, (change, url)
        assert ITEM_STALE_TEXT in res.content.decode(), (change, url)
        assert SyncChange.objects.count() == before_outbox, (change, url)

    if change == "edited":
        assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=False).exists()
    elif change == "restored":
        assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=True).exists()


def test_delete_guards_refusal_for_restore_delete_and_empty(owner: Client) -> None:
    guarded = make_fiction("Truyện bị chặn")
    other_a = make_fiction("Truyện xóa được A")
    other_b = make_fiction("Truyện xóa được B")
    _trash(guarded, at=T0)
    _trash(other_a, at=T0 + timedelta(minutes=1))
    _trash(other_b, at=T0 + timedelta(minutes=2))

    # Restore guard refusal: shows guard's text, entry stays in trash.
    listing = owner.get(TRASH_URL).content.decode()
    with _with_restore_guard("fiction.fiction", {guarded.pk}):
        res = owner.post(
            RESTORE_URL, _row_form(listing, action=RESTORE_URL, item_id=guarded.pk), follow=True
        )
    assert _RestoreRefusal.public_message in res.content.decode()
    assert Entry.objects.filter(pk=guarded.pk, deleted_at__isnull=False).exists()

    # Delete guard refusal on single delete: shows guard's text, entry stays in trash.
    ask = owner.post(
        CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=guarded.pk)
    )
    with _with_delete_guard("fiction.fiction", {guarded.pk}):
        res = owner.post(DELETE_URL, _delete_submit_form(ask.content.decode()), follow=True)
    assert _GuardRefusal.public_message in res.content.decode()
    assert Entry.objects.filter(pk=guarded.pk, deleted_at__isnull=False).exists()

    # Delete guard refusal during "Dọn thùng rác": others go, refused stays, message names count.
    empty_ask = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing))
    assert "Xóa hẳn cả 3 mục đang hiện trong Thùng rác (mọi trang)?" in empty_ask.content.decode()
    with _with_delete_guard("fiction.fiction", {guarded.pk}):
        emptied = owner.post(EMPTY_URL, _empty_submit_form(empty_ask.content.decode()), follow=True)
    html = emptied.content.decode()
    assert "Đã dọn thùng rác, trừ 1 mục chưa xóa được." in html
    assert "Truyện bị chặn" in html
    assert list(Entry.objects.filter(deleted_at__isnull=False).values_list("pk", flat=True)) == [
        guarded.pk
    ]


# --- "Dọn thùng rác" rules ------------------------------------------------------------


@pytest.mark.parametrize("change", ["trashed", "restored", "changed"])
def test_empty_trash_refuses_when_anything_changed_since_question(
    owner: Client, change: str
) -> None:
    first = make_fiction("Truyện 1")
    second = make_fiction("Truyện 2")
    live = make_fiction("Truyện sống")
    _trash(first, at=T0)
    _trash(second, at=T0 + timedelta(minutes=1))

    listing = owner.get(TRASH_URL).content.decode()
    question = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
    confirm_form = _empty_submit_form(question)

    if change == "trashed":
        _trash(live, at=T0 + timedelta(minutes=2))
    elif change == "restored":
        services.restore_entry(second.pk, mode=PUBLIC, now=T0 + timedelta(minutes=2))
    else:
        Entry.objects.filter(pk=first.pk).update(rev=new_id())

    before_ids = set(Entry.objects.filter(deleted_at__isnull=False).values_list("pk", flat=True))
    res = owner.post(EMPTY_URL, confirm_form, follow=True)
    assert res.status_code == 200
    assert TRASH_STALE_TEXT in res.content.decode()
    after_ids = set(Entry.objects.filter(deleted_at__isnull=False).values_list("pk", flat=True))
    assert after_ids == before_ids


def test_empty_trash_deletes_entries_across_all_pages(owner: Client) -> None:
    for i in range(101):
        entry = make_entry(kind="fiction.fiction")
        _trash(entry, at=T0 + timedelta(seconds=i))

    listing = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
    assert (
        "Xóa hẳn cả 101 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )
    done = owner.post(EMPTY_URL, _empty_submit_form(q_html), follow=True).content.decode()
    assert "Đã dọn thùng rác." in done
    assert Entry.objects.filter(deleted_at__isnull=False).count() == 0


def test_empty_trash_button_absent_and_forged_post_refused_with_kind_chosen(owner: Client) -> None:
    story = make_fiction("Truyện A")
    movie = make_film("Phim B")
    _trash(story, at=T0)
    _trash(movie, at=T0 + timedelta(minutes=1))

    # Filtered page has no "Dọn thùng rác" button.
    filtered = owner.get(f"{TRASH_URL}?kind=fiction.fiction").content.decode()
    assert "Dọn thùng rác" not in filtered
    assert _form_inputs(filtered, action=CONFIRM_EMPTY_URL) == []

    # Get a real token from the unfiltered question, then forge POSTs with a kind chosen.
    listing = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
    valid_empty_form = _empty_submit_form(q_html)

    for url, payload in (
        (CONFIRM_EMPTY_URL, {"pv_mode": "PUBLIC", "kind": "fiction.fiction"}),
        (f"{CONFIRM_EMPTY_URL}?kind=fiction.fiction", {"pv_mode": "PUBLIC"}),
        (EMPTY_URL, {**valid_empty_form, "kind": "fiction.fiction"}),
        (f"{EMPTY_URL}?kind=fiction.fiction", valid_empty_form),
    ):
        res = owner.post(url, payload)
        assert res.status_code == 400, url
    assert Entry.objects.filter(deleted_at__isnull=False).count() == 2


def test_empty_trash_without_pin_ignores_nsfw_entry_trashed_meanwhile(owner: Client) -> None:
    pub = make_fiction("Truyện công")
    hidden_live = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    _trash(pub, at=T0)

    listing = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
    assert (
        "Xóa hẳn cả 1 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )
    confirm_form = _empty_submit_form(q_html)

    # An NSFW entry is trashed meanwhile (e.g. synced or from another unlocked tab).
    _trash(hidden_live, at=T0 + timedelta(minutes=1))

    done = owner.post(EMPTY_URL, confirm_form, follow=True)
    assert done.status_code == 200
    done_html = done.content.decode()
    assert "Đã dọn thùng rác." in done_html
    assert EMPTY_TEXT in done_html
    assert "CANARY-PRIVATE" not in done_html
    assert not Entry.objects.filter(pk=pub.pk).exists()
    assert Entry.objects.filter(pk=hidden_live.pk, deleted_at__isnull=False).exists()


# --- Privacy & page mode --------------------------------------------------------------


def test_nsfw_entry_hidden_from_list_count_pages_filter_and_empty_without_pin(
    owner: Client,
) -> None:
    for i in range(100):
        entry = make_entry(kind="fiction.fiction")
        _trash(entry, at=T0 + timedelta(seconds=i))
    hidden = make_film("Phim CANARY-PRIVATE", nsfw=True)
    _trash(hidden, at=T0 + timedelta(hours=1))

    # Without the PIN: 100 rows, 1 page (page 2 gives page 1), no "Phim" in filter, no canary.
    page1 = owner.get(TRASH_URL).content.decode()
    assert "CANARY-PRIVATE" not in page1
    assert str(hidden.pk) not in page1
    assert 'value="film.film"' not in page1
    assert "Trang 1/2" not in page1
    assert len(_table_row_ids(page1)) == 100
    page2 = owner.get(f"{TRASH_URL}?page=2").content.decode()
    assert _table_row_ids(page2) == _table_row_ids(page1)

    # Question counts only the 100 visible entries; emptying keeps the NSFW film.
    q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(page1)).content.decode()
    assert (
        "Xóa hẳn cả 100 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )
    done = owner.post(EMPTY_URL, _empty_submit_form(q_html), follow=True).content.decode()
    assert "Đã dọn thùng rác." in done
    assert EMPTY_TEXT in done
    assert Entry.objects.filter(pk=hidden.pk, deleted_at__isnull=False).exists()

    # With the PIN: the NSFW film appears with its name and kind.
    unlock(owner)
    unlocked = owner.get(TRASH_URL).content.decode()
    assert "Phim CANARY-PRIVATE" in unlocked
    assert 'value="film.film"' in unlocked
    assert _table_row_ids(unlocked) == [str(hidden.pk)]


def test_hidden_id_in_each_action_answers_like_unknown_id(owner: Client) -> None:
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    _trash(hidden, at=T0)
    real_token = record_token((hidden,))
    missing = new_id()

    for url in (RESTORE_URL, CONFIRM_DELETE_URL, DELETE_URL):
        hidden_res = owner.post(
            url,
            {
                "pv_mode": "PUBLIC",
                "trash_kind": "entry",
                "id": str(hidden.pk),
                "pv_state": real_token,
            },
        )
        hidden_followed = owner.get(hidden_res["Location"])
        missing_res = owner.post(
            url,
            {
                "pv_mode": "PUBLIC",
                "trash_kind": "entry",
                "id": str(missing),
                "pv_state": real_token,
            },
        )
        missing_followed = owner.get(missing_res["Location"])
        assert hidden_res.status_code == missing_res.status_code == 302, url
        assert hidden_res["Location"] == missing_res["Location"], url
        assert _strip_csrf(hidden_followed.content.decode()) == _strip_csrf(
            missing_followed.content.decode()
        ), url
        assert "CANARY-PRIVATE" not in hidden_followed.content.decode()
    assert Entry.objects.filter(pk=hidden.pk, deleted_at__isnull=False).exists()


def test_page_made_with_pin_sent_after_pin_ended_redirects_to_pin(owner: Client) -> None:
    pub = make_fiction("Truyện mở")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    _trash(pub, at=T0)
    _trash(hidden, at=T0 + timedelta(minutes=1))

    unlock(owner)
    listing = owner.get(TRASH_URL).content.decode()
    restore_form = _row_form(listing, action=RESTORE_URL, item_id=hidden.pk)
    ask_delete_form = _row_form(listing, action=CONFIRM_DELETE_URL, item_id=hidden.pk)
    delete_q = owner.post(CONFIRM_DELETE_URL, ask_delete_form).content.decode()
    delete_form = _delete_submit_form(delete_q)
    ask_empty_form = _empty_confirm_form(listing)
    empty_q = owner.post(CONFIRM_EMPTY_URL, ask_empty_form).content.decode()
    empty_form = _empty_submit_form(empty_q)

    lock_in_another_tab(owner)

    for url, payload in (
        (RESTORE_URL, restore_form),
        (CONFIRM_DELETE_URL, ask_delete_form),
        (DELETE_URL, delete_form),
        (CONFIRM_EMPTY_URL, ask_empty_form),
        (EMPTY_URL, empty_form),
    ):
        res = owner.post(url, payload)
        assert_pin_page(res, back_to=TRASH_URL)
        unlock_page = owner.get(res["Location"]).content.decode()
        assert PAGE_CLOSED_MESSAGE in unlock_page

    assert Entry.objects.filter(deleted_at__isnull=False).count() == 2


def test_page_made_without_pin_sent_after_pin_opened_handled_without_pin(owner: Client) -> None:
    pub = make_fiction("Truyện thường")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    _trash(pub, at=T0)
    _trash(hidden, at=T0 + timedelta(minutes=1))

    listing = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
    empty_form = _empty_submit_form(q_html)
    assert empty_form["pv_mode"] == "PUBLIC"

    unlock(owner)
    done = owner.post(EMPTY_URL, empty_form, follow=True)
    assert done.status_code == 200
    assert not Entry.objects.filter(pk=pub.pk).exists()
    assert Entry.objects.filter(pk=hidden.pk, deleted_at__isnull=False).exists()


# --- Outbox, escaping, CSRF -----------------------------------------------------------


def test_outbox_stamp_on_restore_and_tombstone_per_deleted_entry(owner: Client) -> None:
    to_restore = make_fiction("Khôi phục")
    to_purge = make_fiction("Xóa một")
    to_empty_a = make_fiction("Dọn A")
    to_empty_b = make_fiction("Dọn B")
    for i, entry in enumerate((to_restore, to_purge, to_empty_a, to_empty_b)):
        _trash(entry, at=T0 + timedelta(minutes=i))

    # Restore: one UPSERT stamp for that entry.
    listing = owner.get(TRASH_URL).content.decode()
    before = set(SyncChange.objects.values_list("id", flat=True))
    owner.post(RESTORE_URL, _row_form(listing, action=RESTORE_URL, item_id=to_restore.pk))
    added = list(SyncChange.objects.exclude(id__in=before))
    assert [(c.entity_id, c.operation) for c in added] == [
        (to_restore.pk, SyncOperation.UPSERT),
    ]

    # Delete one: one DELETE tombstone for that entry.
    listing = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(
        CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=to_purge.pk)
    ).content.decode()
    before = set(SyncChange.objects.values_list("id", flat=True))
    owner.post(DELETE_URL, _delete_submit_form(q_html))
    added = list(SyncChange.objects.exclude(id__in=before))
    assert [(c.entity_id, c.operation) for c in added] == [
        (to_purge.pk, SyncOperation.TOMBSTONE),
    ]

    # Empty remaining 2: one tombstone per deleted entry.
    listing = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
    before = set(SyncChange.objects.values_list("id", flat=True))
    owner.post(EMPTY_URL, _empty_submit_form(q_html))
    added = list(SyncChange.objects.exclude(id__in=before))
    assert {(c.entity_id, c.operation) for c in added} == {
        (to_empty_a.pk, SyncOperation.TOMBSTONE),
        (to_empty_b.pk, SyncOperation.TOMBSTONE),
    }


def test_html_in_entry_name_is_escaped_everywhere(owner: Client) -> None:
    raw = "<b>Truyện X</b>"
    escaped = "&lt;b&gt;Truyện X&lt;/b&gt;"
    story = make_fiction(raw)
    _trash(story, at=T0)

    listing = owner.get(TRASH_URL).content.decode()
    assert raw not in listing
    assert escaped in listing

    q_html = owner.post(
        CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=story.pk)
    ).content.decode()
    assert raw not in q_html
    assert escaped in q_html

    restored = owner.post(
        RESTORE_URL, _row_form(listing, action=RESTORE_URL, item_id=story.pk), follow=True
    ).content.decode()
    assert raw not in restored
    assert f"Đã khôi phục “{escaped}”." in restored


def test_csrf_is_enforced_on_trash_actions(owner: Client) -> None:
    del owner
    story = make_fiction("Truyện CSRF")
    _trash(story, at=T0)
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(get_user_model().objects.get(username="owner"))
    token = record_token((story,))
    for url, payload in (
        (
            RESTORE_URL,
            {"pv_mode": "PUBLIC", "trash_kind": "entry", "id": str(story.pk), "pv_state": token},
        ),
        (
            CONFIRM_DELETE_URL,
            {"pv_mode": "PUBLIC", "trash_kind": "entry", "id": str(story.pk), "pv_state": token},
        ),
        (
            DELETE_URL,
            {"pv_mode": "PUBLIC", "trash_kind": "entry", "id": str(story.pk), "pv_state": token},
        ),
        (CONFIRM_EMPTY_URL, {"pv_mode": "PUBLIC"}),
        (EMPTY_URL, {"pv_mode": "PUBLIC", "pv_state": "any"}),
    ):
        res = strict.post(url, payload)
        assert res.status_code == 403, url
    assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=False).exists()


def test_restore_nsfw_message_is_hidden_when_pin_ends_before_next_page(owner: Client) -> None:
    shown = make_fiction("Truyện hiện CANARY-PRIVATE", nsfw=True)
    locked = make_fiction("Truyện khóa CANARY-PRIVATE", nsfw=True)
    _trash(shown, at=T0)
    _trash(locked, at=T0 + timedelta(minutes=1))

    # Control: with the PIN still open, the next page displays the restored NSFW name.
    unlock(owner)
    listing = owner.get(TRASH_URL).content.decode()
    res = owner.post(RESTORE_URL, _row_form(listing, action=RESTORE_URL, item_id=shown.pk))
    assert res.status_code == 302
    after_unlocked = owner.get(TRASH_URL).content.decode()
    assert "Đã khôi phục “Truyện hiện CANARY-PRIVATE”." in after_unlocked

    # Lock before following the redirect: neither /admin/trash/ nor /privacy/unlock/ leaks the name.
    res = owner.post(RESTORE_URL, _row_form(after_unlocked, action=RESTORE_URL, item_id=locked.pk))
    assert res.status_code == 302
    lock_in_another_tab(owner)
    for path in (TRASH_URL, "/privacy/unlock/"):
        html = owner.get(path).content.decode()
        assert "CANARY-PRIVATE" not in html, path
        assert "Truyện khóa" not in html, path


@pytest.mark.parametrize("change", ["added", "edited"])
@pytest.mark.parametrize("action", ["single", "empty"])
def test_delete_questions_detect_chapter_changes_and_retry_succeeds(
    owner: Client, change: str, action: str
) -> None:
    story = make_fiction("Truyện có chương")
    chapter = add_chapter(
        story.pk,
        mode=PUBLIC,
        volume=None,
        kind=ChapterKind.CHAPTER,
        number=Decimal("5"),
        marked=True,
        note="Ghi chú cũ",
    )
    _trash(story, at=T0)
    story.refresh_from_db()
    rev_before = story.rev

    listing = owner.get(TRASH_URL).content.decode()
    if action == "single":
        q_html = owner.post(
            CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=story.pk)
        ).content.decode()
        submit_url, submit_form = DELETE_URL, _delete_submit_form(q_html)
        stale_text, done_text = ITEM_STALE_TEXT, "Đã xóa hẳn."
    else:
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
        submit_url, submit_form = EMPTY_URL, _empty_submit_form(q_html)
        stale_text, done_text = TRASH_STALE_TEXT, "Đã dọn thùng rác."

    # Simulate a received chapter write from the other machine where the story is still live:
    # the story's own rev does not change, only the chapter row changes.
    if change == "added":
        Chapter.objects.create(
            story=story,
            volume=0,
            kind=ChapterKind.CHAPTER,
            number=Decimal("12"),
            marked=True,
            note="Chương mới từ máy kia",
        )
    else:
        Chapter.objects.filter(pk=chapter.pk).update(note="Ghi chú mới từ máy kia", rev=new_id())
    story.refresh_from_db()
    assert story.rev == rev_before

    # The open question refuses and deletes nothing.
    refused = owner.post(submit_url, submit_form, follow=True)
    assert stale_text in refused.content.decode()
    assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=False).exists()
    assert Chapter.objects.filter(story=story).exists()

    # Asked again, the fresh question token matches and deletes the story and its chapters.
    listing = owner.get(TRASH_URL).content.decode()
    if action == "single":
        q_html = owner.post(
            CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=story.pk)
        ).content.decode()
        done = owner.post(DELETE_URL, _delete_submit_form(q_html), follow=True)
    else:
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
        done = owner.post(EMPTY_URL, _empty_submit_form(q_html), follow=True)
    assert done_text in done.content.decode()
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Chapter.objects.filter(story_id=story.pk).exists()


@pytest.mark.parametrize("action", ["single", "empty"])
def test_hidden_dependent_change_does_not_mark_public_delete_stale(
    owner: Client, action: str
) -> None:
    person = make_person("Tác giả thường")
    hidden_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    credit = add_credit(
        hidden_story.pk,
        person_id=person.pk,
        role=CreditRole.AUTHOR,
        mode=PRIVATE,
    )
    _trash(person, at=T0)

    # Without the PIN: changing the credit on the NSFW story does not affect the PUBLIC answer.
    listing = owner.get(TRASH_URL).content.decode()
    if action == "single":
        q_html = owner.post(
            CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=person.pk)
        ).content.decode()
        submit_url, submit_form, done_text = DELETE_URL, _delete_submit_form(q_html), "Đã xóa hẳn."
    else:
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
        submit_url, submit_form, done_text = (
            EMPTY_URL,
            _empty_submit_form(q_html),
            "Đã dọn thùng rác.",
        )

    Credit.objects.filter(pk=credit.pk).update(position=2, rev=new_id())

    done = owner.post(submit_url, submit_form, follow=True)
    html = done.content.decode()
    assert done_text in html
    assert "vừa thay đổi" not in html
    assert "CANARY-PRIVATE" not in html
    assert not Entry.objects.filter(pk=person.pk).exists()


@pytest.mark.parametrize("action", ["single", "empty"])
def test_hidden_dependent_change_marks_private_delete_stale(owner: Client, action: str) -> None:
    person = make_person("Tác giả mở PIN")
    hidden_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    credit = add_credit(
        hidden_story.pk,
        person_id=person.pk,
        role=CreditRole.AUTHOR,
        mode=PRIVATE,
    )
    _trash(person, at=T0)

    unlock(owner)
    listing = owner.get(TRASH_URL).content.decode()
    if action == "single":
        q_html = owner.post(
            CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=person.pk)
        ).content.decode()
        submit_url, submit_form, stale_text = (
            DELETE_URL,
            _delete_submit_form(q_html),
            ITEM_STALE_TEXT,
        )
    else:
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
        submit_url, submit_form, stale_text = (
            EMPTY_URL,
            _empty_submit_form(q_html),
            TRASH_STALE_TEXT,
        )

    Credit.objects.filter(pk=credit.pk).update(position=2, rev=new_id())

    refused = owner.post(submit_url, submit_form, follow=True)
    assert stale_text in refused.content.decode()
    assert Entry.objects.filter(pk=person.pk, deleted_at__isnull=False).exists()


# --- Second kind registered only in the test ------------------------------------------


@dataclass
class _FakeItem:
    id: UUID
    name: str
    deleted_at: datetime
    rev: UUID = field(default_factory=new_id)
    nsfw: bool = False
    refuse_purge: bool = False


class _FakeTrashKind:
    """A test-only TrashKind with in-memory items to test multi-kind merge, paging,
    filtering, actions, empty-all atomicity, and an empty kind."""

    def __init__(self, key: str, label: str, items: list[_FakeItem] | None = None) -> None:
        self.key = key
        self.label = label
        self.delete_texts: trash_kinds.DeleteTexts | None = None
        self.items: dict[UUID, _FakeItem] = {item.id: item for item in (items or [])}
        self.restored: list[UUID] = []
        self.purged: list[UUID] = []
        self.requested_limits: list[int] = []
        self.fail_on_empty = False

    def _visible(self, *, mode: PrivacyMode) -> list[_FakeItem]:
        if mode is PrivacyMode.PRIVATE:
            return list(self.items.values())
        return [item for item in self.items.values() if not item.nsfw]

    def _token_of(self, item: _FakeItem) -> str:
        raw = json.dumps([str(item.id), str(item.rev), str(item.nsfw)], separators=(",", ":"))
        return sha256(raw.encode("utf-8")).hexdigest()

    def _line(self, item: _FakeItem) -> trash_kinds.TrashLine:
        return trash_kinds.TrashLine(
            source=self.key,
            id=item.id,
            name=item.name,
            kind_label=self.label,
            deleted_at=item.deleted_at,
            token=self._token_of(item),
        )

    def present_kinds(self, *, mode: PrivacyMode) -> Sequence[tuple[str, str]]:
        return ((self.key, self.label),) if self._visible(mode=mode) else ()

    def count(self, *, mode: PrivacyMode, kind: str | None = None) -> int:
        if kind is not None and kind != self.key:
            return 0
        return len(self._visible(mode=mode))

    def list_lines(
        self, *, mode: PrivacyMode, limit: int, kind: str | None = None
    ) -> list[trash_kinds.TrashLine]:
        self.requested_limits.append(limit)
        if kind is not None and kind != self.key:
            return []
        ordered = sorted(
            self._visible(mode=mode),
            key=lambda item: (item.deleted_at, item.id),
            reverse=True,
        )
        return [self._line(item) for item in ordered[:limit]]

    def get_line(self, item_id: UUID, *, mode: PrivacyMode) -> trash_kinds.TrashLine | None:
        item = self.items.get(item_id)
        if item is None or (item.nsfw and mode is not PrivacyMode.PRIVATE):
            return None
        return self._line(item)

    def purge_token(self, item_id: UUID, *, mode: PrivacyMode) -> str | None:
        line = self.get_line(item_id, mode=mode)
        return None if line is None else line.token

    def summary(self, *, mode: PrivacyMode) -> trash_kinds.TrashSummary:
        visible = sorted(self._visible(mode=mode), key=lambda item: str(item.id))
        parts = [[str(item.id), str(item.rev), str(item.nsfw)] for item in visible]
        digest = sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()
        return trash_kinds.TrashSummary(count=len(visible), token=digest)

    def restore(self, item_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
        del now
        if self.get_line(item_id, mode=mode) is None:
            raise EntryNotFound
        self.items.pop(item_id)
        self.restored.append(item_id)

    def purge(self, item_id: UUID, *, mode: PrivacyMode) -> None:
        item = self.items.get(item_id)
        if item is None or (item.nsfw and mode is not PrivacyMode.PRIVATE):
            raise EntryNotFound
        if item.refuse_purge:
            raise _GuardRefusal
        self.items.pop(item_id)
        self.purged.append(item_id)

    def empty(self, *, mode: PrivacyMode, only_nsfw: bool = False) -> int:
        if self.fail_on_empty:
            raise RuntimeError("boom during empty")
        refused = 0
        for item in list(self._visible(mode=mode)):
            if only_nsfw and not item.nsfw:
                continue
            if item.refuse_purge:
                refused += 1
                continue
            self.items.pop(item.id)
            self.purged.append(item.id)
        return refused


@contextmanager
def _with_extra_kinds(*extra: trash_kinds.TrashKind) -> Iterator[None]:
    saved = dict(trash_kinds._REGISTRY)
    for kind in extra:
        trash_kinds.register(kind)
    try:
        yield
    finally:
        trash_kinds._REGISTRY.clear()
        trash_kinds._REGISTRY.update(saved)


def test_second_kind_merged_filtered_restored_deleted_emptied_and_empty_kind(
    owner: Client,
) -> None:
    story_old = make_fiction("Truyện cũ")
    story_new = make_fiction("Truyện mới")
    _trash(story_old, at=T0)
    _trash(story_new, at=T0 + timedelta(minutes=2))

    pic_mid = _FakeItem(id=new_id(), name="Ảnh giữa", deleted_at=T0 + timedelta(minutes=1))
    pic_top = _FakeItem(id=new_id(), name="Ảnh mới nhất", deleted_at=T0 + timedelta(minutes=3))
    pic_kind = _FakeTrashKind("test.picture", "Ảnh thử", [pic_mid, pic_top])
    empty_kind = _FakeTrashKind("test.empty", "Loại rỗng", [])

    with _with_extra_kinds(pic_kind, empty_kind):
        # Merged order: newest deletion first across both kinds; empty kind absent from "Loại".
        html = owner.get(TRASH_URL).content.decode()
        assert _table_row_ids(html) == [
            str(pic_top.id),
            str(story_new.pk),
            str(pic_mid.id),
            str(story_old.pk),
        ]
        assert 'value="test.picture"' in html
        assert "Ảnh thử" in html
        assert 'value="test.empty"' not in html
        assert "Loại rỗng" not in html
        assert pic_kind.requested_limits[-1] == 100

        # Filtering by the second kind shows only its lines.
        only_pics = owner.get(f"{TRASH_URL}?kind=test.picture").content.decode()
        assert _table_row_ids(only_pics) == [str(pic_top.id), str(pic_mid.id)]

        # Restore one from the second kind.
        res = owner.post(
            RESTORE_URL, _row_form(html, action=RESTORE_URL, item_id=pic_top.id), follow=True
        )
        assert "Đã khôi phục “Ảnh mới nhất”." in res.content.decode()
        assert pic_kind.restored == [pic_top.id]

        # Delete one from the second kind.
        html = owner.get(TRASH_URL).content.decode()
        q_html = owner.post(
            CONFIRM_DELETE_URL, _row_form(html, action=CONFIRM_DELETE_URL, item_id=pic_mid.id)
        ).content.decode()
        assert (
            "Xóa hẳn “Ảnh giữa” (Ảnh thử)? Mọi thứ thuộc về nó cũng mất, không lấy lại được."
            in q_html
        )
        done = owner.post(DELETE_URL, _delete_submit_form(q_html), follow=True).content.decode()
        assert "Đã xóa hẳn." in done
        assert pic_kind.purged == [pic_mid.id]

        # Add another item to second kind and empty both kinds together.
        pic_more = _FakeItem(id=new_id(), name="Ảnh dọn", deleted_at=T0 + timedelta(minutes=4))
        pic_kind.items[pic_more.id] = pic_more
        html = owner.get(TRASH_URL).content.decode()
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(html)).content.decode()
        assert (
            "Xóa hẳn cả 3 mục đang hiện trong Thùng rác (mọi trang)? "
            "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
        )
        confirm_form = _empty_submit_form(q_html)

        # If the second kind changes meanwhile, NOTHING in EITHER kind is deleted (all or nothing).
        pic_more.rev = new_id()
        stale = owner.post(EMPTY_URL, confirm_form, follow=True).content.decode()
        assert TRASH_STALE_TEXT in stale
        assert Entry.objects.filter(deleted_at__isnull=False).count() == 2
        assert pic_more.id in pic_kind.items

        # Re-open question and confirm: both kinds are emptied together.
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(html)).content.decode()
        emptied = owner.post(EMPTY_URL, _empty_submit_form(q_html), follow=True).content.decode()
        assert "Đã dọn thùng rác." in emptied
        assert Entry.objects.filter(deleted_at__isnull=False).count() == 0
        assert pic_kind.items == {}


def test_multikind_paging_requests_at_most_end_of_asked_page(owner: Client) -> None:
    for i in range(120):
        entry = make_entry(kind="fiction.fiction")
        _trash(entry, at=T0 + timedelta(seconds=i * 2))

    fake_items = [
        _FakeItem(id=new_id(), name=f"Ảnh {i}", deleted_at=T0 + timedelta(seconds=i * 2 + 1))
        for i in range(120)
    ]
    pic_kind = _FakeTrashKind("test.picture", "Ảnh thử", fake_items)

    with _with_extra_kinds(pic_kind):
        page1 = owner.get(TRASH_URL).content.decode()
        assert len(_table_row_ids(page1)) == 100
        assert pic_kind.requested_limits == [100]

        page2 = owner.get(f"{TRASH_URL}?page=2").content.decode()
        assert len(_table_row_ids(page2)) == 100
        assert pic_kind.requested_limits == [100, 200]


def test_empty_trash_rolls_back_entries_if_another_kind_fails_mid_transaction(
    owner: Client,
) -> None:
    story = make_fiction("Truyện rollback")
    _trash(story, at=T0)
    pic = _FakeItem(id=new_id(), name="Ảnh lỗi", deleted_at=T0 + timedelta(minutes=1))
    # Key sorts AFTER "entry" so entries empty first, then this kind raises.
    failing_kind = _FakeTrashKind("z_failing", "Loại lỗi", [pic])
    failing_kind.fail_on_empty = True

    with _with_extra_kinds(failing_kind):
        listing = owner.get(TRASH_URL).content.decode()
        q_html = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
        with pytest.raises(RuntimeError, match="boom during empty"):
            owner.post(EMPTY_URL, _empty_submit_form(q_html))

    # The entry deletion rolled back with the transaction.
    assert Entry.objects.filter(pk=story.pk, deleted_at__isnull=False).exists()


def test_missing_page_mode_fails_closed_and_malformed_or_empty_posts_stay_safe(
    owner: Client,
) -> None:
    pub = make_fiction("Truyện lọc lại")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    _trash(pub, at=T0)
    _trash(hidden, at=T0 + timedelta(minutes=1))

    # Unlocked session posting WITHOUT pv_mode fails closed to PUBLIC and ignores NSFW entry.
    unlock(owner)
    missing_mode = owner.post(
        RESTORE_URL,
        {"trash_kind": "entry", "id": str(hidden.pk), "pv_state": record_token((hidden,))},
        follow=True,
    )
    assert ITEM_STALE_TEXT in missing_mode.content.decode()
    assert Entry.objects.filter(pk=hidden.pk, deleted_at__isnull=False).exists()

    # Malformed id / unknown trash_kind in every row action answers with stale text, never 500.
    for url in (RESTORE_URL, CONFIRM_DELETE_URL, DELETE_URL):
        for bad in (
            {"pv_mode": "PUBLIC", "trash_kind": "entry", "id": "not-a-uuid", "pv_state": "x"},
            {"pv_mode": "PUBLIC", "trash_kind": "unknown", "id": str(pub.pk), "pv_state": "x"},
        ):
            res = owner.post(url, bad, follow=True)
            assert res.status_code == 200, (url, bad)
            assert ITEM_STALE_TEXT in res.content.decode(), (url, bad)

    # Restoring from a filtered list returns to that filtered list.
    filtered = owner.get(f"{TRASH_URL}?kind=fiction.fiction").content.decode()
    res = owner.post(RESTORE_URL, _row_form(filtered, action=RESTORE_URL, item_id=pub.pk))
    assert res.status_code == 302
    assert res["Location"] == f"{TRASH_URL}?kind=fiction.fiction"

    # Clicking "Dọn thùng rác" after another tab emptied everything answers with trash-stale text.
    services.purge_entry(hidden.pk, mode=PRIVATE)
    empty_ask = owner.post(CONFIRM_EMPTY_URL, {"pv_mode": "PRIVATE"}, follow=True)
    assert empty_ask.status_code == 200
    assert TRASH_STALE_TEXT in empty_ask.content.decode()


def test_without_media_registered_trash_questions_have_no_google_drive_text(owner: Client) -> None:
    story = make_fiction("Truyện không media")
    _trash(story, at=T0)
    saved = dict(trash_kinds._REGISTRY)
    trash_kinds._REGISTRY.clear()
    trash_kinds._REGISTRY[trash_kinds.ENTRY_TRASH_KEY] = saved[trash_kinds.ENTRY_TRASH_KEY]
    try:
        listing = owner.get(TRASH_URL).content.decode()
        q_one = owner.post(
            CONFIRM_DELETE_URL, _row_form(listing, action=CONFIRM_DELETE_URL, item_id=story.pk)
        ).content.decode()
        assert (
            "Xóa hẳn “Truyện không media” (Truyện)? Mọi thứ thuộc về nó cũng mất, "
            "không lấy lại được." in q_one
        )
        assert "Google Drive" not in q_one

        q_all = owner.post(CONFIRM_EMPTY_URL, _empty_confirm_form(listing)).content.decode()
        assert (
            "Xóa hẳn cả 1 mục đang hiện trong Thùng rác (mọi trang)? Không lấy lại được." in q_all
        )
        assert "Google Drive" not in q_all
    finally:
        trash_kinds._REGISTRY.clear()
        trash_kinds._REGISTRY.update(saved)
