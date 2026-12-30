from datetime import date
from html import escape
from typing import Any
from uuid import UUID

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.test import Client
from django.utils import timezone

from apps.finance import selectors, services
from apps.finance.models import CategoryFlow, LedgerEntry, LedgerFlow, Wallet
from apps.finance.tests.factories import (
    MARK,
    NOW,
    PRIVATE,
    currency_id,
    make_category,
    make_wallet,
    receive_ledger_entry,
)
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from tests.helpers import (
    bulk_delete_token,
    change_token,
    delete_token,
    make_owner_client,
    unlock,
)

pytestmark = pytest.mark.django_db
FORMAT = "application/json"
LEDGER = "/api/ledger"
ADMIN = "/admin/finance/ledgerentry/"
WALLETS = "/admin/finance/wallet/"
START = date(2020, 1, 1)


def _ready() -> Client:
    """The API and the admin after the login: money needs no PIN."""
    client = make_owner_client()
    assert client.get(ADMIN).status_code == 200
    return client


def _values(**overrides: Any) -> dict[str, Any]:
    wallet = make_wallet("Tiền mặt", opened_on=START)
    root = make_category("Ăn uống thử")
    child = make_category("Cà phê thử", parent_id=root.pk)
    return {
        "flow": "expense",
        "wallet": str(wallet.pk),
        "amount": "45000",
        "category": str(child.pk),
        "note": f"Cà phê sáng {MARK}",
    } | overrides


def test_ledger_http_paging_write_statuses_and_wallet_balance_without_the_pin() -> None:
    client = make_owner_client()
    values = _values()
    assert client.get(LEDGER).json() == {"items": [], "count": 0}
    made = client.post(LEDGER, values, content_type=FORMAT)
    assert made.status_code == 201, made.content
    row = made.json()
    assert row == {
        "id": row["id"],
        "currency": "VND",
        "to_wallet": None,
        "to_amount": None,
        "to_currency": None,
        "occurred_on": timezone.localdate().isoformat(),
        "not_duplicate": False,
        "source": "manual",
        **values,
    }
    detail = f"{LEDGER}/{row['id']}"
    assert client.get(detail).json() == row
    assert client.get(f"/api/wallets/{values['wallet']}").json()["balance"] == "1455000"
    assert client.get("/api/wallets").json()[0]["balance"] == "1455000"
    updated = client.patch(detail, {"amount": "45001"}, content_type=FORMAT)
    assert updated.status_code == 200
    assert updated.json()["amount"] == "45001"
    assert client.patch(detail, {"amount": "0"}, content_type=FORMAT).status_code == 400
    assert client.patch(detail, {"unknown": True}, content_type=FORMAT).status_code == 422
    another = client.post(LEDGER, values, content_type=FORMAT).json()
    assert client.get(
        LEDGER,
        {
            "wallet": values["wallet"],
            "flow": "expense",
            "category": values["category"],
            "from": START,
            "to": timezone.localdate(),
            "limit": 1,
        },
    ).json() == {"items": [another], "count": 2}
    assert client.get(LEDGER, {"offset": 1, "limit": 1}).json()["items"] == [updated.json()]
    assert client.delete(detail).status_code == 204
    assert client.get(detail).status_code == client.delete(detail).status_code == 404
    assert (
        client.post(LEDGER, values | {"wallet": str(new_id())}, content_type=FORMAT).status_code
        == 404
    )
    for payload, status in (
        (values | {"category": str(new_id())}, 404),
        (values | {"flow": "transfer", "category": None, "to_wallet": values["wallet"]}, 400),
        (values | {"flow": "transfer", "category": None, "to_wallet": str(new_id())}, 404),
    ):
        assert client.post(LEDGER, payload, content_type=FORMAT).status_code == status

    shown = client.get(LEDGER).json()
    unlock(client)
    assert client.get(LEDGER).json() == shown == {"items": [another], "count": 1}


def test_admin_expense_defaults_options_validation_and_wallet_link() -> None:
    client = _ready()
    add = ADMIN + "add/"
    empty = client.get(add)
    field = empty.context["adminform"].form["wallet"]
    assert field.help_text == "Chưa có ví đang dùng: thêm ví ở Tài chính → Ví trước."
    values = _values()
    form = client.get(add).context["adminform"].form
    assert form["flow"].value() == "expense"
    assert [value for value, _ in form.fields["flow"].choices] == ["expense", "income", "transfer"]
    assert form["amount"].help_text == (
        "Ví dụ: 45000 (VND), 12.34 (USD). Luôn là số dương: Loại cho biết tiền vào hay ra. "
        "Không dùng dấu ngăn hàng nghìn."
    )
    assert form["to_amount"].help_text == (
        "Chỉ khi hai ví khác tiền tệ, ví dụ 2540000 khi đổi 100 USD sang ví VND. "
        "Cùng tiền tệ thì để trống."
    )
    assert form["note"].help_text == "Ví dụ: Cà phê với bạn. Tối đa 200 ký tự."
    assert str(form["wallet"].value()) == values["wallet"]
    assert form["occurred_on"].help_text == (
        "Ví dụ: 29/12/2026. Để trống: hôm nay. Không sau hôm nay."
    )
    assert form["category"].help_text == "Không biết chọn gì thì chọn Khác."
    html = client.get(add).content.decode()
    assert f"Tiền mặt {MARK} · VND" in html
    assert f"Chi · Ăn uống thử {MARK} \u203a Cà phê thử {MARK}" in html
    assert 'data-flow="expense"' in html
    assert "finance/ledger-form.js" in html
    wrong = client.post(add, values | {"amount": "1.500.000"})
    assert services.InvalidLedgerAmount.public_message in wrong.content.decode()
    income = make_category("Lương thử", flow=CategoryFlow.INCOME)
    wrong = client.post(add, values | {"category": income.pk})
    assert services.InvalidLedgerCategory.public_message in wrong.content.decode()
    wrong = client.post(add, values | {"occurred_on": "2019-12-31"})
    assert services.LedgerBeforeWalletStart.public_message in wrong.content.decode()
    assert client.post(add, values).status_code == 302
    entry = LedgerEntry.objects.get()
    assert entry.amount == 45000
    listing = client.get(ADMIN)
    assert b"45 000 VND" in listing.content
    assert not listing.context["cl"].search_fields
    wallets = client.get(WALLETS).content.decode()
    assert "1 455 000 VND" in wallets
    assert "Số dư" in wallets
    assert f"{ADMIN}?wallet={values['wallet']}" in wallets
    assert list(
        client.get(
            ADMIN,
            {
                "wallet": values["wallet"],
                "occurred_on__month": entry.occurred_on.month,
                "occurred_on__year": entry.occurred_on.year,
            },
        )
        .context["cl"]
        .result_list
    ) == [entry]
    wallet_change = client.get(f"{WALLETS}{values['wallet']}/change/").content.decode()
    assert "Số dư hiện tại" in wallet_change
    assert "Ví không dùng nữa thì chọn ô này" in wallet_change
    change = f"{ADMIN}{entry.pk}/change/"
    wrong = client.post(change, change_token(client, change) | values | {"occurred_on": ""})
    date_field = wrong.context["adminform"].form["occurred_on"]
    assert date_field.errors == ["Cần ngày giao dịch."]
    assert date_field.help_text == "Ví dụ: 29/12/2026. Không sau hôm nay."


def test_admin_income_transfer_rate_and_service_deletes() -> None:
    client = _ready()
    values = _values()
    bank = make_wallet("Ngân hàng thử", opened_on=START)
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"), opened_on=START)
    income = make_category("Lương thử", flow=CategoryFlow.INCOME)
    add = ADMIN + "add/"
    common = {"note": f"Thử {MARK}", "occurred_on": timezone.localdate().isoformat()}
    assert (
        client.post(
            add,
            common
            | {"flow": "income", "wallet": bank.pk, "amount": "20000000", "category": income.pk},
        ).status_code
        == 302
    )
    transfer = common | {
        "flow": "transfer",
        "wallet": bank.pk,
        "to_wallet": values["wallet"],
        "amount": "2000000",
    }
    assert client.post(add, transfer).status_code == 302
    assert selectors.get_wallet(bank.pk, mode=PRIVATE).balance == 19500000
    assert (
        client.post(
            add,
            transfer
            | {"wallet": usd.pk, "to_wallet": bank.pk, "amount": "100", "to_amount": "2540000"},
        ).status_code
        == 302
    )
    entry = LedgerEntry.objects.get(wallet=usd)
    change = f"{ADMIN}{entry.pk}/change/"
    assert "1 USD = 25 400 VND" in client.get(change).content.decode()
    assert "100.00 USD → 2 540 000 VND" in client.get(ADMIN).content.decode()
    entry_delete = f"{ADMIN}{entry.pk}/delete/"
    assert (
        client.post(entry_delete, {**delete_token(client, entry_delete), "post": "yes"}).status_code
        == 302
    )
    assert SyncChange.objects.filter(entity_id=entry.pk, operation="tombstone").exists()

    remaining = list(LedgerEntry.objects.all())
    single = f"{ADMIN}{remaining[0].pk}/delete/"
    single_token = delete_token(client, single)
    bulk_ids = [row.pk for row in remaining]
    bulk_token = bulk_delete_token(client, ADMIN, bulk_ids)
    services.update_wallet(bank.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    assert "Ví đã đóng" in client.post(single, {**single_token, "post": "yes"}).content.decode()
    assert LedgerEntry.objects.count() == 2
    bulk = {
        "action": "delete_selected",
        "post": "yes",
        ACTION_CHECKBOX_NAME: bulk_ids,
    }
    assert "Ví đã đóng" in client.post(ADMIN, {**bulk, **bulk_token}, follow=True).content.decode()
    assert LedgerEntry.objects.count() == 2
    form = client.get(f"{ADMIN}{remaining[0].pk}/change/").context["adminform"].form
    assert str(bank.pk) in str(form["wallet"])
    assert str(bank.pk) not in str(client.get(add).context["adminform"].form["wallet"])
    closed = client.post(add, transfer)
    assert "Ví đã đóng" in closed.content.decode()
    services.update_wallet(bank.pk, mode=PRIVATE, now=NOW, changes={"closed": False})
    assert (
        client.post(ADMIN, {**bulk, **bulk_delete_token(client, ADMIN, bulk_ids)}).status_code
        == 302
    )
    assert not LedgerEntry.objects.exists()
    assert (
        SyncChange.objects.filter(
            entity_id__in=[row.pk for row in remaining], operation="tombstone"
        ).count()
        == 2
    )


def test_patch_same_currency_transfer_updates_both_wallets() -> None:
    client = _ready()
    source = make_wallet("Ví gửi", opened_on=START)
    target = make_wallet("Ví nhận", opened_on=START)
    response = client.post(
        LEDGER,
        {
            "flow": "transfer",
            "wallet": str(source.pk),
            "to_wallet": str(target.pk),
            "amount": "200000",
            "note": f"Chuyển thử {MARK}",
        },
        content_type=FORMAT,
    )
    assert response.status_code == 201, response.content

    edited = client.patch(
        f"{LEDGER}/{response.json()['id']}", {"amount": "250000"}, content_type=FORMAT
    )
    assert edited.status_code == 200, edited.content
    assert (edited.json()["amount"], edited.json()["to_amount"]) == ("250000", "250000")
    assert client.get(f"/api/wallets/{source.pk}").json()["balance"] == "1250000"
    assert client.get(f"/api/wallets/{target.pk}").json()["balance"] == "1750000"


def test_admin_change_saves_ledger_edits_and_records_each_once() -> None:
    client = _ready()
    source = make_wallet("Ví USD", currency_id=currency_id("USD"), opened_on=START)
    target = make_wallet("Ví USD nhận", currency_id=currency_id("USD"), opened_on=START)
    eur = make_wallet("Ví EUR", currency_id=currency_id("EUR"), opened_on=START)
    category = make_category("Chi thử")
    transfer = {
        "flow": "transfer",
        "wallet": source.pk,
        "to_wallet": target.pk,
        "amount": "10.00",
        "note": f"Chuyển thử {MARK}",
        "occurred_on": START.isoformat(),
    }
    assert client.post(ADMIN + "add/", transfer, follow=True).status_code == 200
    entry = LedgerEntry.objects.get()
    change = f"{ADMIN}{entry.pk}/change/"

    def save(values: dict[str, Any]) -> None:
        before, old_rev = SyncChange.objects.count(), entry.rev
        response = client.post(change, change_token(client, change) | values)
        assert response.status_code == 302, response.context["adminform"].form.errors
        entry.refresh_from_db()
        assert SyncChange.objects.count() == before + 1
        assert SyncChange.objects.get(entity_id=entry.pk, rev=entry.rev).base_rev == old_rev

    resized = transfer | {"amount": "12.50"}
    save(resized)
    assert (entry.flow, entry.amount, entry.to_amount) == ("transfer", 1250, 1250)

    expense = resized | {
        "flow": "expense",
        "category": category.pk,
        "to_wallet": "",
        "to_amount": "",
    }
    save(expense)
    assert (entry.flow, entry.category_id, entry.to_wallet_id, entry.to_amount) == (
        "expense",
        category.pk,
        None,
        None,
    )

    save(expense | {"wallet": eur.pk})
    assert (entry.wallet_id, entry.amount) == (eur.pk, 1250)


def test_admin_change_keeps_the_amount_typed_for_a_new_destination_currency() -> None:
    client = _ready()
    source = make_wallet("Ví VND", opened_on=START)
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"), opened_on=START)
    eur = make_wallet("Ví EUR", currency_id=currency_id("EUR"), opened_on=START)
    transfer = {
        "flow": "transfer",
        "wallet": source.pk,
        "to_wallet": usd.pk,
        "amount": "450000",
        "to_amount": "12.50",
        "note": f"Đổi thử {MARK}",
        "occurred_on": START.isoformat(),
    }
    assert client.post(ADMIN + "add/", transfer, follow=True).status_code == 200
    entry = LedgerEntry.objects.get()
    before, old_rev = SyncChange.objects.count(), entry.rev

    change = f"{ADMIN}{entry.pk}/change/"
    response = client.post(change, change_token(client, change) | transfer | {"to_wallet": eur.pk})
    assert response.status_code == 302, response.context["adminform"].form.errors
    entry.refresh_from_db()
    assert (entry.to_wallet_id, entry.to_amount) == (eur.pk, 1250)
    assert SyncChange.objects.count() == before + 1
    assert SyncChange.objects.get(entity_id=entry.pk, rev=entry.rev).base_rev == old_rev


def test_category_confirmation_links_to_ledger_without_entry_ids() -> None:
    client = _ready()
    wallet = make_wallet("Ví nhận giao dịch", opened_on=START)
    root = make_category("Ăn uống thử")
    child = make_category("Cà phê thử", parent_id=root.pk)
    vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    page = f"/admin/finance/category/{child.pk}/delete/"
    token = delete_token(client, page)
    entry = receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=wallet,
        amount=45000,
        category=child,
        occurred_on=START,
    )
    for response in (client.get(page), client.post(page, {**token, "post": "yes"})):
        html = response.content.decode()
        assert (
            "Danh mục đang có giao dịch: chuyển các giao dịch đó sang danh mục khác trước. "
            "Giao dịch của ví trong thùng rác chỉ hiện lại khi lấy ví ra khỏi thùng rác."
        ) in html
        assert f"{ADMIN}?category={child.pk}" in html
        assert str(entry.pk) not in html
    linked = f"{ADMIN}?category={child.pk}"
    assert list(client.get(linked).context["cl"].result_list) == []
    vault.restore_entry(wallet.pk, mode=PRIVATE, now=NOW)
    assert list(client.get(linked).context["cl"].result_list) == [entry]


def test_wallet_delete_refused_in_api_and_admin_when_wallet_has_entries() -> None:
    from apps.vault.models import SyncChange

    client = _ready()
    # Create the empty wallet first so admin's queryset reaches it before the used wallet.
    empty = make_wallet("Ví trống", opened_on=START)
    values = _values()
    assert client.post(LEDGER, values, content_type=FORMAT).status_code == 201
    used_id = values["wallet"]
    assert list(
        selectors.ordered_wallet_admin_rows(mode=PRIVATE)
        .filter(pk__in=[empty.pk, UUID(used_id)])
        .values_list("pk", flat=True)
    ) == [empty.pk, UUID(used_id)]

    # API refuses trashing a wallet with entries and returns the module's text.
    refused = client.post(f"/api/entries/{used_id}/trash")
    assert refused.status_code == 400
    assert refused.json() == {"detail": services.WalletHasEntries.public_message}
    assert Wallet.objects.get(pk=used_id).deleted_at is None

    # API refuses purging a trashed wallet that received an entry from the other machine.
    trashed = make_wallet("Ví thùng rác", opened_on=START)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=trashed,
        amount=10000,
        category=selectors.get_category(UUID(values["category"])),
        occurred_on=START,
    )
    purge_refused = client.delete(f"/api/trash/{trashed.pk}")
    assert purge_refused.status_code == 400
    assert purge_refused.json() == {"detail": services.WalletHasEntries.public_message}
    assert Wallet.objects.filter(pk=trashed.pk).exists()

    # Single admin delete shows WalletHasEntries + link and deletes nothing.
    single_url = f"{WALLETS}{used_id}/delete/"
    expected_html = escape(services.WalletHasEntries.public_message)
    for response in (client.get(single_url), client.post(single_url, {"post": "yes"})):
        assert response.status_code == 200
        html = response.content.decode()
        assert expected_html in html
        assert f"{ADMIN}?wallet={used_id}" in html
    assert Wallet.objects.get(pk=used_id).deleted_at is None

    # Bulk admin delete of [empty, used] deletes NEITHER (all or none) and links to entries.
    bulk = {
        "action": "delete_selected",
        ACTION_CHECKBOX_NAME: [str(empty.pk), used_id],
    }
    for payload in (bulk, bulk | {"post": "yes"}):
        response = client.post(WALLETS, payload)
        assert response.status_code == 200
        html = response.content.decode()
        assert expected_html in html
        assert f"{ADMIN}?wallet={used_id}" in html
    assert Wallet.objects.get(pk=empty.pk).deleted_at is None
    assert Wallet.objects.get(pk=used_id).deleted_at is None

    # Even if a guard fails inside delete_queryset/delete_view (e.g. a concurrent entry),
    # EntryAdminMixin rolls back the whole batch (all or none) and shows the error message.
    from apps.finance.admin import WalletAdmin

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            WalletAdmin,
            "get_deleted_objects",
            lambda self, objs, req: ([f"{o} → Thùng rác" for o in objs], {}, set(), []),
        )
        raced_single = client.post(single_url, {"post": "yes"}, follow=True)
        assert expected_html in raced_single.content.decode()
        assert Wallet.objects.get(pk=used_id).deleted_at is None

        changes_before = SyncChange.objects.count()
        raced_bulk = client.post(WALLETS, bulk | {"post": "yes"}, follow=True)
        assert expected_html in raced_bulk.content.decode()
        assert Wallet.objects.get(pk=empty.pk).deleted_at is None
        assert Wallet.objects.get(pk=used_id).deleted_at is None
        assert SyncChange.objects.count() == changes_before


def test_ledger_markdown_exports_the_live_rows_in_order_without_the_pin() -> None:
    client = make_owner_client()
    values = _values()
    expense = client.post(
        LEDGER, values | {"occurred_on": START.isoformat()}, content_type=FORMAT
    ).json()
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"), opened_on=START)
    transfer = {
        "flow": "transfer",
        "wallet": str(usd.pk),
        "to_wallet": values["wallet"],
        "amount": "100",
        "to_amount": "2540000",
        "note": f"Đổi thử {MARK}",
    }
    assert client.post(LEDGER, transfer, content_type=FORMAT).status_code == 201
    trashed_usd = make_wallet("Ví USD ẩn", currency_id=currency_id("USD"), opened_on=START)
    vault.trash_entry(trashed_usd.pk, mode=PRIVATE, now=NOW)
    hidden_note = f"Giao dịch ví ẩn {MARK}"
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=trashed_usd,
        amount=5000,
        to_wallet=Wallet.objects.get(pk=values["wallet"]),
        to_amount=1270000,
        occurred_on=START,
        note=hidden_note,
    )
    url = "/api/export/ledger"
    exported = client.get(url)
    assert exported["Content-Disposition"] == 'attachment; filename="ledger.md"'
    markdown = exported.content.decode()
    assert (
        "| Ngày | Loại | Ví | Danh mục | Số tiền | Đến ví | Số tiền nhận | Tỷ giá | Ghi chú |"
        in markdown
    )
    assert f"Ăn uống thử {MARK} \u203a Cà phê thử {MARK}" in markdown
    assert "45000 VND" in markdown
    assert "1 USD = 25 400 VND" in markdown
    assert markdown.index(transfer["note"]) < markdown.index(expense["note"])
    assert hidden_note not in markdown
    wallets = client.get("/api/export/wallets").content.decode()
    assert "| Số dư đầu | Số dư |" in wallets
    assert "3995000 VND" in wallets


def test_same_currency_transfer_becoming_cross_currency_requires_to_amount_in_admin_and_api() -> (
    None
):
    client = _ready()
    vnd_from = make_wallet("Ví VND gửi", opened_on=START)
    vnd_to = make_wallet("Ví VND nhận", opened_on=START)
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"), opened_on=START)
    entry = services.create_ledger_entry(
        mode=PRIVATE,
        now=NOW,
        flow=LedgerFlow.TRANSFER,
        wallet_id=vnd_from.pk,
        to_wallet_id=vnd_to.pk,
        amount="1000000",
        occurred_on=START,
        note=MARK,
    )

    # API refuses without to_amount, saves with it.
    before = SyncChange.objects.count()
    refused_api = client.patch(
        f"{LEDGER}/{entry.pk}",
        {"wallet": str(usd.pk), "amount": "100.00"},
        content_type=FORMAT,
    )
    assert refused_api.status_code == 400
    assert refused_api.json() == {"detail": services.TransferAmountNeeded.public_message}
    assert SyncChange.objects.count() == before

    # Admin form leaves to_amount blank as shown -> refused, saved once entered.
    change = f"{ADMIN}{entry.pk}/change/"
    page = client.get(change)
    assert page.context["adminform"].form["to_amount"].value() == ""
    # Admin form: changing destination wallet from VND to USD with blank to_amount asks for it.
    posted_dest = {
        **change_token(client, change),
        "flow": "transfer",
        "wallet": vnd_from.pk,
        "to_wallet": usd.pk,
        "amount": "1000000",
        "to_amount": "",
        "occurred_on": START.isoformat(),
        "note": MARK,
    }
    refused_dest = client.post(change, posted_dest)
    assert refused_dest.status_code == 200
    assert services.TransferAmountNeeded.public_message in (
        refused_dest.context["adminform"].form.non_field_errors()
    )
    assert SyncChange.objects.count() == before

    saved_dest = client.post(
        change, change_token(client, change) | posted_dest | {"to_amount": "40.00"}
    )
    assert saved_dest.status_code == 302
    entry.refresh_from_db()
    assert (entry.wallet_id, entry.to_wallet_id, entry.amount, entry.to_amount) == (
        vnd_from.pk,
        usd.pk,
        1000000,
        4000,
    )

    # Restore to VND -> VND and verify changing source wallet to USD also requires to_amount.
    services.update_ledger_entry(entry.pk, mode=PRIVATE, now=NOW, changes={"to_wallet": vnd_to.pk})
    before = SyncChange.objects.count()
    posted = {
        **change_token(client, change),
        "flow": "transfer",
        "wallet": usd.pk,
        "to_wallet": vnd_to.pk,
        "amount": "100.00",
        "to_amount": "",
        "occurred_on": START.isoformat(),
        "note": MARK,
    }
    refused_admin = client.post(change, posted)
    assert refused_admin.status_code == 200
    assert services.TransferAmountNeeded.public_message in (
        refused_admin.context["adminform"].form.non_field_errors()
    )
    assert SyncChange.objects.count() == before

    saved = client.post(change, change_token(client, change) | posted | {"to_amount": "2540000"})
    assert saved.status_code == 302
    entry.refresh_from_db()
    assert (entry.wallet_id, entry.amount, entry.to_amount) == (usd.pk, 10000, 2540000)
