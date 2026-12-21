"""Stale admin change forms save nothing (docs/modules/vault.md → A form opened before a change)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from django.test import Client

from apps.collection import services as collection_services
from apps.collection.models import Collection
from apps.collection.tests.factories import make_collection
from apps.feed import services as feed_services
from apps.feed.adapters import FetchAnswer
from apps.feed.models import FetchState, Source
from apps.feed.tests.factories import FakeFetcher, rss, rss_item
from apps.feed.tests.factories import source as make_source
from apps.fiction import services as fiction_services
from apps.fiction.models import Fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.finance import services as finance_services
from apps.finance.models import Category, LedgerEntry, LedgerFlow
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.knowledge import services as knowledge_services
from apps.knowledge.models import Note
from apps.knowledge.tests.factories import make_note
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import configure_drive, private_picture, upload
from apps.people import services as people_services
from apps.people.models import (
    Credit,
    CreditRole,
    FollowDecision,
    FollowStatus,
    Platform,
    Relationship,
)
from apps.people.tests.factories import make_account, make_person
from apps.sync import services as sync_services
from apps.sync.tests.fakes import FakeCipher, FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, item, record_now, with_rev
from apps.vault import services as vault
from apps.vault.models import (
    ENTRY_ENTITY,
    Country,
    Currency,
    Entry,
    Language,
    SyncChange,
    Tag,
    TagGroup,
)
from apps.vault.selectors import ReferenceList
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import change_token, form_token, make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
STALE_TEXT = (
    "Mục này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa lưu gì. Mở lại mục này ở tab mới để xem bản mới nhất, chép phần vừa sửa "
    "sang đó rồi lưu."
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _token_name() -> str:
    from apps.vault.admin_kit import STALE_CHECK_FIELD

    return STALE_CHECK_FIELD


def _assert_stale_refusal(
    response: Any,
    *,
    typed_text: str | None = None,
    typed_fields: dict[str, object] | None = None,
    old_token: str | None,
    changes_before: int,
) -> None:
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert STALE_TEXT in form.non_field_errors()
    html = response.content.decode()
    assert STALE_TEXT in html
    if typed_text is not None:
        assert typed_text in html
    for field_name, expected in (typed_fields or {}).items():
        assert form[field_name].value() == expected
    token_field = _token_name()
    rendered_value = form[token_field].value()
    if old_token is None:
        assert not rendered_value
    else:
        assert rendered_value == old_token
        assert f'value="{old_token}"' in html
    assert SyncChange.objects.count() == changes_before


# --- add forms have no token; missing / malformed token on change is stale ------------


@pytest.mark.parametrize(
    "add_url",
    [
        "/admin/knowledge/note/add/",
        "/admin/fiction/fiction/add/",
        "/admin/collection/collection/add/",
        "/admin/finance/category/add/",
        "/admin/finance/ledgerentry/add/",
        "/admin/vault/tag/add/",
        "/admin/vault/taggroup/add/",
        "/admin/people/platform/add/",
        "/admin/media/media/add/",
    ],
)
def test_add_forms_carry_no_stale_token(owner: Client, add_url: str) -> None:
    response = owner.get(add_url)
    assert response.status_code == 200
    token_field = _token_name()
    assert token_field not in response.content.decode()
    if "adminform" in response.context:
        assert token_field not in response.context["adminform"].form.fields


@pytest.mark.parametrize("bad_token", [None, "", "not-a-valid-sha256", "mã-hỏng"])
def test_missing_or_malformed_token_on_change_is_stale(
    owner: Client, bad_token: str | None
) -> None:
    note = make_note("Tiêu đề gốc", body="Nội dung gốc")
    url = f"/admin/knowledge/note/{note.pk}/change/"
    data: dict[str, Any] = {
        "name": "Tiêu đề gốc",
        "body": "Chữ vừa gõ",
        "nsfw": "",
        "sensitivity_override": "",
    }
    if bad_token is not None:
        data[_token_name()] = bad_token
    before = SyncChange.objects.count()

    response = owner.post(url, data)

    _assert_stale_refusal(
        response, typed_text="Chữ vừa gõ", old_token=bad_token, changes_before=before
    )
    note.refresh_from_db()
    assert note.body == "Nội dung gốc"


# --- per kind of form: another edit between opening and saving ------------------------


def test_stale_entry_form_saves_nothing(owner: Client) -> None:
    note = make_note("Ghi chú gốc", body="Nội dung ban đầu")
    url = f"/admin/knowledge/note/{note.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    knowledge_services.update_note(
        note.pk, mode=PRIVATE, now=T0, changes={"body": "Sửa từ tab khác"}
    )
    before = SyncChange.objects.count()

    response = owner.post(url, {**token, "name": "Ghi chú gốc", "body": "Bản gõ mới của tab cũ"})

    _assert_stale_refusal(
        response,
        typed_text="Bản gõ mới của tab cũ",
        old_token=old_value,
        changes_before=before,
    )
    assert Note.objects.get(pk=note.pk).body == "Sửa từ tab khác"


def test_stale_fiction_form_saves_nothing(owner: Client) -> None:
    story = make_fiction("Truyện gốc")
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    fiction_services.update_fiction(
        story.pk, mode=PRIVATE, now=T0, changes={"review": "Nhận xét từ tab khác"}
    )
    before = SyncChange.objects.count()

    response = owner.post(
        url,
        {
            **token,
            "format": story.format,
            "review": "Nhận xét gõ ở tab cũ",
        },
    )

    _assert_stale_refusal(
        response,
        typed_text="Nhận xét gõ ở tab cũ",
        old_token=old_value,
        changes_before=before,
    )
    assert Fiction.objects.get(pk=story.pk).review == "Nhận xét từ tab khác"


def test_stale_category_form_saves_nothing(owner: Client) -> None:
    cat = make_category("Ăn uống")
    url = f"/admin/finance/category/{cat.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    finance_services.update_category(cat.pk, mode=PRIVATE, changes={"name": "Ăn trưa"})
    before = SyncChange.objects.count()

    response = owner.post(url, {**token, "name": "Cà phê chiều", "parent": ""})

    _assert_stale_refusal(
        response, typed_text="Cà phê chiều", old_token=old_value, changes_before=before
    )
    assert Category.objects.get(pk=cat.pk).name == "Ăn trưa"


def test_stale_ledger_entry_form_saves_nothing(owner: Client) -> None:
    wallet = make_wallet()
    cat = make_category("Ăn uống")
    ledger = book(wallet, cat, "25000", occurred_on=date(2026, 12, 13))
    url = f"/admin/finance/ledgerentry/{ledger.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    finance_services.update_ledger_entry(
        ledger.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "Ghi chú tab khác"}
    )
    before = SyncChange.objects.count()

    response = owner.post(
        url,
        {
            **token,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(wallet.pk),
            "amount": "30000",
            "category": str(cat.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "2026-12-13",
            "note": "Ghi chú tab cũ",
        },
    )

    _assert_stale_refusal(
        response, typed_text="Ghi chú tab cũ", old_token=old_value, changes_before=before
    )
    assert LedgerEntry.objects.get(pk=ledger.pk).note == "Ghi chú tab khác"


def test_stale_media_form_saves_nothing(
    owner: Client, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_drive(settings, tmp_path / "drive", monkeypatch)
    story = make_fiction("Truyện có ảnh")
    [one, two] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=private_picture())],
        private=False,
    )
    url = f"/admin/media/media/{two.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    media_services.set_private(two.pk, mode=PRIVATE, private=True)
    before = SyncChange.objects.count()

    response = owner.post(url, {**token, "is_primary": "on"})

    _assert_stale_refusal(
        response,
        typed_fields={"is_primary": True, "is_private": False},
        old_token=old_value,
        changes_before=before,
    )
    two.refresh_from_db()
    assert (two.is_primary, two.is_private) == (False, True)
    one.refresh_from_db()
    assert one.is_primary


def test_stale_tag_and_tag_group_forms_save_nothing(owner: Client) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm gốc")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag gốc")

    group_url = f"/admin/vault/taggroup/{group.pk}/change/"
    group_token = change_token(owner, group_url)
    vault.update_group(
        group.pk, mode=PRIVATE, name="Nhóm tab khác", single_choice=False, position=2
    )
    before = SyncChange.objects.count()
    response = owner.post(group_url, {**group_token, "name": "Nhóm tab cũ", "position": "5"})
    _assert_stale_refusal(
        response,
        typed_text="Nhóm tab cũ",
        old_token=group_token[_token_name()],
        changes_before=before,
    )
    assert TagGroup.objects.get(pk=group.pk).name == "Nhóm tab khác"

    tag_url = f"/admin/vault/tag/{tag.pk}/change/"
    tag_token = change_token(owner, tag_url)
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag Tab Khác")
    before = SyncChange.objects.count()
    response = owner.post(tag_url, {**tag_token, "name": "Tag Tab Cũ"})
    _assert_stale_refusal(
        response,
        typed_text="Tag Tab Cũ",
        old_token=tag_token[_token_name()],
        changes_before=before,
    )
    assert Tag.objects.get(pk=tag.pk).name == "Tag Tab Khác"


@pytest.mark.parametrize(
    ("model", "kind", "code", "admin_path"),
    [
        (Country, ReferenceList.COUNTRY, "VN", "/admin/vault/country/"),
        (Language, ReferenceList.LANGUAGE, "vi", "/admin/vault/language/"),
        (Currency, ReferenceList.CURRENCY, "VND", "/admin/vault/currency/"),
    ],
)
def test_stale_reference_forms_save_nothing(
    owner: Client, model: type[Any], kind: ReferenceList, code: str, admin_path: str
) -> None:
    row = model.objects.get(code=code)
    url = f"{admin_path}{row.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    vault.rename_reference(kind, row.pk, mode=PRIVATE, name_vi="Tên tab khác", name_en=row.name_en)
    before = SyncChange.objects.count()

    response = owner.post(
        url, {**token, "name_vi": "Tên tab cũ", "name_en": row.name_en, "common": "on"}
    )

    _assert_stale_refusal(
        response, typed_text="Tên tab cũ", old_token=old_value, changes_before=before
    )
    row.refresh_from_db()
    assert row.name_vi == "Tên tab khác"


def test_stale_people_record_forms_save_nothing(owner: Client) -> None:
    a, b = make_person("Người A"), make_person("Người B")
    story = make_fiction("Truyện có credit")
    rel = people_services.add_relationship(a.pk, mode=PRIVATE, other_id=b.pk, kind="friend")
    credit = people_services.add_credit(
        story.pk, mode=PRIVATE, person_id=a.pk, role=CreditRole.AUTHOR
    )
    platform = people_services.create_platform(mode=PRIVATE, name="Nền tảng gốc")
    account = make_account("Kênh thử", handle="kenhthu")
    decision = people_services.add_decision(
        account.pk, mode=PRIVATE, now=T0, status=FollowStatus.CONSIDERING, reason="Lý do gốc"
    )

    rel_url = f"/admin/people/relationship/{rel.pk}/change/"
    rel_token = change_token(owner, rel_url)
    people_services.update_relationship(rel.pk, mode=PRIVATE, changes={"description": "Tab khác"})
    before = SyncChange.objects.count()
    resp = owner.post(
        rel_url, {**rel_token, "kind": "friend", "in_contact": "on", "description": "Tab cũ"}
    )
    _assert_stale_refusal(
        resp, typed_text="Tab cũ", old_token=rel_token[_token_name()], changes_before=before
    )
    assert Relationship.objects.get(pk=rel.pk).description == "Tab khác"

    credit_url = f"/admin/people/credit/{credit.pk}/change/"
    credit_token = change_token(owner, credit_url)
    people_services.update_credit(credit.pk, mode=PRIVATE, changes={"role": CreditRole.ARTIST})
    before = SyncChange.objects.count()
    resp = owner.post(credit_url, {**credit_token, "role": CreditRole.OTHER, "character": ""})
    _assert_stale_refusal(
        resp,
        typed_fields={"role": CreditRole.OTHER},
        old_token=credit_token[_token_name()],
        changes_before=before,
    )
    assert Credit.objects.get(pk=credit.pk).role == CreditRole.ARTIST

    plat_url = f"/admin/people/platform/{platform.pk}/change/"
    plat_token = change_token(owner, plat_url)
    people_services.rename_platform(platform.pk, mode=PRIVATE, name="Nền tảng tab khác")
    before = SyncChange.objects.count()
    resp = owner.post(plat_url, {**plat_token, "name": "Nền tảng tab cũ"})
    _assert_stale_refusal(
        resp,
        typed_text="Nền tảng tab cũ",
        old_token=plat_token[_token_name()],
        changes_before=before,
    )
    assert Platform.objects.get(pk=platform.pk).name == "Nền tảng tab khác"

    dec_url = f"/admin/people/followdecision/{decision.pk}/change/"
    dec_token = change_token(owner, dec_url)
    people_services.update_decision(
        decision.pk, mode=PRIVATE, now=T0, changes={"reason": "Lý do tab khác"}
    )
    before = SyncChange.objects.count()
    resp = owner.post(
        dec_url,
        {
            **dec_token,
            "status": FollowStatus.FOLLOWED,
            "decided_on": str(decision.decided_on),
            "reason": "Lý do tab cũ",
            "seen_at": "",
        },
    )
    _assert_stale_refusal(
        resp, typed_text="Lý do tab cũ", old_token=dec_token[_token_name()], changes_before=before
    )
    assert FollowDecision.objects.get(pk=decision.pk).reason == "Lý do tab khác"


# --- sync apply and hides stamped without a new rev -----------------------------------


def test_sync_apply_between_opening_and_saving_makes_form_stale(
    owner: Client, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.sync import adapters as sync_adapters

    sync_dir = tmp_path / "drive"
    settings.SYNC_DIR = sync_dir
    keys = FakeKeys()
    keys.set(SECRET)
    monkeypatch.setattr(sync_adapters, "keys", keys)
    monkeypatch.setattr(sync_adapters, "cipher", FakeCipher())
    sync_services.set_machine_name("desktop")

    note = make_note("Ghi chú đồng bộ", body="Bản ban đầu")
    url = f"/admin/knowledge/note/{note.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]

    record = record_now(ENTRY_ENTITY, note.pk)
    assert record is not None
    rev = new_id()
    record["module"]["row"]["body"] = "Nội dung từ máy kia"
    deliver(
        sync_dir / sync_adapters.FOLDER_NAME,
        [item(ENTRY_ENTITY, note.pk, base=note.rev, rev=rev, record=with_rev(record, rev))],
    )
    assert sync_services.apply_received(now=NOW) == 1
    before = SyncChange.objects.count()

    response = owner.post(url, {**token, "name": "Ghi chú đồng bộ", "body": "Bản gõ trên tab cũ"})

    _assert_stale_refusal(
        response, typed_text="Bản gõ trên tab cũ", old_token=old_value, changes_before=before
    )
    assert Note.objects.get(pk=note.pk).body == "Nội dung từ máy kia"


@pytest.mark.parametrize(
    "stamp",
    [
        {"nsfw": True},
        {"sensitivity_override": Sensitivity.PRIVATE},
    ],
)
def test_hide_stamped_without_new_rev_makes_entry_form_stale_and_hide_stays(
    owner: Client, stamp: dict[str, Any]
) -> None:
    note = make_note("Ghi chú CANARY-PRIVATE", body="Ban đầu")
    url = f"/admin/knowledge/note/{note.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    original_rev = note.rev

    # Simulate a provisional hide stamped by sync without changing rev.
    Entry.objects.filter(pk=note.pk).update(**stamp)
    before = SyncChange.objects.count()

    response = owner.post(
        url,
        {
            **token,
            "name": "Ghi chú CANARY-PRIVATE",
            "body": "Nội dung gõ trước khi bị ẩn",
            "nsfw": "",
            "sensitivity_override": "",
        },
    )

    _assert_stale_refusal(
        response,
        typed_text="Nội dung gõ trước khi bị ẩn",
        old_token=old_value,
        changes_before=before,
    )
    note.refresh_from_db()
    assert note.rev == original_rev
    assert note.body == "Ban đầu"
    for field, expected in stamp.items():
        assert getattr(note, field) == expected


def test_hide_stamped_without_new_rev_makes_media_form_stale_and_hide_stays(
    owner: Client, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_drive(settings, tmp_path / "drive", monkeypatch)
    story = make_fiction("Truyện có ảnh CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    assert photo.is_primary
    assert not photo.is_private
    url = f"/admin/media/media/{photo.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    original_rev = photo.rev

    # Simulate a provisional hide stamped by sync without changing rev.
    Media.objects.filter(pk=photo.pk).update(is_private=True, is_primary=False)
    before = SyncChange.objects.count()

    response = owner.post(url, {**token, "is_primary": "on"})

    _assert_stale_refusal(
        response,
        typed_fields={"is_primary": True, "is_private": False},
        old_token=old_value,
        changes_before=before,
    )
    photo.refresh_from_db()
    assert (photo.rev, photo.is_private, photo.is_primary) == (original_rev, True, False)


# --- name, tag and favourite changes count --------------------------------------------


@pytest.mark.parametrize("change", ["name", "tag", "favorite"])
def test_name_tag_and_favorite_changes_make_entry_form_stale(owner: Client, change: str) -> None:
    note = make_note("Tiêu đề cũ", body="Nội dung cũ")
    url = f"/admin/knowledge/note/{note.pk}/change/"
    token = change_token(owner, url)
    old_value = token[_token_name()]
    if change == "name":
        vault.rename_entry(note.pk, mode=PRIVATE, now=T0, text="Tiêu đề đổi ở tab khác")
    elif change == "tag":
        tag = Tag.objects.get(name="HE")
        vault.tag_entry(note.pk, tag.pk, mode=PRIVATE, now=T0)
    else:
        vault.set_favorite(note.pk, mode=PRIVATE, now=T0, favorite=True)
    before = SyncChange.objects.count()

    response = owner.post(url, {**token, "name": "Tiêu đề cũ", "body": "Bản gõ ở tab cũ"})

    _assert_stale_refusal(
        response, typed_text="Bản gõ ở tab cũ", old_token=old_value, changes_before=before
    )
    assert Note.objects.get(pk=note.pk).body == "Nội dung cũ"


# --- saving twice with "Lưu và tiếp tục chỉnh sửa" works ------------------------------


def test_saving_twice_with_save_and_continue_editing_works(owner: Client) -> None:
    note = make_note("Tiêu đề ban đầu", body="Lần 0")
    url = f"/admin/knowledge/note/{note.pk}/change/"

    first_token = change_token(owner, url)
    first_save = owner.post(
        url,
        {**first_token, "name": "Tiêu đề ban đầu", "body": "Lần 1", "_continue": "1"},
        follow=True,
    )
    assert first_save.status_code == 200
    assert Note.objects.get(pk=note.pk).body == "Lần 1"

    second_token = form_token(first_save)
    assert second_token != first_token
    second_save = owner.post(
        url,
        {**second_token, "name": "Tiêu đề ban đầu", "body": "Lần 2", "_continue": "1"},
        follow=True,
    )
    assert second_save.status_code == 200
    assert Note.objects.get(pk=note.pk).body == "Lần 2"


# --- a feed fetch does not make its source stale --------------------------------------


def test_feed_fetch_does_not_make_its_source_form_stale(owner: Client) -> None:
    feed_url = "https://stale-feed.test/rss"
    feed_source = make_source(name="Nguồn thử", url=feed_url)
    url = f"/admin/feed/source/{feed_source.pk}/change/"
    token = change_token(owner, url)

    fetcher = FakeFetcher(
        {feed_url: FetchAnswer(200, rss(rss_item("item-1", url="https://stale-feed.test/1")))}
    )
    run = feed_services.fetch_sources(
        [feed_source.pk],
        mode=PRIVATE,
        now=datetime(2026, 12, 14, 10, tzinfo=UTC),
        fetcher=fetcher,
    )
    assert fetcher.calls == [(feed_url, "", "")]
    assert len(run.results) == 1
    assert run.results[0].new_count == 1
    assert FetchState.objects.get(source=feed_source).new_count == 1

    response = owner.post(url, {**token, "name": "Nguồn đã đổi tên", "url": feed_url})
    assert response.status_code == 302
    assert Source.objects.get(pk=feed_source.pk).url == feed_url
    assert feed_source.names.get(is_primary=True).text == "Nguồn đã đổi tên"


# --- collection items: changed, added, removed or moved elsewhere ---------------------


@pytest.mark.parametrize("change", ["changed", "added", "removed", "moved"])
def test_collection_item_changes_make_collection_form_stale(owner: Client, change: str) -> None:
    col = make_collection("Bộ sưu tập gốc", description="Mô tả gốc")
    first = make_note("Mục một")
    second = make_note("Mục hai")
    item_one = collection_services.add_item(
        col.pk, mode=PRIVATE, entry_id=first.pk, note="Ghi chú 1"
    )
    item_two = collection_services.add_item(
        col.pk, mode=PRIVATE, entry_id=second.pk, note="Ghi chú 2"
    )
    url = f"/admin/collection/collection/{col.pk}/change/"
    page = owner.get(url)
    token = form_token(page)
    old_value = token[_token_name()]
    inline = page.context["inline_admin_formsets"][0].formset
    data: dict[str, Any] = {
        **token,
        "name": "Bộ sưu tập gốc",
        "description": "Mô tả vừa gõ ở tab cũ",
    }
    for hidden in inline.management_form.hidden_fields():
        data[hidden.html_name] = hidden.value()
    for form in inline.initial_forms:
        for field in form:
            if field.value() is not None and field.name not in ("entry", "DELETE"):
                data[field.html_name] = field.value()

    if change == "changed":
        collection_services.update_item(
            item_one.pk, mode=PRIVATE, changes={"note": "Ghi chú đổi ở tab khác"}
        )
    elif change == "added":
        third = make_note("Mục ba")
        collection_services.add_item(col.pk, mode=PRIVATE, entry_id=third.pk)
    elif change == "removed":
        collection_services.remove_item(item_two.pk, mode=PRIVATE)
    else:
        collection_services.reorder_items(col.pk, mode=PRIVATE, item_ids=[item_two.pk, item_one.pk])

    before = SyncChange.objects.count()
    response = owner.post(url, data)

    _assert_stale_refusal(
        response,
        typed_text="Mô tả vừa gõ ở tab cũ",
        old_token=old_value,
        changes_before=before,
    )
    assert Collection.objects.get(pk=col.pk).description == "Mô tả gốc"
