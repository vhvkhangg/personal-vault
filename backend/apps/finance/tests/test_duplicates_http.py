"""HTTP API and Django admin tests for possible duplicate transactions."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from pytest_django.asserts import assertContains

from apps.finance import services
from apps.finance.models import LedgerEntry, LedgerFlow
from apps.finance.tests.factories import (
    MARK,
    NOW,
    PRIVATE,
    book,
    currency_id,
    make_category,
    make_wallet,
    receive_ledger_entry,
    transfer,
    uuid7_at,
)
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id, next_rev
from tests.helpers import (
    FakeClock,
    bulk_delete_token,
    change_token,
    delete_token,
    make_owner_client,
    unlock,
)

pytestmark = pytest.mark.django_db
FORMAT = "application/json"
API_LEDGER = "/api/ledger"
API_DUPLICATES = "/api/ledger/duplicates"
API_NOT_DUPLICATES = "/api/ledger/not-duplicates"
ADMIN_LEDGER = "/admin/finance/ledgerentry/"
ADMIN_DUPLICATES = f"{ADMIN_LEDGER}duplicates/"
START = date(2026, 1, 1)
LATE_DEC = datetime(2026, 12, 26, 18, tzinfo=UTC)  # 27/12 in Vietnam

INTRO_TEXT = (
    "Các giao dịch cùng ví, cùng số tiền, cùng là tiền ra hoặc cùng là tiền vào, "
    "cách nhau không quá 3 ngày. App chỉ liệt kê, không tự xóa hay gộp. "
    "Ghi hai lần thì bấm “Xóa” ở dòng thừa. Đúng là hai lần khác nhau thì bấm “Không trùng”: "
    "nhóm đó không hiện lại nữa."
)
EMPTY_TEXT = "Không có giao dịch nào có thể trùng."
MARKED_TEXT = (
    "Đã ghi là không trùng. Muốn app hỏi lại thì mở một giao dịch trong nhóm và bỏ chọn "
    "“Không trùng”."
)
STALE_TEXT = (
    "Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa ghi gì. Đây là bản mới nhất: xem lại, rồi bấm “Không trùng” lần nữa nếu đúng."
)
DELETE_STALE_TEXT = (
    "Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm “Xóa” lần nữa nếu vẫn cần."
)


@pytest.fixture(autouse=True)
def freeze_finance_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(LATE_DEC))


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _group_forms(html: str) -> list[tuple[str, str]]:
    """Extract (entries, pv_state) hidden inputs for each group form on the duplicates page."""
    entries = re.findall(r'<input type="hidden" name="entries" value="([^"]+)">', html)
    tokens = re.findall(r'<input type="hidden" name="pv_state" value="([^"]+)">', html)
    assert len(entries) == len(tokens)
    return list(zip(entries, tokens, strict=True))


# --- API ------------------------------------------------------------------------------------


def test_api_duplicates_mark_patch_validation_and_both_modes(owner: Client) -> None:
    wallet = make_wallet("Tiền mặt", opened_on=START)
    trashed = make_wallet("Ví rác", opened_on=START)
    cat = make_category("Ăn uống thử")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    hidden = receive_ledger_entry(
        flow=LedgerFlow.EXPENSE, wallet=trashed, category=cat, amount=45000,
        occurred_on=date(2026, 12, 20),
    )  # fmt: skip
    first = services.create_ledger_entry(
        mode=PRIVATE, now=LATE_DEC, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=cat.pk, amount="45000", occurred_on=date(2026, 12, 20), note="Lần 1",
    )  # fmt: skip
    second = services.create_ledger_entry(
        mode=PRIVATE, now=LATE_DEC, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=cat.pk, amount="45000", occurred_on=date(2026, 12, 20), note="Lần 2",
    )  # fmt: skip

    public_list = owner.get(API_DUPLICATES)
    assert public_list.status_code == 200
    expected = [
        {
            "entries": [
                owner.get(f"{API_LEDGER}/{second.pk}").json(),
                owner.get(f"{API_LEDGER}/{first.pk}").json(),
            ]
        }
    ]
    assert public_list.json() == expected
    assert expected[0]["entries"][0]["not_duplicate"] is False

    # Bad bodies on POST /api/ledger/not-duplicates
    bad_bodies: tuple[dict[str, object], ...] = (
        {"entries": []},
        {"entries": [str(new_id()) for _ in range(1001)]},
        {"entries": [str(first.pk)], "extra": True},
        {"entries": ["not-a-uuid"]},
    )
    for bad in bad_bodies:
        assert owner.post(API_NOT_DUPLICATES, bad, content_type=FORMAT).status_code == 422

    # Missing or trashed-wallet id -> 404, nothing marked
    for missing in (new_id(), hidden.pk):
        assert (
            owner.post(
                API_NOT_DUPLICATES, {"entries": [str(first.pk), str(missing)]}, content_type=FORMAT
            ).status_code
            == 404
        )
    assert LedgerEntry.objects.get(pk=first.pk).not_duplicate is False

    # Valid POST -> 204; group disappears; PATCH unticks and rejects bad values
    assert (
        owner.post(
            API_NOT_DUPLICATES, {"entries": [str(first.pk), str(second.pk)]}, content_type=FORMAT
        ).status_code
        == 204
    )
    assert owner.get(API_DUPLICATES).json() == []
    assert owner.get(f"{API_LEDGER}/{first.pk}").json()["not_duplicate"] is True

    # StrictBool rejects 1 / "yes" (422); null reaches service (400)
    assert (
        owner.patch(
            f"{API_LEDGER}/{first.pk}", {"not_duplicate": 1}, content_type=FORMAT
        ).status_code
        == 422
    )
    assert (
        owner.patch(
            f"{API_LEDGER}/{first.pk}", {"not_duplicate": "yes"}, content_type=FORMAT
        ).status_code
        == 422
    )
    assert (
        owner.patch(
            f"{API_LEDGER}/{first.pk}", {"not_duplicate": None}, content_type=FORMAT
        ).status_code
        == 400
    )

    unticked = owner.patch(
        f"{API_LEDGER}/{first.pk}", {"not_duplicate": False}, content_type=FORMAT
    )
    assert unticked.status_code == 200
    assert unticked.json()["not_duplicate"] is False
    public_after = owner.get(API_DUPLICATES).json()
    assert len(public_after) == 1

    # Identical with the PIN
    unlock(owner)
    assert owner.get(API_DUPLICATES).json() == public_after
    assert (
        owner.post(
            API_NOT_DUPLICATES, {"entries": [str(first.pk), str(second.pk)]}, content_type=FORMAT
        ).status_code
        == 204
    )
    assert owner.get(API_DUPLICATES).json() == []


# --- Admin page walk-throughs, texts, columns, escaping, limit ------------------------------


def test_walkthrough_1_entered_twice_and_delete_returns_to_duplicates(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    food = make_category("Ăn uống thử")

    # Empty state & button without a count
    list_empty = owner.get(ADMIN_LEDGER).content.decode()
    assert f'<a href="{ADMIN_DUPLICATES}">Có thể trùng</a>' in list_empty
    assert list_empty.index("Có thể trùng") < list_empty.index("Báo cáo tháng")
    page_empty = owner.get(ADMIN_DUPLICATES)
    assertContains(page_empty, "Giao dịch có thể trùng")
    assertContains(page_empty, INTRO_TEXT)
    assertContains(page_empty, EMPTY_TEXT)

    # Walk-through 1: desktop at 19:40 VN (12:40 UTC) and laptop at 22:15 VN (15:15 UTC)
    desktop_entry = LedgerEntry.objects.create(
        id=uuid7_at(datetime(2026, 12, 25, 12, 40, tzinfo=UTC), seq=1),
        flow=LedgerFlow.EXPENSE,
        wallet=cash,
        category=food,
        amount=250_000,
        occurred_on=date(2026, 12, 25),
        note="Ăn tối",
    )
    laptop_entry = LedgerEntry.objects.create(
        id=uuid7_at(datetime(2026, 12, 25, 15, 15, tzinfo=UTC), seq=2),
        flow=LedgerFlow.EXPENSE,
        wallet=cash,
        category=food,
        amount=250_000,
        occurred_on=date(2026, 12, 25),
        note="",
    )

    list_one = owner.get(ADMIN_LEDGER).content.decode()
    assert f'<a href="{ADMIN_DUPLICATES}">Có thể trùng (1)</a>' in list_one
    assert list_one.index("Có thể trùng (1)") < list_one.index("Báo cáo tháng")

    page = owner.get(ADMIN_DUPLICATES)
    assert page.status_code == 200
    [(_, group_token)] = _group_forms(page.content.decode())
    for expected in (
        "Giao dịch có thể trùng",
        INTRO_TEXT,
        '<th scope="col">Ngày</th>',
        '<th scope="col">Loại</th>',
        '<th scope="col">Ví</th>',
        '<th scope="col">Danh mục</th>',
        '<th scope="col">Số tiền</th>',
        '<th scope="col">Ghi chú</th>',
        '<th scope="col">Nhập lúc</th>',
        "25/12/2026 (cùng ngày)",
        "Chi",
        f"Tiền mặt {MARK}",
        food.name,
        "250 000 VND",
        "Ăn tối",
        "25/12/2026 19:40",
        "25/12/2026 22:15",
        f'<a href="{ADMIN_LEDGER}{laptop_entry.pk}/change/">Sửa</a>',
        (
            f'<a href="{ADMIN_LEDGER}{laptop_entry.pk}/delete/'
            f'?from=duplicates&amp;group={group_token}">Xóa</a>'
        ),
        "Không trùng",
    ):
        assertContains(page, expected)

    # Confirm delete from duplicates -> returns to duplicates page without the group
    delete_url = f"{ADMIN_LEDGER}{laptop_entry.pk}/delete/?from=duplicates&group={group_token}"
    token = delete_token(owner, delete_url)
    deleted = owner.post(delete_url, {"post": "yes", **token})
    assert deleted.status_code == 302
    assert deleted["Location"] == ADMIN_DUPLICATES
    assert not LedgerEntry.objects.filter(pk=laptop_entry.pk).exists()
    assert LedgerEntry.objects.filter(pk=desktop_entry.pk).exists()
    assertContains(owner.get(ADMIN_DUPLICATES), EMPTY_TEXT)


def test_walkthrough_2_habit_marking_and_new_coffee_and_same_day_label(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    coffee = make_category("Cà phê thử")
    for day in range(21, 26):
        services.create_ledger_entry(
            mode=PRIVATE,
            now=LATE_DEC,
            flow=LedgerFlow.EXPENSE,
            wallet_id=cash.pk,
            category_id=coffee.pk,
            amount="45000",
            occurred_on=date(2026, 12, day),
            note=f"Cà phê ngày {day}",
        )

    page = owner.get(ADMIN_DUPLICATES)
    html = page.content.decode()
    assert html.count("</section>") == 1
    # Distinct dates -> no "(cùng ngày)" anywhere
    assert "(cùng ngày)" not in html
    for day in range(21, 26):
        assert f"{day:02d}/12/2026" in html

    [(entries, token)] = _group_forms(html)
    marked = owner.post(ADMIN_DUPLICATES, {"entries": entries, "pv_state": token})
    assert marked.status_code == 302
    assert marked["Location"] == ADMIN_DUPLICATES
    after = owner.get(ADMIN_DUPLICATES)
    assertContains(after, MARKED_TEXT)
    assertContains(after, EMPTY_TEXT)

    # Add coffee on 26/12 -> brings back 26, 25, 24, 23 only
    services.create_ledger_entry(
        mode=PRIVATE,
        now=LATE_DEC,
        flow=LedgerFlow.EXPENSE,
        wallet_id=cash.pk,
        category_id=coffee.pk,
        amount="45000",
        occurred_on=date(2026, 12, 26),
        note="Cà phê ngày 26",
    )
    back = owner.get(ADMIN_DUPLICATES).content.decode()
    for day in (26, 25, 24, 23):
        assert f"Cà phê ngày {day}" in back
    for day in (22, 21):
        assert f"Cà phê ngày {day}" not in back


def test_walkthrough_4_transfer_and_expense_plus_escaping_same_day_and_v4_dash(
    owner: Client,
) -> None:
    bank = make_wallet("Ngân hàng A", opened_on=START)
    cash = make_wallet("Tiền mặt", opened_on=START)
    other = make_category("Khác thử")

    # Transfer + same-day Chi + next-day Chi (with HTML note & non-v7 UUID)
    transfer(bank, cash, "2000000", occurred_on=date(2026, 12, 10))
    services.create_ledger_entry(
        mode=PRIVATE, now=LATE_DEC, flow=LedgerFlow.EXPENSE, wallet_id=bank.pk,
        category_id=other.pk, amount="2000000", occurred_on=date(2026, 12, 10),
        note="<b>Rút tiền</b>",
    )  # fmt: skip
    LedgerEntry.objects.create(
        id=uuid4(),
        flow=LedgerFlow.EXPENSE,
        wallet=bank,
        category=other,
        amount=2_000_000,
        occurred_on=date(2026, 12, 11),
        note="Hôm sau",
    )

    page = owner.get(ADMIN_DUPLICATES)
    html = page.content.decode()
    assert html.count("</section>") == 1
    assert f"Ngân hàng A {MARK} → Tiền mặt {MARK}" in html
    assert "2 000 000 VND" in html
    # "(cùng ngày)" only on 10/12 (two rows), NOT on 11/12 (one row)
    assert "10/12/2026 (cùng ngày)" in html
    assert "11/12/2026 (cùng ngày)" not in html
    assert "11/12/2026" in html
    # Note escaped
    assert "&lt;b&gt;Rút tiền&lt;/b&gt;" in html
    assert "<b>Rút tiền</b>" not in html
    # Non-v7 UUID shows "—" for Nhập lúc
    assert "<td>—</td>" in html


def test_fifty_one_groups_shows_fifty_and_limit_notice(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()
    for index in range(51):
        amount = str(10_000 + index * 1_000)
        book(cash, cat, amount, occurred_on=date(2026, 12, 1))
        book(cash, cat, amount, occurred_on=date(2026, 12, 1))

    assertContains(owner.get(ADMIN_LEDGER), "Có thể trùng (51)")
    page = owner.get(ADMIN_DUPLICATES)
    html = page.content.decode()
    assert html.count("</section>") == 50
    assert (
        "Đang hiện 50 nhóm mới nhất trong 51 nhóm. Xử lý xong nhóm nào thì nhóm cũ hơn hiện ra."
        in html
    )


# --- POST stale / tampered / third-entry-joined / permissions -------------------------------


def test_post_stale_or_bad_token_marks_nothing_and_third_entry_does_not_stop_marking(
    owner: Client,
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()
    a1 = book(cash, cat, "10000", occurred_on=date(2026, 12, 1))
    a2 = book(cash, cat, "10000", occurred_on=date(2026, 12, 1))
    b1 = book(cash, cat, "20000", occurred_on=date(2026, 12, 2))
    b2 = book(cash, cat, "20000", occurred_on=date(2026, 12, 2))

    forms = _group_forms(owner.get(ADMIN_DUPLICATES).content.decode())
    assert len(forms) == 2
    (b_entries, b_token), (a_entries, a_token) = forms

    # Bad / missing / swapped token / bad ids -> nothing marked, no outbox row, warning shown
    before = SyncChange.objects.count()
    for bad_payload in (
        {"entries": a_entries},  # missing token
        {"entries": a_entries, "pv_state": ""},
        {"entries": a_entries, "pv_state": b_token},  # token of another group
        {"entries": "not-a-uuid", "pv_state": a_token},
        {"entries": "", "pv_state": a_token},
        {"entries": f"{a1.pk},{new_id()}", "pv_state": a_token},
    ):
        resp = owner.post(ADMIN_DUPLICATES, bad_payload)
        assert resp.status_code == 302
        assert resp["Location"] == ADMIN_DUPLICATES
        assertContains(owner.get(ADMIN_DUPLICATES), STALE_TEXT)
    assert SyncChange.objects.count() == before
    assert not LedgerEntry.objects.filter(not_duplicate=True).exists()

    # An entry changed meanwhile -> nothing marked, warning
    services.update_ledger_entry(a1.pk, mode=PRIVATE, now=LATE_DEC, changes={"note": "Đã sửa"})
    before = SyncChange.objects.count()
    resp = owner.post(ADMIN_DUPLICATES, {"entries": a_entries, "pv_state": a_token})
    assert resp.status_code == 302
    assertContains(owner.get(ADMIN_DUPLICATES), STALE_TEXT)
    assert SyncChange.objects.count() == before
    assert not LedgerEntry.objects.filter(pk__in=[a1.pk, a2.pk], not_duplicate=True).exists()

    # An entry deleted meanwhile -> nothing marked, warning
    services.delete_ledger_entry(a2.pk, mode=PRIVATE)
    before = SyncChange.objects.count()
    resp = owner.post(ADMIN_DUPLICATES, {"entries": a_entries, "pv_state": a_token})
    assert resp.status_code == 302
    assertContains(owner.get(ADMIN_DUPLICATES), STALE_TEXT)
    assert SyncChange.objects.count() == before
    assert not LedgerEntry.objects.get(pk=a1.pk).not_duplicate

    # A third entry joins group B meanwhile -> does NOT stop marking b1 & b2, and group stays listed
    b3 = book(cash, cat, "20000", occurred_on=date(2026, 12, 2))
    resp = owner.post(ADMIN_DUPLICATES, {"entries": b_entries, "pv_state": b_token})
    assert resp.status_code == 302
    page = owner.get(ADMIN_DUPLICATES)
    assertContains(page, MARKED_TEXT)
    assert LedgerEntry.objects.get(pk=b1.pk).not_duplicate is True
    assert LedgerEntry.objects.get(pk=b2.pk).not_duplicate is True
    assert LedgerEntry.objects.get(pk=b3.pk).not_duplicate is False
    assert page.content.decode().count("</section>") == 1


def test_duplicates_view_methods_and_permissions(owner: Client) -> None:
    assert owner.put(ADMIN_DUPLICATES).status_code == 405
    assert owner.delete(ADMIN_DUPLICATES).status_code == 405
    assert Client().get(ADMIN_DUPLICATES).status_code == 302

    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    assert owner.get(ADMIN_DUPLICATES).status_code == 403
    assert owner.post(ADMIN_DUPLICATES).status_code == 403

    view_perm = Permission.objects.get(codename="view_ledgerentry")
    user.user_permissions.add(view_perm)
    assert owner.get(ADMIN_DUPLICATES).status_code == 200
    assert owner.post(ADMIN_DUPLICATES).status_code == 403

    change_perm = Permission.objects.get(codename="change_ledgerentry")
    user.user_permissions.add(change_perm)
    assert owner.post(ADMIN_DUPLICATES).status_code == 302


# --- Delete return paths & Change form checkbox ---------------------------------------------


def test_delete_return_path_and_stale_delete(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()
    e1 = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    e2 = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    e3 = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))

    # From ledger list -> returns to ledger list
    url1 = f"{ADMIN_LEDGER}{e1.pk}/delete/"
    resp1 = owner.post(url1, {"post": "yes", **delete_token(owner, url1)})
    assert resp1.status_code == 302
    assert resp1["Location"] == ADMIN_LEDGER

    # With any other ?from= value -> returns to ledger list (never follows arbitrary URL)
    url2 = f"{ADMIN_LEDGER}{e2.pk}/delete/?from=https://evil.example"
    resp2 = owner.post(url2, {"post": "yes", **delete_token(owner, url2)})
    assert resp2.status_code == 302
    assert resp2["Location"] == ADMIN_LEDGER

    # Changed meanwhile on normal ledger delete -> redirects to change page as today
    url3 = f"{ADMIN_LEDGER}{e3.pk}/delete/"
    token = delete_token(owner, url3)
    services.update_ledger_entry(e3.pk, mode=PRIVATE, now=LATE_DEC, changes={"note": "Mới"})
    stale = owner.post(url3, {"post": "yes", **token})
    assert stale.status_code == 302
    assert stale["Location"] == f"{ADMIN_LEDGER}{e3.pk}/change/"
    assert LedgerEntry.objects.filter(pk=e3.pk).exists()

    # Missing entry with from=duplicates still answers as today (not our stale-group warning)
    missing = owner.get(f"{ADMIN_LEDGER}{new_id()}/delete/?from=duplicates&group=anything")
    assert missing.status_code == 302
    assert missing["Location"] != ADMIN_DUPLICATES


def test_delete_from_duplicates_requires_matching_group_token(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()

    def group_token_for(entry_id: UUID) -> str:
        forms = _group_forms(owner.get(ADMIN_DUPLICATES).content.decode())
        return next(tok for entries, tok in forms if str(entry_id) in entries.split(","))

    def assert_refused_get(url: str, kept_id: UUID) -> None:
        before = SyncChange.objects.count()
        resp = owner.get(url)
        assert resp.status_code == 302
        assert resp["Location"] == ADMIN_DUPLICATES
        assert LedgerEntry.objects.filter(pk=kept_id).exists()
        assert SyncChange.objects.count() == before
        assertContains(owner.get(ADMIN_DUPLICATES), DELETE_STALE_TEXT)

    def assert_refused_post(url: str, pv_token: dict[str, str], kept_id: UUID) -> None:
        before = SyncChange.objects.count()
        resp = owner.post(url, {"post": "yes", **pv_token})
        assert resp.status_code == 302
        assert resp["Location"] == ADMIN_DUPLICATES
        assert LedgerEntry.objects.filter(pk=kept_id).exists()
        assert SyncChange.objects.count() == before
        assertContains(owner.get(ADMIN_DUPLICATES), DELETE_STALE_TEXT)

    # 1. B deleted between list and delete page (GET sends back).
    a1 = book(cash, cat, "11000", occurred_on=date(2026, 12, 1))
    b1 = book(cash, cat, "11000", occurred_on=date(2026, 12, 1))
    tok1 = group_token_for(a1.pk)
    services.delete_ledger_entry(b1.pk, mode=PRIVATE)
    assert_refused_get(f"{ADMIN_LEDGER}{a1.pk}/delete/?from=duplicates&group={tok1}", a1.pk)

    # 2. B deleted between delete page and confirmation (POST sends back).
    a2 = book(cash, cat, "12000", occurred_on=date(2026, 12, 1))
    b2 = book(cash, cat, "12000", occurred_on=date(2026, 12, 1))
    url2 = f"{ADMIN_LEDGER}{a2.pk}/delete/?from=duplicates&group={group_token_for(a2.pk)}"
    pv2 = delete_token(owner, url2)
    services.delete_ledger_entry(b2.pk, mode=PRIVATE)
    assert_refused_post(url2, pv2, a2.pk)

    # 3. B replaced by C (next-day real coffee): A is in a group with C, not the seen one.
    a3 = book(cash, cat, "13000", occurred_on=date(2026, 12, 1))
    b3 = book(cash, cat, "13000", occurred_on=date(2026, 12, 1))
    url3 = f"{ADMIN_LEDGER}{a3.pk}/delete/?from=duplicates&group={group_token_for(a3.pk)}"
    pv3 = delete_token(owner, url3)
    services.delete_ledger_entry(b3.pk, mode=PRIVATE)
    book(cash, cat, "13000", occurred_on=date(2026, 12, 2))
    assert_refused_post(url3, pv3, a3.pk)

    # 4. B changed meanwhile (note edited).
    a4 = book(cash, cat, "14000", occurred_on=date(2026, 12, 1))
    b4 = book(cash, cat, "14000", occurred_on=date(2026, 12, 1))
    url4 = f"{ADMIN_LEDGER}{a4.pk}/delete/?from=duplicates&group={group_token_for(a4.pk)}"
    pv4 = delete_token(owner, url4)
    services.update_ledger_entry(b4.pk, mode=PRIVATE, now=LATE_DEC, changes={"note": "Sửa B"})
    assert_refused_post(url4, pv4, a4.pk)

    # 5. A changed meanwhile (note edited).
    a5 = book(cash, cat, "15000", occurred_on=date(2026, 12, 1))
    book(cash, cat, "15000", occurred_on=date(2026, 12, 1))
    url5 = f"{ADMIN_LEDGER}{a5.pk}/delete/?from=duplicates&group={group_token_for(a5.pk)}"
    pv5 = delete_token(owner, url5)
    services.update_ledger_entry(a5.pk, mode=PRIVATE, now=LATE_DEC, changes={"note": "Sửa A"})
    assert_refused_post(url5, pv5, a5.pk)

    # 6. A fourth coffee joined a 3-coffee group meanwhile.
    c1 = book(cash, cat, "16000", occurred_on=date(2026, 12, 1))
    book(cash, cat, "16000", occurred_on=date(2026, 12, 2))
    book(cash, cat, "16000", occurred_on=date(2026, 12, 3))
    url6 = f"{ADMIN_LEDGER}{c1.pk}/delete/?from=duplicates&group={group_token_for(c1.pk)}"
    pv6 = delete_token(owner, url6)
    book(cash, cat, "16000", occurred_on=date(2026, 12, 4))
    assert_refused_post(url6, pv6, c1.pk)

    # 7. Missing group, wrong group, or token of another group -> refused on GET and POST.
    other_token = group_token_for(a4.pk)
    a7 = book(cash, cat, "17000", occurred_on=date(2026, 12, 1))
    b7 = book(cash, cat, "17000", occurred_on=date(2026, 12, 1))
    valid_url7 = f"{ADMIN_LEDGER}{a7.pk}/delete/?from=duplicates&group={group_token_for(a7.pk)}"
    pv7 = delete_token(owner, valid_url7)
    for bad_url in (
        f"{ADMIN_LEDGER}{a7.pk}/delete/?from=duplicates",
        f"{ADMIN_LEDGER}{a7.pk}/delete/?from=duplicates&group=wrong",
        f"{ADMIN_LEDGER}{a7.pk}/delete/?from=duplicates&group={other_token}",
    ):
        assert_refused_get(bad_url, a7.pk)
        assert_refused_post(bad_url, pv7, a7.pk)

    # 8. Normal pv_state check still runs when group token matches.
    bad_pv = owner.post(valid_url7, {"post": "yes", "pv_state": "wrong"})
    assert bad_pv.status_code == 302
    assert bad_pv["Location"] == f"{ADMIN_LEDGER}{a7.pk}/change/"
    assert LedgerEntry.objects.filter(pk=a7.pk).exists()

    # 9. Ordinary case: unchanged group deletes A, bumps B's rev, returns to duplicates.
    b7_rev_before = b7.rev
    deleted = owner.post(valid_url7, {"post": "yes", **pv7})
    assert deleted.status_code == 302
    assert deleted["Location"] == ADMIN_DUPLICATES
    assert not LedgerEntry.objects.filter(pk=a7.pk).exists()
    b7.refresh_from_db()
    assert b7.rev != b7_rev_before

    # 10. Deleting from ledger list stays as it is even for a lonely entry.
    list_url = f"{ADMIN_LEDGER}{a1.pk}/delete/"
    deleted_list = owner.post(list_url, {"post": "yes", **delete_token(owner, list_url)})
    assert deleted_list.status_code == 302
    assert deleted_list["Location"] == ADMIN_LEDGER
    assert not LedgerEntry.objects.filter(pk=a1.pk).exists()


def test_change_form_shows_not_duplicate_only_when_marked_and_unticking_restores_group(
    owner: Client,
) -> None:
    usd = make_wallet("Ví USD", opened_on=START, currency_id=currency_id("USD"))
    vnd = make_wallet("Tiền mặt", opened_on=START)
    first = transfer(usd, vnd, "100.00", to_amount="2540000", occurred_on=date(2026, 12, 5))
    second = transfer(usd, vnd, "100.00", to_amount="2540000", occurred_on=date(2026, 12, 5))

    # Add form never has not_duplicate
    add_page = owner.get(f"{ADMIN_LEDGER}add/")
    assert "not_duplicate" not in add_page.context["adminform"].form.fields

    # Change form for unmarked entry has no not_duplicate, keeps rate_text and pv_state
    change_url = f"{ADMIN_LEDGER}{first.pk}/change/"
    unmarked_page = owner.get(change_url)
    assert "not_duplicate" not in unmarked_page.context["adminform"].form.fields
    assert "pv_state" in unmarked_page.context["adminform"].form.fields
    assertContains(unmarked_page, "1 USD = 25 400 VND")

    # Mark the group -> gone from duplicates; change form shows not_duplicate, rate_text, pv_state.
    services.mark_not_duplicates([first.pk, second.pk], mode=PRIVATE)
    assertContains(owner.get(ADMIN_DUPLICATES), EMPTY_TEXT)

    marked_page = owner.get(change_url)
    form = marked_page.context["adminform"].form
    assert "not_duplicate" in form.fields
    assert "pv_state" in form.fields
    assertContains(marked_page, "1 USD = 25 400 VND")
    assertContains(marked_page, "Bỏ chọn để app hỏi lại giao dịch này có bị ghi hai lần không.")

    # Saving a note edit while leaving not_duplicate ticked keeps the mark intact.
    note_token = change_token(owner, change_url)
    kept = owner.post(
        change_url,
        {
            "flow": LedgerFlow.TRANSFER,
            "wallet": str(usd.pk),
            "amount": "100.00",
            "category": "",
            "to_wallet": str(vnd.pk),
            "to_amount": "2540000",
            "occurred_on": "2026-12-05",
            "note": f"Ghi chú mới {MARK}",
            "not_duplicate": "on",
            **note_token,
        },
    )
    assert kept.status_code == 302
    first.refresh_from_db()
    assert (first.not_duplicate, first.note) == (True, f"Ghi chú mới {MARK}")

    # Walk-through 5: untick not_duplicate and save -> group is listed again
    token = change_token(owner, change_url)
    saved = owner.post(
        change_url,
        {
            "flow": LedgerFlow.TRANSFER,
            "wallet": str(usd.pk),
            "amount": "100.00",
            "category": "",
            "to_wallet": str(vnd.pk),
            "to_amount": "2540000",
            "occurred_on": "2026-12-05",
            "note": f"Ghi chú mới {MARK}",
            # Checkbox omitted => False (unticked)
            **token,
        },
    )
    assert saved.status_code == 302
    first.refresh_from_db()
    assert first.not_duplicate is False
    assert owner.get(ADMIN_DUPLICATES).content.decode().count("</section>") == 1


# --- Query count scales flat ----------------------------------------------------------------


def test_query_count_is_constant_between_five_and_fifty_groups(owner: Client) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()

    def add_groups(start: int, end: int) -> None:
        for i in range(start, end):
            amount = str(10_000 + i * 1_000)
            book(cash, cat, amount, occurred_on=START)
            book(cash, cat, amount, occurred_on=START)

    add_groups(0, 5)
    # Warm up session/permissions queries then capture exact counts at 5 groups.
    owner.get(ADMIN_DUPLICATES)
    owner.get(ADMIN_LEDGER)

    with CaptureQueriesContext(connection) as dup_5:
        assert owner.get(ADMIN_DUPLICATES).status_code == 200
    with CaptureQueriesContext(connection) as list_5:
        assert owner.get(ADMIN_LEDGER).status_code == 200

    add_groups(5, 50)
    with CaptureQueriesContext(connection) as dup_50:
        assert owner.get(ADMIN_DUPLICATES).status_code == 200
    with CaptureQueriesContext(connection) as list_50:
        assert owner.get(ADMIN_LEDGER).status_code == 200

    assert len(dup_50) == len(dup_5)
    assert len(list_50) == len(list_5)


def test_ordinary_admin_api_and_bulk_deletes_bump_partners(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category("Cà phê")

    # Ordinary admin delete page (no ?from=duplicates) bumps its partner.
    a1 = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    a2 = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    a2_rev = a2.rev
    delete_url = f"{ADMIN_LEDGER}{a1.pk}/delete/"
    assert (
        owner.post(delete_url, {"post": "yes", **delete_token(owner, delete_url)}).status_code
        == 302
    )
    a2.refresh_from_db()
    assert a2.rev == next_rev(a2_rev, f"kept_duplicate:{a1.pk}")

    # API delete bumps its partner too.
    b1 = book(cash, cat, "55000", occurred_on=date(2026, 12, 2))
    b2 = book(cash, cat, "55000", occurred_on=date(2026, 12, 2))
    b2_rev = b2.rev
    assert owner.delete(f"{API_LEDGER}/{b1.pk}").status_code == 204
    b2.refresh_from_db()
    assert b2.rev == next_rev(b2_rev, f"kept_duplicate:{b1.pk}")

    # Bulk delete in admin works row by row: kept partner bumped, pair deleted together both gone.
    c1 = book(cash, cat, "65000", occurred_on=date(2026, 12, 3))
    c2 = book(cash, cat, "65000", occurred_on=date(2026, 12, 3))
    d1 = book(cash, cat, "75000", occurred_on=date(2026, 12, 4))
    d2 = book(cash, cat, "75000", occurred_on=date(2026, 12, 4))
    c2_rev = c2.rev
    selected = [c1.pk, d1.pk, d2.pk]
    resp = owner.post(
        ADMIN_LEDGER,
        {
            "action": "delete_selected",
            "post": "yes",
            ACTION_CHECKBOX_NAME: selected,
            **bulk_delete_token(owner, ADMIN_LEDGER, selected),
        },
    )
    assert resp.status_code == 302
    assert not LedgerEntry.objects.filter(pk__in=selected).exists()
    c2.refresh_from_db()
    assert c2.rev == next_rev(c2_rev, f"kept_duplicate:{c1.pk}")
