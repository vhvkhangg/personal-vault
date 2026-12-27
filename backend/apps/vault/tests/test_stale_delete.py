"""Stale and privacy-safe deletion for admin records without a trash
(docs/modules/vault.md → A form opened before a change)."""

from __future__ import annotations

import html as html_lib
import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import LogEntry
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.finance import services as finance_services
from apps.finance.models import Category, CategoryFlow, LedgerEntry, LedgerFlow, WalletType
from apps.finance.tests.factories import currency_id, make_category
from apps.knowledge.tests.factories import make_note
from apps.people import services as people_services
from apps.people.models import (
    Credit,
    CreditRole,
    FollowDecision,
    FollowStatus,
    Relationship,
    RelationshipKind,
)
from apps.people.tests.factories import T0, link, make_account, make_person
from apps.vault import services as vault_services
from apps.vault.admin_kit import STALE_CHECK_FIELD, STALE_DELETE_MESSAGE
from apps.vault.models import NameLanguage, RunStatus, SyncChange, Tag, TagGroup, WorkRun
from apps.vault.services import NewName, RunData
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.helpers import bulk_delete_token, delete_token, make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
FINANCE_NOW = datetime(2026, 12, 25, 10, tzinfo=UTC)  # 25/12/2026 in Vietnam

STALE_DELETE_TEXT = (
    "Mục này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang xóa mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm Xóa lần nữa nếu vẫn muốn xóa."
)
STALE_BULK_TEXT = (
    "Có mục đã chọn đã thay đổi hoặc không còn (đồng bộ hoặc tab khác) sau khi trang xóa mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi xác nhận lần nữa nếu vẫn muốn xóa."
)
BULK_GONE_TEXT = "Các mục đã chọn không còn nữa, nên không có gì để xóa."
BULK_TOO_MANY_TEXT = "Mỗi lần xóa được tối đa 1.000 mục, nên chưa xóa gì. Chọn ít hơn rồi làm lại."
BULK_PROMPT = "Xóa hẳn các mục này? Chúng không vào Thùng rác."

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _extract_token(html: str) -> dict[str, str]:
    match = re.search(rf'<input type="hidden" name="{STALE_CHECK_FIELD}" value="([^"]+)">', html)
    assert match is not None
    return {STALE_CHECK_FIELD: match.group(1)}


def _has_token(html: str) -> bool:
    return f'name="{STALE_CHECK_FIELD}"' in html


def _title_of(html: str) -> str:
    match = re.search(r"<title>(.*?)</title>", html, re.DOTALL)
    assert match is not None
    return match.group(1)


def _strip_csrf(html: str) -> str:
    return re.sub(r'(name="csrfmiddlewaretoken" value=)"[^"]+"', r"\1", html)


def _bulk_payload(
    ids: list[Any], *, post: bool = True, token: dict[str, str] | None = None
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "action": "delete_selected",
        ACTION_CHECKBOX_NAME: [str(pk) for pk in ids],
    }
    if post:
        data["post"] = "yes"
    if token:
        data.update(token)
    return data


def _named_wallet(name: str, *, currency: str = "VND") -> Any:
    return finance_services.create_wallet(
        mode=PRIVATE,
        now=FINANCE_NOW,
        names=[NewName(name, NameLanguage.VI)],
        wallet_type=WalletType.CASH,
        currency_id=currency_id(currency),
        opening_balance="500000",
        opened_on=date(2026, 12, 1),
        note="",
    )


def _assert_single_delete_flow(
    owner: Client,
    *,
    model: type[Any],
    obj: Any,
    admin_prefix: str,
    verbose_name: str,
    expected_line: str,
    raw_marker: str,
    mutate: Any,
    newest_text: str,
    tombstone_id: UUID | None = None,
) -> None:
    delete_url = f"{admin_prefix}{obj.pk}/delete/"
    change_url = f"{admin_prefix}{obj.pk}/change/"

    # str(obj) carries id only, never names.
    assert str(obj) == str(obj.pk)

    page = owner.get(delete_url)
    assert page.status_code == 200
    html = page.content.decode()
    assert f"Xóa hẳn {verbose_name} này? Mục này không vào Thùng rác." in html
    assert f"<li>{expected_line}</li>" in html
    assert raw_marker not in html
    assert raw_marker not in _title_of(html)
    assert expected_line not in _title_of(html)
    old_token = _extract_token(html)

    # POST without token: nothing deleted, no outbox row, redirects to change page with warning.
    before = SyncChange.objects.count()
    missing = owner.post(delete_url, {"post": "yes"})
    assert missing.status_code == 302
    assert missing["Location"] == change_url
    assert model.objects.filter(pk=obj.pk).exists()
    assert SyncChange.objects.count() == before
    assert STALE_DELETE_TEXT in owner.get(change_url).content.decode()

    # Change via service -> old token refused, change page shows newest value.
    mutate()
    before_stale = SyncChange.objects.count()
    stale = owner.post(delete_url, {**old_token, "post": "yes"})
    assert stale.status_code == 302
    assert stale["Location"] == change_url
    assert model.objects.filter(pk=obj.pk).exists()
    assert SyncChange.objects.count() == before_stale
    reopened = owner.get(change_url).content.decode()
    assert STALE_DELETE_TEXT in reopened
    assert newest_text in reopened

    # Fresh token deletes with one tombstone and UUID-only admin history log.
    fresh_token = delete_token(owner, delete_url)
    deleted = owner.post(delete_url, {**fresh_token, "post": "yes"})
    assert deleted.status_code == 302
    assert not model.objects.filter(pk=obj.pk).exists()
    target_id = tombstone_id or obj.pk
    assert SyncChange.objects.filter(entity_id=target_id, operation="tombstone").count() == 1
    log = LogEntry.objects.order_by("-action_time", "-pk").first()
    assert log is not None
    assert log.object_repr == str(obj.pk)


def _assert_bulk_delete_flow(
    owner: Client,
    *,
    model: type[Any],
    list_url: str,
    make_pair: Any,
    expected_lines: Any,
    raw_marker: str,
    mutate_first: Any,
    newest_text: str,
    delete_row: Any,
    expect_tombstones: bool = True,
) -> None:
    first, second = make_pair()

    # First confirmation page shows prompt, escaped lines, and token.
    confirm = owner.post(list_url, _bulk_payload([first.pk, second.pk], post=False))
    assert confirm.status_code == 200
    html = confirm.content.decode()
    assert BULK_PROMPT in html
    for line in expected_lines(first, second):
        assert f"<li>{line}</li>" in html
    assert raw_marker not in html
    assert raw_marker not in _title_of(html)
    old_token = _extract_token(html)

    # POST without token: none deleted, no outbox row, confirmation page returns with warning.
    before_missing = SyncChange.objects.count()
    missing = owner.post(list_url, _bulk_payload([first.pk, second.pk], post=True))
    assert missing.status_code == 200
    missing_html = missing.content.decode()
    assert STALE_BULK_TEXT in missing_html
    assert model.objects.filter(pk__in=[first.pk, second.pk]).count() == 2
    assert SyncChange.objects.count() == before_missing

    # One row changed -> none deleted, no outbox row, page returns with newest value and new token.
    mutate_first(first)
    before_stale = SyncChange.objects.count()
    stale = owner.post(list_url, _bulk_payload([first.pk, second.pk], post=True, token=old_token))
    assert stale.status_code == 200
    stale_html = stale.content.decode()
    assert STALE_BULK_TEXT in stale_html
    assert newest_text in stale_html
    assert model.objects.filter(pk__in=[first.pk, second.pk]).count() == 2
    assert SyncChange.objects.count() == before_stale

    # New token from returned stale page deletes all.
    recovered_token = _extract_token(stale_html)
    assert recovered_token != old_token
    deleted = owner.post(
        list_url, _bulk_payload([first.pk, second.pk], post=True, token=recovered_token)
    )
    assert deleted.status_code == 302
    assert not model.objects.filter(pk__in=[first.pk, second.pk]).exists()
    if expect_tombstones:
        assert (
            SyncChange.objects.filter(
                entity_id__in=[first.pk, second.pk], operation="tombstone"
            ).count()
            == 2
        )

    # One gone -> none deleted, no outbox row, page lists only the remaining row with working token.
    one, two = make_pair()
    token_pair = bulk_delete_token(owner, list_url, [one.pk, two.pk])
    delete_row(one)
    before_one_gone = SyncChange.objects.count()
    one_gone = owner.post(list_url, _bulk_payload([one.pk, two.pk], post=True, token=token_pair))
    assert one_gone.status_code == 200
    one_gone_html = one_gone.content.decode()
    assert STALE_BULK_TEXT in one_gone_html
    assert str(one.pk) not in one_gone_html
    assert str(two.pk) in one_gone_html
    assert model.objects.filter(pk=two.pk).exists()
    assert SyncChange.objects.count() == before_one_gone

    # All gone -> redirects to list with BULK_GONE_MESSAGE.
    token_two = _extract_token(one_gone_html)
    delete_row(two)
    before_all_gone = SyncChange.objects.count()
    all_gone = owner.post(list_url, _bulk_payload([two.pk], post=True, token=token_two))
    assert all_gone.status_code == 302
    assert all_gone["Location"] == list_url
    assert SyncChange.objects.count() == before_all_gone
    assert BULK_GONE_TEXT in owner.get(list_url).content.decode()


# --- Constants check ------------------------------------------------------------------


def test_stale_delete_message_constants_match_spec() -> None:
    from apps.vault import admin_kit

    assert STALE_DELETE_MESSAGE == STALE_DELETE_TEXT
    assert admin_kit.STALE_BULK_DELETE_MESSAGE == STALE_BULK_TEXT
    assert admin_kit.BULK_GONE_MESSAGE == BULK_GONE_TEXT
    assert admin_kit.BULK_DELETE_MAX == 1000
    assert admin_kit.BULK_TOO_MANY_MESSAGE == BULK_TOO_MANY_TEXT


# --- Single delete: all 6 newly protected kinds ---------------------------------------


def _expense_category(name: str, *, parent: Category | None = None) -> Category:
    existing = Category.objects.filter(name=name, flow=CategoryFlow.EXPENSE, parent=parent).first()
    if existing is not None:
        return existing
    return finance_services.create_category(
        name=name, flow=CategoryFlow.EXPENSE, parent_id=parent.pk if parent else None
    )


def test_single_delete_ledger_entry_line_escaped_and_stale_checked(owner: Client) -> None:
    wallet = _named_wallet("Tiền mặt")
    parent = _expense_category("Ăn uống")
    child = _expense_category("Cà phê", parent=parent)
    entry = finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=child.pk,
        amount="45000",
        occurred_on=date(2026, 12, 25),
        note="cà phê <b>sáng</b>",
    )
    _assert_single_delete_flow(
        owner,
        model=LedgerEntry,
        obj=entry,
        admin_prefix="/admin/finance/ledgerentry/",
        verbose_name="giao dịch",
        expected_line=(
            "25/12/2026 · Chi · Tiền mặt · Ăn uống \u203a Cà phê · "
            "45 000 VND · cà phê &lt;b&gt;sáng&lt;/b&gt;"
        ),
        raw_marker="<b>sáng</b>",
        mutate=lambda: finance_services.update_ledger_entry(
            entry.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "ghi chú mới"}
        ),
        newest_text="ghi chú mới",
    )


def test_single_delete_category_line_escaped_and_stale_checked(owner: Client) -> None:
    parent = _expense_category("Ăn uống")
    child = finance_services.create_category(
        name="Cà <b>phê</b>", flow=CategoryFlow.EXPENSE, parent_id=parent.pk
    )
    _assert_single_delete_flow(
        owner,
        model=Category,
        obj=child,
        admin_prefix="/admin/finance/category/",
        verbose_name="danh mục",
        expected_line="Chi · Ăn uống \u203a Cà &lt;b&gt;phê&lt;/b&gt;",
        raw_marker="<b>phê</b>",
        mutate=lambda: finance_services.update_category(child.pk, changes={"name": "Trà sữa"}),
        newest_text="Trà sữa",
    )


def test_single_delete_credit_line_escaped_and_stale_checked(owner: Client) -> None:
    film = make_film("Phim A")
    person = make_person("Nguyễn Văn A")
    credit = people_services.add_credit(
        film.pk,
        mode=PRIVATE,
        person_id=person.pk,
        role=CreditRole.ACTOR,
        character="Nhân vật <b>chính</b>",
    )
    _assert_single_delete_flow(
        owner,
        model=Credit,
        obj=credit,
        admin_prefix="/admin/people/credit/",
        verbose_name="người tham gia",
        expected_line=(
            "Phim A · Nguyễn Văn A · Diễn viên · Nhân vật &lt;b&gt;chính&lt;/b&gt; · thứ tự 1"
        ),
        raw_marker="<b>chính</b>",
        mutate=lambda: people_services.update_credit(
            credit.pk, mode=PRIVATE, changes={"character": "Vai mới"}
        ),
        newest_text="Vai mới",
    )


def test_single_delete_relationship_line_escaped_and_stale_checked(owner: Client) -> None:
    first = make_person("Nguyễn Văn A")
    second = make_person("Trần Thị B")
    rel = link(
        first,
        second,
        kind=RelationshipKind.FRIEND,
        in_contact=False,
        description="bạn <b>đại học</b>",
    )
    # Ordered by smaller pk first in `RelationshipAdmin.people`.
    pair_text = "Nguyễn Văn A — Trần Thị B" if first.pk < second.pk else "Trần Thị B — Nguyễn Văn A"
    _assert_single_delete_flow(
        owner,
        model=Relationship,
        obj=rel,
        admin_prefix="/admin/people/relationship/",
        verbose_name="mối quan hệ",
        expected_line=f"{pair_text} · Bạn bè · không còn liên lạc · bạn &lt;b&gt;đại học&lt;/b&gt;",
        raw_marker="<b>đại học</b>",
        mutate=lambda: people_services.update_relationship(
            rel.pk, mode=PRIVATE, changes={"description": "đồng nghiệp mới"}
        ),
        newest_text="đồng nghiệp mới",
    )


def test_single_delete_tag_line_escaped_and_stale_checked(owner: Client) -> None:
    group = vault_services.create_group(mode=PRIVATE, name="Nhóm thử")
    tag = vault_services.create_tag(group.pk, mode=PRIVATE, name="Tag <b>nhỏ</b>")
    _assert_single_delete_flow(
        owner,
        model=Tag,
        obj=tag,
        admin_prefix="/admin/vault/tag/",
        verbose_name="tag",
        expected_line=f"Nhóm thử: {html_lib.escape(tag.name)}",
        raw_marker="<b>nhỏ</b>",
        mutate=lambda: vault_services.rename_tag(tag.pk, mode=PRIVATE, name="Tag Đổi Mới"),
        newest_text="Tag Đổi Mới",
    )


def test_single_delete_tag_group_line_escaped_and_stale_checked(owner: Client) -> None:
    group = vault_services.create_group(mode=PRIVATE, name="Nhóm <b>trống</b>")
    _assert_single_delete_flow(
        owner,
        model=TagGroup,
        obj=group,
        admin_prefix="/admin/vault/taggroup/",
        verbose_name="nhóm tag",
        expected_line="Nhóm &lt;b&gt;trống&lt;/b&gt;",
        raw_marker="<b>trống</b>",
        mutate=lambda: vault_services.update_group(
            group.pk, mode=PRIVATE, name="Nhóm Đổi Mới", single_choice=False, position=1
        ),
        newest_text="Nhóm Đổi Mới",
    )


# --- Empty parts left out -------------------------------------------------------------


def test_confirmation_lines_omit_empty_parts(owner: Client) -> None:
    vnd = _named_wallet("Tiền mặt", currency="VND")
    usd = _named_wallet("Ví USD", currency="USD")
    cat = _expense_category("Ăn uống")
    standalone_cat = finance_services.create_category(name="Mục lẻ", flow=CategoryFlow.EXPENSE)

    no_note = finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=vnd.pk,
        category_id=cat.pk,
        amount="45000",
        occurred_on=date(2026, 12, 25),
        note="",
    )
    no_note_html = owner.get(f"/admin/finance/ledgerentry/{no_note.pk}/delete/").content.decode()
    assert "<li>25/12/2026 · Chi · Tiền mặt · Ăn uống · 45 000 VND</li>" in no_note_html

    transfer_entry = finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.TRANSFER,
        wallet_id=usd.pk,
        to_wallet_id=vnd.pk,
        amount="100",
        to_amount="2540000",
        occurred_on=date(2026, 12, 25),
        note="",
    )
    transfer_html = owner.get(
        f"/admin/finance/ledgerentry/{transfer_entry.pk}/delete/"
    ).content.decode()
    assert (
        "<li>25/12/2026 · Chuyển tiền · Ví USD → Tiền mặt · 100.00 USD → 2 540 000 VND</li>"
        in transfer_html
    )

    top_cat_html = owner.get(
        f"/admin/finance/category/{standalone_cat.pk}/delete/"
    ).content.decode()
    assert "<li>Chi · Mục lẻ</li>" in top_cat_html

    film = make_film("Phim B")
    person = make_person("Diễn viên B")
    no_char = people_services.add_credit(
        film.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR, character=""
    )
    credit_html = owner.get(f"/admin/people/credit/{no_char.pk}/delete/").content.decode()
    assert "<li>Phim B · Diễn viên B · Diễn viên · thứ tự 1</li>" in credit_html

    other = make_person("Người C")
    in_contact = link(
        person, other, kind=RelationshipKind.COLLEAGUE, in_contact=True, description=""
    )
    pair_text = "Diễn viên B — Người C" if person.pk < other.pk else "Người C — Diễn viên B"
    rel_html = owner.get(f"/admin/people/relationship/{in_contact.pk}/delete/").content.decode()
    assert f"<li>{pair_text} · Đồng nghiệp</li>" in rel_html
    assert "không còn liên lạc" not in rel_html


# --- Bulk delete: all 6 kinds that allow bulk delete ----------------------------------


def test_bulk_delete_ledger_entries(owner: Client) -> None:
    wallet = _named_wallet("Ví chính")
    cat = _expense_category("Ăn uống")

    def make_pair() -> tuple[LedgerEntry, LedgerEntry]:
        first = finance_services.create_ledger_entry(
            mode=PRIVATE,
            now=FINANCE_NOW,
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="10000",
            occurred_on=date(2026, 12, 20),
            note="một <b>x</b>",
        )
        second = finance_services.create_ledger_entry(
            mode=PRIVATE,
            now=FINANCE_NOW,
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="20000",
            occurred_on=date(2026, 12, 21),
            note="hai",
        )
        return first, second

    _assert_bulk_delete_flow(
        owner,
        model=LedgerEntry,
        list_url="/admin/finance/ledgerentry/",
        make_pair=make_pair,
        expected_lines=lambda _a, _b: [
            "20/12/2026 · Chi · Ví chính · Ăn uống · 10 000 VND · một &lt;b&gt;x&lt;/b&gt;",
            "21/12/2026 · Chi · Ví chính · Ăn uống · 20 000 VND · hai",
        ],
        raw_marker="<b>x</b>",
        mutate_first=lambda row: finance_services.update_ledger_entry(
            row.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "đã đổi"}
        ),
        newest_text="đã đổi",
        delete_row=lambda row: finance_services.delete_ledger_entry(row.pk, mode=PRIVATE),
    )


def test_bulk_delete_credits(owner: Client) -> None:
    film = make_film("Phim bulk")
    p1, p2 = make_person("Người 1"), make_person("Người 2")
    counter = [0]

    def make_pair() -> tuple[Credit, Credit]:
        counter[0] += 1
        w = film if counter[0] == 1 else make_film("Phim bulk 2")
        first = people_services.add_credit(
            w.pk, mode=PRIVATE, person_id=p1.pk, role=CreditRole.ACTOR, character="Vai <b>1</b>"
        )
        second = people_services.add_credit(
            w.pk, mode=PRIVATE, person_id=p2.pk, role=CreditRole.ACTOR, character="Vai 2"
        )
        return first, second

    _assert_bulk_delete_flow(
        owner,
        model=Credit,
        list_url="/admin/people/credit/",
        make_pair=make_pair,
        expected_lines=lambda _a, _b: [
            "Phim bulk · Người 1 · Diễn viên · Vai &lt;b&gt;1&lt;/b&gt; · thứ tự 1",
            "Phim bulk · Người 2 · Diễn viên · Vai 2 · thứ tự 2",
        ],
        raw_marker="<b>1</b>",
        mutate_first=lambda row: people_services.update_credit(
            row.pk, mode=PRIVATE, changes={"character": "Vai mới"}
        ),
        newest_text="Vai mới",
        delete_row=lambda row: people_services.remove_credit(row.pk, mode=PRIVATE),
    )


def test_bulk_delete_relationships(owner: Client) -> None:
    a, b, c = make_person("An"), make_person("Bình"), make_person("Chi")

    def pair_label(x: Any, y: Any, nx: str, ny: str) -> str:
        return f"{nx} — {ny}" if x.pk < y.pk else f"{ny} — {nx}"

    def make_pair() -> tuple[Relationship, Relationship]:
        first = link(
            a, b, kind=RelationshipKind.FRIEND, in_contact=False, description="bạn <b>cũ</b>"
        )
        second = link(a, c, kind=RelationshipKind.FAMILY, in_contact=True, description="anh em")
        return first, second

    _assert_bulk_delete_flow(
        owner,
        model=Relationship,
        list_url="/admin/people/relationship/",
        make_pair=make_pair,
        expected_lines=lambda _first, _second: [
            (
                f"{pair_label(a, b, 'An', 'Bình')} · Bạn bè · "
                "không còn liên lạc · bạn &lt;b&gt;cũ&lt;/b&gt;"
            ),
            f"{pair_label(a, c, 'An', 'Chi')} · Gia đình · anh em",
        ],
        raw_marker="<b>cũ</b>",
        mutate_first=lambda row: people_services.update_relationship(
            row.pk, mode=PRIVATE, changes={"description": "mô tả mới"}
        ),
        newest_text="mô tả mới",
        delete_row=lambda row: people_services.remove_relationship(row.pk, mode=PRIVATE),
    )


def test_bulk_delete_tags(owner: Client) -> None:
    group = vault_services.create_group(mode=PRIVATE, name="Nhóm bulk")
    counter = [0]

    def make_pair() -> tuple[Tag, Tag]:
        counter[0] += 1
        n = counter[0]
        first = vault_services.create_tag(group.pk, mode=PRIVATE, name=f"Tag <b>{n}a</b>")
        second = vault_services.create_tag(group.pk, mode=PRIVATE, name=f"Tag {n}b")
        return first, second

    _assert_bulk_delete_flow(
        owner,
        model=Tag,
        list_url="/admin/vault/tag/",
        make_pair=make_pair,
        expected_lines=lambda first, second: [
            f"Nhóm bulk: {first.name.replace('<b>', '&lt;b&gt;').replace('</b>', '&lt;/b&gt;')}",
            f"Nhóm bulk: {second.name}",
        ],
        raw_marker="<b>1a</b>",
        mutate_first=lambda row: vault_services.rename_tag(row.pk, mode=PRIVATE, name="Tag Mới"),
        newest_text="Tag Mới",
        delete_row=lambda row: vault_services.delete_tag(row.pk, mode=PRIVATE),
    )


def test_bulk_delete_tag_groups(owner: Client) -> None:
    counter = [0]

    def make_pair() -> tuple[TagGroup, TagGroup]:
        counter[0] += 1
        n = counter[0]
        first = vault_services.create_group(mode=PRIVATE, name=f"Nhóm <b>{n}a</b>")
        second = vault_services.create_group(mode=PRIVATE, name=f"Nhóm {n}b")
        return first, second

    _assert_bulk_delete_flow(
        owner,
        model=TagGroup,
        list_url="/admin/vault/taggroup/",
        make_pair=make_pair,
        expected_lines=lambda first, second: [
            first.name.replace("<b>", "&lt;b&gt;").replace("</b>", "&lt;/b&gt;"),
            second.name,
        ],
        raw_marker="<b>1a</b>",
        mutate_first=lambda row: vault_services.update_group(
            row.pk, mode=PRIVATE, name="Nhóm Mới", single_choice=False, position=2
        ),
        newest_text="Nhóm Mới",
        delete_row=lambda row: vault_services.delete_group(row.pk, mode=PRIVATE),
    )


def test_bulk_delete_follow_decisions_checks_account_rev(owner: Client) -> None:
    account = make_account("Kênh bulk", handle="kenh_bulk")
    other_account = make_account("Kênh hai", handle="kenh_hai")
    counter = [0]

    def make_pair() -> tuple[FollowDecision, FollowDecision]:
        counter[0] += 1
        day = counter[0]
        first = people_services.add_decision(
            account.pk,
            mode=PRIVATE,
            now=T0,
            status=FollowStatus.FOLLOWED,
            decided_on=date(2026, 5, day),
            reason="Lý do <b>1</b>",
        )
        second = people_services.add_decision(
            other_account.pk,
            mode=PRIVATE,
            now=T0,
            status=FollowStatus.CONSIDERING,
            decided_on=date(2026, 5, day + 10),
            reason="Lý do 2",
        )
        return first, second

    _assert_bulk_delete_flow(
        owner,
        model=FollowDecision,
        list_url="/admin/people/followdecision/",
        make_pair=make_pair,
        expected_lines=lambda _a, _b: [
            "Kênh bulk · Đã follow · 01/05/2026 · Lý do &lt;b&gt;1&lt;/b&gt;",
            "Kênh hai · Đang cân nhắc · 11/05/2026 · Lý do 2",
        ],
        raw_marker="<b>1</b>",
        mutate_first=lambda row: people_services.update_decision(
            row.pk, mode=PRIVATE, now=T0, changes={"reason": "Lý do mới"}
        ),
        newest_text="Lý do mới",
        delete_row=lambda row: people_services.remove_decision(row.pk, mode=PRIVATE, now=T0),
        expect_tombstones=False,  # decisions update their parent account's rev
    )

    # Also verify changing the account itself (not the decision row) makes bulk delete stale.
    decision = people_services.add_decision(
        account.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED, reason="Cũ"
    )
    list_url = "/admin/people/followdecision/"
    token = bulk_delete_token(owner, list_url, [decision.pk])
    people_services.update_account(account.pk, mode=PRIVATE, now=T0, changes={"note": "Đổi kênh"})
    before = SyncChange.objects.count()
    stale = owner.post(list_url, _bulk_payload([decision.pk], post=True, token=token))
    assert stale.status_code == 200
    assert STALE_BULK_TEXT in stale.content.decode()
    assert FollowDecision.objects.filter(pk=decision.pk).exists()
    assert SyncChange.objects.count() == before


# --- Privacy: hidden record after PIN closes answers like unknown id ------------------


def _make_hidden_and_normal(kind: str) -> tuple[type[Any], str, Any, Any, Any]:
    def noop() -> None:
        return None

    if kind == "credit_work":
        normal_film = make_film("Phim thường")
        hidden_film = make_film("Phim CANARY-PRIVATE", nsfw=True)
        person = make_person("Diễn viên thường")
        normal = people_services.add_credit(
            normal_film.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR
        )
        hidden = people_services.add_credit(
            hidden_film.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR
        )
        return Credit, "/admin/people/credit/", normal, hidden, noop
    if kind == "credit_person":
        film = make_film("Phim chung")
        normal_person = make_person("Người thường")
        hidden_person = make_person("Người CANARY-PRIVATE", nsfw=True)
        # Hidden credit first (position 1) so the normal credit sits at stored position 2.
        hidden = people_services.add_credit(
            film.pk, mode=PRIVATE, person_id=hidden_person.pk, role=CreditRole.ACTOR
        )
        normal = people_services.add_credit(
            film.pk, mode=PRIVATE, person_id=normal_person.pk, role=CreditRole.ACTOR
        )
        return Credit, "/admin/people/credit/", normal, hidden, noop
    if kind == "relationship":
        p1 = make_person("Bạn thường 1")
        p2 = make_person("Bạn thường 2")
        p_nsfw = make_person("Bạn CANARY-PRIVATE", nsfw=True)
        normal_rel = link(p1, p2, kind=RelationshipKind.FRIEND)
        hidden_rel = link(p1, p_nsfw, kind=RelationshipKind.FRIEND, description="CANARY-PRIVATE")
        return Relationship, "/admin/people/relationship/", normal_rel, hidden_rel, noop
    if kind == "tag":
        secret_story = make_fiction("Truyện tag CANARY-PRIVATE", nsfw=True)
        normal_group = vault_services.create_group(mode=PUBLIC, name="Nhóm tag thường")
        normal_tag = vault_services.create_tag(normal_group.pk, mode=PUBLIC, name="Tag thường")
        hidden_group = vault_services.create_group(mode=PRIVATE, name="Nhóm tag CANARY-PRIVATE")
        hidden_tag = vault_services.create_tag(
            hidden_group.pk, mode=PRIVATE, name="Tag CANARY-PRIVATE"
        )
        vault_services.tag_entry(secret_story.pk, hidden_tag.pk, mode=PRIVATE, now=T0)
        return Tag, "/admin/vault/tag/", normal_tag, hidden_tag, noop
    if kind == "tag_group":
        secret_story = make_fiction("Truyện nhóm CANARY-PRIVATE", nsfw=True)
        normal_group = vault_services.create_group(mode=PUBLIC, name="Nhóm trống thường")
        hidden_group = vault_services.create_group(mode=PRIVATE, name="Nhóm ẩn CANARY-PRIVATE")

        def attach_nsfw_tag() -> None:
            secret_tag = vault_services.create_tag(
                hidden_group.pk, mode=PRIVATE, name="Tag ẩn CANARY-PRIVATE"
            )
            vault_services.tag_entry(secret_story.pk, secret_tag.pk, mode=PRIVATE, now=T0)

        return TagGroup, "/admin/vault/taggroup/", normal_group, hidden_group, attach_nsfw_tag
    normal_acc = make_account("Kênh thường", handle="thuong_h")
    hidden_acc = make_account("Kênh CANARY-PRIVATE", handle="bi_mat_h", nsfw=True)
    normal_dec = people_services.add_decision(
        normal_acc.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED
    )
    hidden_dec = people_services.add_decision(
        hidden_acc.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED, reason="CANARY-PRIVATE"
    )
    return FollowDecision, "/admin/people/followdecision/", normal_dec, hidden_dec, noop


@pytest.mark.parametrize(
    "kind", ["credit_work", "credit_person", "relationship", "decision", "tag", "tag_group"]
)
def test_hidden_delete_pages_after_pin_closes_answer_like_unknown_id(kind: str) -> None:
    model, list_url, normal, hidden, after_tokens = _make_hidden_and_normal(kind)
    unknown = new_id()

    client = make_owner_client()
    unlock(client)
    single_token = delete_token(client, f"{list_url}{hidden.pk}/delete/")
    bulk_alone_token = bulk_delete_token(client, list_url, [hidden.pk])
    bulk_mixed_token = bulk_delete_token(client, list_url, [normal.pk, hidden.pk])
    after_tokens()
    assert client.post("/privacy/lock/").status_code == 302

    # Single delete: hidden vs unknown.
    actual_one = client.post(f"{list_url}{hidden.pk}/delete/", {**single_token, "post": "yes"})
    actual_one_page = _strip_csrf(client.get(actual_one["Location"]).content.decode())
    expected_one = client.post(f"{list_url}{unknown}/delete/", {**single_token, "post": "yes"})
    expected_one_page = _strip_csrf(client.get(expected_one["Location"]).content.decode())
    assert (actual_one.status_code, actual_one["Location"]) == (
        expected_one.status_code,
        expected_one["Location"],
    )
    assert actual_one_page.replace(str(hidden.pk), str(unknown)) == expected_one_page
    assert "CANARY-PRIVATE" not in actual_one_page
    assert model.objects.filter(pk=hidden.pk).exists()

    # Bulk delete (hidden alone): hidden vs unknown.
    actual_alone = client.post(
        list_url, _bulk_payload([hidden.pk], post=True, token=bulk_alone_token)
    )
    actual_alone_page = _strip_csrf(client.get(actual_alone["Location"]).content.decode())
    expected_alone = client.post(
        list_url, _bulk_payload([unknown], post=True, token=bulk_alone_token)
    )
    expected_alone_page = _strip_csrf(client.get(expected_alone["Location"]).content.decode())
    assert (actual_alone.status_code, actual_alone["Location"]) == (
        expected_alone.status_code,
        expected_alone["Location"],
    )
    assert actual_alone_page == expected_alone_page
    assert BULK_GONE_TEXT in actual_alone_page
    assert "CANARY-PRIVATE" not in actual_alone_page
    assert model.objects.filter(pk=hidden.pk).exists()

    # Bulk delete (normal + hidden): same answer as normal + unknown.
    actual_mixed = client.post(
        list_url, _bulk_payload([normal.pk, hidden.pk], post=True, token=bulk_mixed_token)
    )
    expected_mixed = client.post(
        list_url, _bulk_payload([normal.pk, unknown], post=True, token=bulk_mixed_token)
    )
    assert actual_mixed.status_code == expected_mixed.status_code == 200
    mixed_html = actual_mixed.content.decode()
    assert _strip_csrf(mixed_html) == _strip_csrf(expected_mixed.content.decode())
    assert "CANARY-PRIVATE" not in mixed_html
    if kind == "credit_person":
        assert "Phim chung · Người thường · Diễn viên · thứ tự 1</li>" in mixed_html
        assert "thứ tự 2" not in mixed_html
    assert model.objects.filter(pk__in=[normal.pk, hidden.pk]).count() == 2


def test_record_becoming_nsfw_after_public_delete_page_answers_as_missing() -> None:
    client = make_owner_client()  # PUBLIC mode
    film = make_film("Phim sắp ẩn CANARY-PRIVATE")
    other_film = make_film("Phim giữ lại")
    person = make_person("Người đóng phim")
    target = people_services.add_credit(
        film.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR
    )
    normal = people_services.add_credit(
        other_film.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR
    )
    list_url = "/admin/people/credit/"
    single_token = delete_token(client, f"{list_url}{target.pk}/delete/")
    bulk_alone_token = bulk_delete_token(client, list_url, [target.pk])
    bulk_mixed_token = bulk_delete_token(client, list_url, [normal.pk, target.pk])

    vault_services.set_nsfw(film.pk, mode=PRIVATE, now=T0, nsfw=True)
    unknown = new_id()

    # Single delete answers like missing.
    actual_one = client.post(f"{list_url}{target.pk}/delete/", {**single_token, "post": "yes"})
    actual_one_html = _strip_csrf(client.get(actual_one["Location"]).content.decode())
    expected_one = client.post(f"{list_url}{unknown}/delete/", {**single_token, "post": "yes"})
    expected_one_html = _strip_csrf(client.get(expected_one["Location"]).content.decode())
    assert (actual_one.status_code, actual_one["Location"]) == (
        expected_one.status_code,
        expected_one["Location"],
    )
    assert actual_one_html.replace(str(target.pk), str(unknown)) == expected_one_html
    assert Credit.objects.filter(pk=target.pk).exists()

    # Bulk alone answers as gone (identical to unknown).
    actual_alone = client.post(
        list_url, _bulk_payload([target.pk], post=True, token=bulk_alone_token)
    )
    actual_alone_html = _strip_csrf(client.get(actual_alone["Location"]).content.decode())
    expected_alone = client.post(
        list_url, _bulk_payload([unknown], post=True, token=bulk_alone_token)
    )
    expected_alone_html = _strip_csrf(client.get(expected_alone["Location"]).content.decode())
    assert (actual_alone.status_code, actual_alone["Location"]) == (
        expected_alone.status_code,
        expected_alone["Location"],
    )
    assert actual_alone_html == expected_alone_html
    assert Credit.objects.filter(pk=target.pk).exists()

    # Bulk mixed answers identically to [normal, unknown].
    actual_mixed = client.post(
        list_url, _bulk_payload([normal.pk, target.pk], post=True, token=bulk_mixed_token)
    )
    expected_mixed = client.post(
        list_url, _bulk_payload([normal.pk, unknown], post=True, token=bulk_mixed_token)
    )
    assert actual_mixed.status_code == expected_mixed.status_code == 200
    assert _strip_csrf(actual_mixed.content.decode()) == _strip_csrf(
        expected_mixed.content.decode()
    )
    assert "CANARY-PRIVATE" not in actual_mixed.content.decode()
    assert Credit.objects.filter(pk__in=[normal.pk, target.pk]).count() == 2


# --- Filtered list: entry moved to another wallet counts as changed, not gone ---------


def test_filtered_ledger_list_treats_moved_entry_as_changed_not_gone(owner: Client) -> None:
    wallet_a = _named_wallet("Ví nguồn")
    wallet_b = _named_wallet("Ví đích")
    cat = _expense_category("Ăn uống")
    entry = finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet_a.pk,
        category_id=cat.pk,
        amount="35000",
        occurred_on=date(2026, 12, 24),
        note="ăn trưa",
    )
    filtered_url = f"/admin/finance/ledgerentry/?wallet={wallet_a.pk}"
    old_token = bulk_delete_token(owner, filtered_url, [entry.pk])

    finance_services.update_ledger_entry(
        entry.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"wallet": wallet_b.pk}
    )
    before = SyncChange.objects.count()
    response = owner.post(filtered_url, _bulk_payload([entry.pk], post=True, token=old_token))
    assert response.status_code == 200
    html = response.content.decode()
    assert STALE_BULK_TEXT in html
    assert BULK_GONE_TEXT not in html
    assert "Ví đích" in html
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()
    assert SyncChange.objects.count() == before

    # Confirming with the refreshed token deletes the moved entry.
    fresh_token = _extract_token(html)
    deleted = owner.post(filtered_url, _bulk_payload([entry.pk], post=True, token=fresh_token))
    assert deleted.status_code == 302
    assert not LedgerEntry.objects.filter(pk=entry.pk).exists()


# --- Tags in a remotely-renamed group: unused tags deleted first in PUBLIC mode -------


def test_bulk_delete_tags_in_remotely_renamed_group_succeeds_without_pin() -> None:
    client = make_owner_client()  # PUBLIC mode
    group = vault_services.create_group(mode=PUBLIC, name="Nhóm ban đầu")
    used_tag = vault_services.create_tag(group.pk, mode=PUBLIC, name="Tag Dùng")
    unused_tag = vault_services.create_tag(group.pk, mode=PUBLIC, name="Tag Trống")
    assert used_tag.pk < unused_tag.pk  # naive PK order would delete used_tag first and 500
    note = make_note("Ghi chú bình thường")
    vault_services.tag_entry(note.pk, used_tag.pk, mode=PUBLIC, now=T0)

    # Simulate the other machine renaming the group (no local SyncChange for the new rev).
    remote_name = "Nhóm máy kia"
    TagGroup.objects.filter(pk=group.pk).update(
        name=remote_name, normalized=normalize_name(remote_name), rev=new_id()
    )

    list_url = "/admin/vault/tag/"
    token = bulk_delete_token(client, list_url, [used_tag.pk, unused_tag.pk])
    response = client.post(
        list_url, _bulk_payload([used_tag.pk, unused_tag.pk], post=True, token=token)
    )
    assert response.status_code == 302
    assert not Tag.objects.filter(pk__in=[used_tag.pk, unused_tag.pk]).exists()


def test_tag_admin_delete_confirmation_loads_group_in_one_query(
    owner: Client, django_assert_num_queries: Any
) -> None:
    from django.contrib import admin as django_admin
    from django.test import RequestFactory

    from shared.privacy import REQUEST_MODE_ATTR

    group = vault_services.create_group(mode=PRIVATE, name="Nhóm 1q")
    tags = [vault_services.create_tag(group.pk, mode=PRIVATE, name=f"Tag {i}") for i in range(3)]
    tag_admin = django_admin.site._registry[Tag]
    request = RequestFactory().get("/admin/vault/tag/")
    setattr(request, REQUEST_MODE_ATTR, PRIVATE)
    with django_assert_num_queries(1):
        rows = list(tag_admin.get_queryset(request).filter(pk__in=[t.pk for t in tags]))
        lines, _, _, _ = tag_admin.get_deleted_objects(rows, request)
    assert len(lines) == 3
    assert all(line.startswith("Nhóm 1q: ") for line in lines)


# --- Bulk limit: 1,001 refused on select-all, 1,000 confirmed with CSRF (1,004 fields) -


def test_bulk_delete_1001_refused_and_1000_confirmed_with_csrf() -> None:
    # Enforce CSRF so the confirm POST sends 1,004 fields (1,000 ids + csrf, action, post, state).
    base_client = make_owner_client()
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies["sessionid"] = base_client.cookies["sessionid"].value

    wallet = _named_wallet("Ví lớn")
    cat = finance_services.create_category(name="Chi nhỏ", flow=CategoryFlow.EXPENSE)
    rows = LedgerEntry.objects.bulk_create(
        [
            LedgerEntry(
                flow=LedgerFlow.EXPENSE,
                wallet=wallet,
                category=cat,
                # Distinct amounts so 1,000 rows are not one 1,000-way duplicate group.
                amount=1000 + index,
                occurred_on=date(2026, 12, 1),
                note="",
            )
            for index in range(1001)
        ]
    )
    list_url = "/admin/finance/ledgerentry/"

    # Get a real CSRF cookie & token from the changelist.
    changelist = csrf_client.get(list_url)
    assert changelist.status_code == 200
    csrf_match = re.search(
        r'name="csrfmiddlewaretoken" value="([^"]+)"', changelist.content.decode()
    )
    assert csrf_match is not None
    csrf_token = csrf_match.group(1)

    # 1,001 rows via "select all" -> refused back to list with BULK_TOO_MANY_MESSAGE, none deleted.
    too_many = csrf_client.post(
        list_url,
        {
            "csrfmiddlewaretoken": csrf_token,
            "action": "delete_selected",
            "select_across": "1",
            ACTION_CHECKBOX_NAME: [str(rows[0].pk)],
        },
    )
    assert too_many.status_code == 302
    assert too_many["Location"] == list_url
    assert BULK_TOO_MANY_TEXT in csrf_client.get(list_url).content.decode()
    assert LedgerEntry.objects.count() == 1001

    # Remove 1 row so exactly 1,000 remain; "select all" opens confirmation and confirms cleanly.
    rows[-1].delete()
    ids = [str(row.pk) for row in rows[:-1]]
    changelist_1000 = csrf_client.get(list_url)
    csrf_match_1000 = re.search(
        r'name="csrfmiddlewaretoken" value="([^"]+)"', changelist_1000.content.decode()
    )
    assert csrf_match_1000 is not None

    confirm = csrf_client.post(
        list_url,
        {
            "csrfmiddlewaretoken": csrf_match_1000.group(1),
            "action": "delete_selected",
            "select_across": "1",
            ACTION_CHECKBOX_NAME: [ids[0]],
        },
    )
    assert confirm.status_code == 200
    confirm_html = confirm.content.decode()
    token = _extract_token(confirm_html)
    csrf_match_confirm = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', confirm_html)
    assert csrf_match_confirm is not None

    deleted = csrf_client.post(
        list_url,
        {
            "csrfmiddlewaretoken": csrf_match_confirm.group(1),
            "action": "delete_selected",
            "post": "yes",
            **token,
            ACTION_CHECKBOX_NAME: ids,
        },
    )
    assert deleted.status_code == 302
    assert not LedgerEntry.objects.filter(pk__in=ids).exists()


# --- Refusals keep their reason (one and several), no token on refused page -----------


def test_refusals_keep_reason_after_token_taken_and_refused_page_has_no_token(
    owner: Client,
) -> None:
    # 1. Tag group with tags (single & bulk).
    group = vault_services.create_group(mode=PRIVATE, name="Nhóm cấm xóa")
    group_delete_url = f"/admin/vault/taggroup/{group.pk}/delete/"
    group_list_url = "/admin/vault/taggroup/"
    group_one_token = delete_token(owner, group_delete_url)
    group_bulk_token = bulk_delete_token(owner, group_list_url, [group.pk])

    vault_services.create_tag(group.pk, mode=PRIVATE, name="Tag cản")

    refused_group_one = owner.post(
        group_delete_url, {**group_one_token, "post": "yes"}, follow=True
    )
    assert vault_services.GroupNotEmpty.public_message in refused_group_one.content.decode()
    assert TagGroup.objects.filter(pk=group.pk).exists()

    refused_group_bulk = owner.post(
        group_list_url, _bulk_payload([group.pk], post=True, token=group_bulk_token)
    )
    assert refused_group_bulk.status_code == 200
    group_bulk_html = refused_group_bulk.content.decode()
    assert vault_services.GroupNotEmpty.public_message in group_bulk_html
    assert not _has_token(group_bulk_html)
    assert TagGroup.objects.filter(pk=group.pk).exists()

    # 2. Category with child (single).
    parent = make_category("Cha cấm xóa")
    parent_url = f"/admin/finance/category/{parent.pk}/delete/"
    parent_token = delete_token(owner, parent_url)
    child = make_category("Con cản", parent_id=parent.pk)
    refused_parent = owner.post(parent_url, {**parent_token, "post": "yes"})
    assert refused_parent.status_code == 200
    parent_html = refused_parent.content.decode()
    assert child.name in parent_html
    assert not _has_token(parent_html)
    assert Category.objects.filter(pk=parent.pk).exists()

    # 3. Category with entries (single).
    used_cat = make_category("Danh mục có giao dịch")
    used_cat_url = f"/admin/finance/category/{used_cat.pk}/delete/"
    used_cat_token = delete_token(owner, used_cat_url)
    wallet = _named_wallet("Ví mở")
    entry = finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=used_cat.pk,
        amount="25000",
        occurred_on=date(2026, 12, 20),
        note="",
    )
    refused_cat = owner.post(used_cat_url, {**used_cat_token, "post": "yes"})
    assert refused_cat.status_code == 200
    cat_html = refused_cat.content.decode()
    assert finance_services.CategoryHasEntries.public_message in cat_html
    assert not _has_token(cat_html)
    assert Category.objects.filter(pk=used_cat.pk).exists()

    # 4. Ledger entry of a closed wallet (single & bulk).
    entry_url = f"/admin/finance/ledgerentry/{entry.pk}/delete/"
    ledger_list_url = "/admin/finance/ledgerentry/"
    entry_one_token = delete_token(owner, entry_url)
    entry_bulk_token = bulk_delete_token(owner, ledger_list_url, [entry.pk])

    finance_services.update_wallet(
        wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"closed": True}
    )

    refused_entry_one = owner.post(entry_url, {**entry_one_token, "post": "yes"})
    assert refused_entry_one.status_code == 200
    entry_one_html = refused_entry_one.content.decode()
    assert html_lib.escape(finance_services.WalletClosed.public_message) in entry_one_html
    assert not _has_token(entry_one_html)
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()

    refused_entry_bulk = owner.post(
        ledger_list_url, _bulk_payload([entry.pk], post=True, token=entry_bulk_token)
    )
    assert refused_entry_bulk.status_code == 200
    entry_bulk_html = refused_entry_bulk.content.decode()
    assert html_lib.escape(finance_services.WalletClosed.public_message) in entry_bulk_html
    assert not _has_token(entry_bulk_html)
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()


# --- Menu labels & no bulk action on runs / categories --------------------------------


def test_menu_label_and_no_bulk_delete_on_runs_or_categories(owner: Client) -> None:
    wallet = _named_wallet("Ví menu")
    cat = make_category("Danh mục menu")
    finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="10000",
        occurred_on=date(2026, 12, 20),
        note="",
    )
    ledger_html = owner.get("/admin/finance/ledgerentry/").content.decode()
    assert "Xóa các giao dịch đã chọn" in ledger_html

    # Categories have no bulk delete action and ignore a forged POST.
    cat_html = owner.get("/admin/finance/category/").content.decode()
    assert "delete_selected" not in cat_html
    owner.post(
        "/admin/finance/category/",
        {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(cat.pk)], "post": "yes"},
    )
    assert Category.objects.filter(pk=cat.pk).exists()

    # WorkRuns have no bulk delete action and ignore a forged POST.
    story = make_fiction("Truyện menu")
    run = vault_services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2026")
    )
    run_html = owner.get("/admin/vault/workrun/").content.decode()
    assert "delete_selected" not in run_html
    owner.post(
        "/admin/vault/workrun/",
        {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(run.pk)], "post": "yes"},
    )
    assert WorkRun.objects.filter(pk=run.pk).exists()


# --- Review round 1: empty first page, stale+refused, pagination, cancel, tokens ------


def test_unconfirmed_bulk_delete_when_rows_gone_or_hidden_returns_to_list(owner: Client) -> None:
    group = vault_services.create_group(mode=PRIVATE, name="Nhóm sắp mất")
    tag = vault_services.create_tag(group.pk, mode=PRIVATE, name="Tag sắp mất")
    vault_services.delete_tag(tag.pk, mode=PRIVATE)

    # Pressing "Chạy" after the ticked row disappeared -> back to list with BULK_GONE_MESSAGE.
    tag_list = "/admin/vault/tag/"
    gone = owner.post(tag_list, _bulk_payload([tag.pk], post=False))
    assert gone.status_code == 302
    assert gone["Location"] == tag_list
    assert BULK_GONE_TEXT in owner.get(tag_list).content.decode()

    # Same when the ticked row is hidden in PUBLIC mode (answers identically to unknown id).
    secret_film = make_film("Phim CANARY-PRIVATE", nsfw=True)
    person = make_person("Người thường")
    hidden_credit = people_services.add_credit(
        secret_film.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR
    )
    assert owner.post("/privacy/lock/").status_code == 302
    credit_list = "/admin/people/credit/"
    unknown = new_id()
    actual = owner.post(credit_list, _bulk_payload([hidden_credit.pk], post=False))
    actual_page = _strip_csrf(owner.get(actual["Location"]).content.decode())
    expected = owner.post(credit_list, _bulk_payload([unknown], post=False))
    expected_page = _strip_csrf(owner.get(expected["Location"]).content.decode())
    assert (actual.status_code, actual["Location"]) == (expected.status_code, expected["Location"])
    assert actual_page == expected_page
    assert BULK_GONE_TEXT in actual_page
    assert "CANARY-PRIVATE" not in actual_page


def test_stale_bulk_delete_that_is_also_refused_omits_stale_warning(owner: Client) -> None:
    # Group renamed (stale) AND given a tag (protected): refusal only, no stale warning.
    group = vault_services.create_group(mode=PRIVATE, name="Nhóm vừa đổi vừa cản")
    group_list = "/admin/vault/taggroup/"
    group_token = bulk_delete_token(owner, group_list, [group.pk])

    vault_services.update_group(
        group.pk, mode=PRIVATE, name="Nhóm đổi tên", single_choice=False, position=2
    )
    vault_services.create_tag(group.pk, mode=PRIVATE, name="Tag cản")

    refused_group = owner.post(group_list, _bulk_payload([group.pk], post=True, token=group_token))
    assert refused_group.status_code == 200
    group_html = refused_group.content.decode()
    assert vault_services.GroupNotEmpty.public_message in group_html
    assert STALE_BULK_TEXT not in group_html
    assert not _has_token(group_html)
    assert TagGroup.objects.filter(pk=group.pk).exists()

    # Ledger entry edited (stale) AND wallet closed (protected): refusal only, no stale warning.
    wallet = _named_wallet("Ví vừa đổi vừa đóng")
    cat = make_category("Danh mục thử cản")
    entry = finance_services.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="15000",
        occurred_on=date(2026, 12, 20),
        note="cũ",
    )
    ledger_list = "/admin/finance/ledgerentry/"
    entry_token = bulk_delete_token(owner, ledger_list, [entry.pk])

    finance_services.update_ledger_entry(
        entry.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "mới"}
    )
    finance_services.update_wallet(
        wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"closed": True}
    )

    refused_entry = owner.post(ledger_list, _bulk_payload([entry.pk], post=True, token=entry_token))
    assert refused_entry.status_code == 200
    entry_html = refused_entry.content.decode()
    assert html_lib.escape(finance_services.WalletClosed.public_message) in entry_html
    assert STALE_BULK_TEXT not in entry_html
    assert not _has_token(entry_html)
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()


def test_bulk_delete_form_and_cancel_link_drop_page_param_and_keep_filters(owner: Client) -> None:
    wallet = _named_wallet("Ví nhiều trang")
    cat = make_category("Danh mục nhiều trang")
    rows = LedgerEntry.objects.bulk_create(
        [
            LedgerEntry(
                flow=LedgerFlow.EXPENSE,
                wallet=wallet,
                category=cat,
                amount=1000,
                occurred_on=date(2026, 12, 1),
                note=f"mục {i}",
            )
            for i in range(101)
        ]
    )
    list_url = "/admin/finance/ledgerentry/"
    page2_filtered = f"{list_url}?wallet={wallet.pk}&p=2"
    page2_rows = list(owner.get(page2_filtered).context["cl"].result_list)
    assert len(page2_rows) == 1
    target = page2_rows[0]

    # Confirmation form action and cancel link drop `p=2` while keeping `wallet=<id>`.
    confirm = owner.post(page2_filtered, _bulk_payload([target.pk], post=False))
    assert confirm.status_code == 200
    html = confirm.content.decode()
    expected_qs = f"?wallet={wallet.pk}"
    assert f'<form method="post" action="{expected_qs}">' in html
    assert f'href="{expected_qs}"' in html
    assert "cancel-link" not in html
    assert 'href="#"' not in html
    token = _extract_token(html)

    # Cancel link goes straight back to the filtered list (page 1), even after a stale refusal.
    other = next(row for row in rows if row.pk != target.pk)
    finance_services.update_ledger_entry(
        target.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "đã sửa"}
    )
    stale = owner.post(
        f"{list_url}{expected_qs}", _bulk_payload([target.pk], post=True, token=token)
    )
    assert stale.status_code == 200
    stale_html = stale.content.decode()
    assert f'href="{expected_qs}"' in stale_html
    assert "cancel-link" not in stale_html
    back = owner.get(f"{list_url}{expected_qs}")
    assert back.status_code == 200

    # Unfiltered page 2 drops `p=2` to `?` on both form action and cancel link.
    unfiltered_confirm = owner.post(f"{list_url}?p=2", _bulk_payload([target.pk], post=False))
    assert unfiltered_confirm.status_code == 200
    unfiltered_html = unfiltered_confirm.content.decode()
    assert '<form method="post" action="?">' in unfiltered_html
    assert 'href="?"' in unfiltered_html
    assert "cancel-link" not in unfiltered_html

    # Shorten the list so page 2 no longer exists; posting to the form action still deletes
    # cleanly instead of hitting Django's `?e=1` redirect.
    other.delete()
    fresh_token = _extract_token(stale_html)
    deleted = owner.post(
        f"{list_url}{expected_qs}", _bulk_payload([target.pk], post=True, token=fresh_token)
    )
    assert deleted.status_code == 302
    assert deleted["Location"] == f"{list_url}{expected_qs}"
    assert not LedgerEntry.objects.filter(pk=target.pk).exists()


def test_token_of_sibling_decision_or_run_cannot_delete_another_of_same_parent(
    owner: Client,
) -> None:
    account = make_account("Kênh hai quyết định", handle="kenh_2dec")
    dec_a = people_services.add_decision(
        account.pk, mode=PRIVATE, now=T0, status=FollowStatus.CONSIDERING, reason="A"
    )
    dec_b = people_services.add_decision(
        account.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED, reason="B"
    )
    dec_prefix = "/admin/people/followdecision/"
    token_a = delete_token(owner, f"{dec_prefix}{dec_a.pk}/delete/")
    before = SyncChange.objects.count()
    refused_dec = owner.post(f"{dec_prefix}{dec_b.pk}/delete/", {**token_a, "post": "yes"})
    assert refused_dec.status_code == 302
    assert refused_dec["Location"] == f"{dec_prefix}{dec_b.pk}/change/"
    assert FollowDecision.objects.filter(pk=dec_b.pk).exists()
    assert SyncChange.objects.count() == before

    bulk_token_a = bulk_delete_token(owner, dec_prefix, [dec_a.pk])
    refused_bulk = owner.post(dec_prefix, _bulk_payload([dec_b.pk], post=True, token=bulk_token_a))
    assert refused_bulk.status_code == 200
    assert STALE_BULK_TEXT in refused_bulk.content.decode()
    assert FollowDecision.objects.filter(pk=dec_b.pk).exists()

    story = make_fiction("Truyện hai lần đọc")
    run_a = vault_services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020", note="A")
    )
    run_b = vault_services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2021", note="B")
    )
    run_prefix = "/admin/vault/workrun/"
    run_token_a = delete_token(owner, f"{run_prefix}{run_a.pk}/delete/")
    before_run = SyncChange.objects.count()
    refused_run = owner.post(f"{run_prefix}{run_b.pk}/delete/", {**run_token_a, "post": "yes"})
    assert refused_run.status_code == 302
    assert refused_run["Location"] == f"{run_prefix}{run_b.pk}/change/"
    assert WorkRun.objects.filter(pk=run_b.pk).exists()
    assert SyncChange.objects.count() == before_run


def test_delete_token_ignores_row_order() -> None:
    from django.contrib import admin as django_admin
    from django.test import RequestFactory

    from apps.vault.admin_kit import StaleDeleteMixin

    group = vault_services.create_group(mode=PRIVATE, name="Nhóm thứ tự")
    first = vault_services.create_tag(group.pk, mode=PRIVATE, name="Tag Một")
    second = vault_services.create_tag(group.pk, mode=PRIVATE, name="Tag Hai")
    tag_admin = django_admin.site._registry[Tag]
    assert isinstance(tag_admin, StaleDeleteMixin)
    request = RequestFactory().get("/admin/vault/tag/")
    assert tag_admin._delete_token(request, [first, second]) == tag_admin._delete_token(
        request, [second, first]
    )
