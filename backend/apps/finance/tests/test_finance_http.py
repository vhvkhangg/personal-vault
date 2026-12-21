import json
from datetime import date
from urllib.parse import unquote_plus

import pytest
from django.test import Client
from django.utils import timezone

from apps.finance import selectors, services
from apps.finance.admin import WALLET_DATE_REQUIRED
from apps.finance.models import Category, CategoryFlow, Wallet, WalletType
from apps.finance.tests.factories import (
    CANARY,
    NOW,
    PRIVATE,
    currency_id,
    make_category,
    make_wallet,
)
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from tests.helpers import change_token, form_token, make_owner_client, unlock

pytestmark = pytest.mark.django_db
FORMAT = "application/json"
REFUSAL = {"detail": "Mở khóa chế độ riêng tư (PIN) để dùng phần Tài chính."}


def _wallet_payload() -> dict[str, object]:
    return {
        'names': [
            {'text': f'Ví web {CANARY}', 'language': 'vi'},
            {'text': f'Alias {CANARY}', 'language': 'en'},
        ],
        'wallet_type': 'cash', 'currency': str(currency_id('USD')), 'opening_balance': '-12.3',
        'note': f'Ghi chú {CANARY}',
    }  # fmt: skip


def test_wallet_http_contract() -> None:
    client = make_owner_client()
    wallet = make_wallet()
    detail = f"/api/wallets/{wallet.pk}"
    assert (
        client.get(detail).status_code == client.get(f"/api/wallets/{new_id()}").status_code == 404
    )
    for query in (
        "",
        "?type=cash",
        f"?currency={wallet.currency_id}",
        "?closed=false",
        f"?tags={new_id()}",
    ):
        assert client.get(f"/api/wallets{query}").json() == []
    before = SyncChange.objects.count()
    denied = client.post("/api/wallets", _wallet_payload(), content_type=FORMAT)
    assert (denied.status_code, denied.json()) == (400, REFUSAL)
    for url in (detail, f"/api/wallets/{new_id()}"):
        denied = client.patch(url, {"closed": True}, content_type=FORMAT)
        assert (denied.status_code, denied.json()) == (400, REFUSAL)
    assert SyncChange.objects.count() == before

    unlock(client)
    made = client.post("/api/wallets", _wallet_payload(), content_type=FORMAT)
    assert made.status_code == 201, made.content
    wallet_id = made.json()["id"]
    detail = f"/api/wallets/{wallet_id}"
    data = client.get(detail).json()
    assert data["currency"] == {"id": str(currency_id("USD")), "code": "USD", "minor_units": 2}
    assert data["opening_balance"] == "-12.30"
    assert [name["is_primary"] for name in data["names"]] == [True, False]
    assert data["tags"] == []
    assert data["favorite"] is False
    assert data["created_at"] == data["updated_at"]
    assert data["sensitivity"] == "PRIVATE"
    wrong = client.patch(detail, {"opening_balance": 1.5}, content_type=FORMAT)
    assert wrong.status_code == 422
    changed = client.patch(detail, {"closed": True}, content_type=FORMAT)
    assert changed.status_code == 200
    assert [row["id"] for row in client.get("/api/wallets?type=cash&closed=true").json()] == [
        wallet_id
    ]
    paths = client.get("/api/openapi.json").json()["paths"]
    assert set(paths["/api/wallets"]) == {"get", "post"}
    assert set(paths["/api/wallets/{entry_id}"]) == {"get", "patch"}
    filters = paths["/api/wallets"]["get"]["parameters"]
    assert {f["name"] for f in filters} == {"type", "currency", "closed", "tags"}


def test_wallet_patch_refuses_null_date_without_a_write() -> None:
    opened_on = date(2024, 3, 1)
    wallet = make_wallet(opened_on=opened_on)
    client = make_owner_client()
    unlock(client)
    before = SyncChange.objects.count()
    result = client.patch(f"/api/wallets/{wallet.pk}", {"opened_on": None}, content_type=FORMAT)
    assert result.status_code == 400
    assert result.json() == {"detail": services.InvalidWalletDate.public_message}
    wallet.refresh_from_db()
    assert wallet.opened_on == opened_on
    assert SyncChange.objects.count() == before


def test_category_http_contract() -> None:
    client = make_owner_client()
    parent = make_category("Cha")
    child = make_category("Con", parent_id=parent.pk)
    payload = {"name": f"Nhóm web {CANARY}", "flow": "expense", "parent": str(parent.pk)}
    assert client.get("/api/categories?flow=expense").json() == []
    denied = client.post("/api/categories", payload, content_type=FORMAT)
    assert (denied.status_code, denied.json()) == (400, REFUSAL)
    for identifier in (child.pk, new_id()):
        url = f"/api/categories/{identifier}"
        denied = client.patch(url, {"parent": None}, content_type=FORMAT)
        assert (denied.status_code, denied.json()) == (400, REFUSAL)
        denied = client.delete(url)
        assert (denied.status_code, denied.json()) == (400, REFUSAL)
    unlock(client)
    created = client.post("/api/categories", payload, content_type=FORMAT)
    assert created.status_code == 201
    data = created.json()
    assert data["parent"] == str(parent.pk)
    assert data["seeded"] is False
    assert data["id"] not in {c["id"] for c in client.get("/api/categories?flow=income").json()}
    assert client.delete(f"/api/categories/{parent.pk}").status_code == 400
    detail = "/api/categories/" + data["id"]
    edited = client.patch(detail, {"parent": None}, content_type=FORMAT)
    assert edited.status_code == 200
    assert edited.json()["parent"] is None
    assert client.patch(detail, {"flow": "income"}, content_type=FORMAT).status_code in (400, 422)
    assert client.delete(detail).status_code == 204
    assert client.delete(detail).status_code == 404


def test_wallet_search_dedup_and_export() -> None:
    client = make_owner_client()
    wallet = make_wallet(
        "Ví hổ phách",
        currency_id=currency_id("USD"),
        opening_balance="-0.05",
        note=f"Mã ngọc lam {CANARY}",
    )
    search = {"text": "ngọc lam", "module": "finance"}
    dedup = {"text": f"Ví hổ phách {CANARY}", "kind": "finance.wallet"}
    assert client.post("/api/search/module", search, content_type=FORMAT).json()["items"] == []
    public = client.post("/api/dedup", dedup, content_type=FORMAT).json()
    assert public["exact"] == public["similar"] == []
    assert public["message"] == "Đã có trong mục riêng tư"  # shared dedup contract
    assert str(wallet.pk) not in json.dumps(public)
    url = "/api/export/wallets"
    out = client.get(url)
    assert out.status_code == 200
    assert out["Content-Disposition"] == 'attachment; filename="wallets.md"'
    assert CANARY.encode() not in out.content
    assert client.get(url + "?include_private=true").status_code == 400
    unlock(client)
    found = client.post("/api/search/module", search, content_type=FORMAT).json()
    assert [item["id"] for item in found["items"]] == [str(wallet.pk)]
    found = client.post("/api/dedup", dedup, content_type=FORMAT).json()
    assert [item["entry_id"] for item in found["exact"]] == [str(wallet.pk)]
    assert CANARY.encode() not in client.get(url).content
    exported = client.get(url + "?include_private=true").content.decode()
    assert f"Ví hổ phách {CANARY}" in exported
    assert "-0.05 USD" in exported


def _private_admin() -> Client:
    client = make_owner_client()
    assert client.get("/admin/finance/wallet/").status_code == 302
    unlock(client)
    return client


def test_wallet_admin_parses_currency_and_trashes() -> None:
    client = _private_admin()
    url = "/admin/finance/wallet/"
    payload = {
        "name": f"Admin {CANARY}",
        "wallet_type": "bank",
        "currency": currency_id("USD"),
        "opening_balance_text": "12.34",
        "opened_on": "2026-12-13",
        "note": f"Bản thử {CANARY}",
    }
    invalid = client.post(url + "add/", {**payload, "opening_balance_text": "12.345"})
    assert invalid.status_code == 200
    assert not Wallet.objects.exists()
    assert client.post(url + "add/", payload).status_code == 302
    wallet = Wallet.objects.get()
    assert wallet.opening_balance == 1234
    assert SyncChange.objects.filter(entity_id=wallet.pk).exists()
    change = url + f"{wallet.pk}/change/"
    change_page = client.get(change)
    assert b'value="12.34"' in change_page.content
    assert (
        client.post(
            change,
            {**form_token(change_page), **payload, "closed": "on", "opening_balance_text": "-0.05"},
        ).status_code
        == 302
    )
    wallet.refresh_from_db()
    assert (wallet.closed, wallet.opening_balance) == (True, -5)
    assert client.post(url + f"{wallet.pk}/delete/", {"post": "yes"}).status_code == 302
    wallet.refresh_from_db()
    assert wallet.deleted_at is not None
    assert selectors.list_wallets(mode=PRIVATE) == []


def test_category_admin_uses_services_for_tree_writes() -> None:
    client = _private_admin()
    top = make_category("Cha")
    income = make_category("Thu", flow=CategoryFlow.INCOME)
    url = "/admin/finance/category/"
    payload = {"name": f"Con admin {CANARY}", "parent": top.pk, "flow": "expense"}
    invalid = client.post(url + "add/", {**payload, "parent": income.pk})
    assert invalid.status_code == 200
    assert not Category.objects.filter(name=payload["name"]).exists()
    assert client.post(url + "add/", payload).status_code == 302
    child = Category.objects.get(name=payload["name"])
    assert child.parent_id == top.pk
    assert SyncChange.objects.filter(entity_id=child.pk).exists()
    delete_top = url + f"{top.pk}/delete/"
    assert client.post(delete_top, {"post": "yes"}).status_code == 200
    change = url + f"{child.pk}/change/"
    response = client.get(change)
    assert str(income.pk).encode() not in response.content
    assert (
        client.post(
            change, {**form_token(response), "name": f"Đã đổi {CANARY}", "parent": ""}
        ).status_code
        == 302
    )
    child.refresh_from_db()
    assert child.name == f"Đã đổi {CANARY}"
    assert child.parent_id is None
    assert client.post(delete_top, {"post": "yes"}).status_code == 302
    assert SyncChange.objects.filter(entity_id=top.pk, operation="tombstone").exists()


def test_wallet_admin_add_defaults_and_shows_service_validation() -> None:
    client = _private_admin()
    url = "/admin/finance/wallet/add/"
    form = client.get(url).context["adminform"].form
    assert str(form["currency"].label).casefold() == "tiền tệ"
    assert str(form["currency"].value()) == str(currency_id("VND"))
    assert form["opened_on"].help_text == "Ngày tính số dư đầu. Để trống: hôm nay."
    assert form["opening_balance_text"].help_text == (
        "Ví dụ: 1500000 (VND), -12.34 (USD); số âm cho thẻ tín dụng hay khoản nợ; "
        "không dùng dấu ngăn hàng nghìn"
    )
    values = {
        "name": f"Admin {CANARY}",
        "wallet_type": "cash",
        "currency": currency_id("VND"),
        "opening_balance_text": "1.500.000",
        "opened_on": "1899-12-31",
    }
    response = client.post(url, values)
    assert response.status_code == 200
    errors = response.context["adminform"].form.errors
    assert errors["opening_balance_text"] == [services.InvalidWalletAmount.public_message]
    assert errors["opened_on"] == [services.InvalidWalletDate.public_message]
    assert not Wallet.objects.exists()
    response = client.post(url, {**values, "opening_balance_text": "1500000", "opened_on": ""})
    assert response.status_code == 302
    assert Wallet.objects.get().opened_on == timezone.localdate()


def test_wallet_currency_is_fixed_in_api_and_admin() -> None:
    client = _private_admin()
    usd, vnd = currency_id("USD"), currency_id("VND")
    opened_on = date(2024, 3, 1)
    wallet = make_wallet(currency_id=usd, opening_balance="1500000.00", opened_on=opened_on)

    add_form = client.get("/admin/finance/wallet/add/").context["adminform"].form
    assert (
        add_form["currency"].help_text == "Chọn đúng ngay từ đầu: thêm ví rồi thì không đổi được."
    )

    url = f"/admin/finance/wallet/{wallet.pk}/change/"
    change_page = client.get(url)
    assert change_page.status_code == 200
    assert "currency" not in change_page.context["adminform"].form.fields
    html = change_page.content.decode()
    assert 'name="currency"' not in html
    assert "USD · Đô la Mỹ" in html
    assert (
        "Ví không dùng nữa thì chọn ô này. Ví đã đóng không nhận giao dịch mới. "
        "Ví đã có giao dịch thì chỉ đóng được, không xóa được."
    ) in html

    values = {
        "wallet_type": "cash",
        "opened_on": opened_on.isoformat(),
        "opening_balance_text": "1500000.00",
        "note": wallet.note,
    }
    before = SyncChange.objects.count()
    rejected = client.post(url, {**form_token(change_page), **values, "opened_on": ""})
    assert rejected.status_code == 200
    field = rejected.context["adminform"].form["opened_on"]
    assert field.errors == [WALLET_DATE_REQUIRED]
    assert field.field.required
    assert field.help_text == "Ngày tính số dư đầu."
    wallet.refresh_from_db()
    assert (wallet.currency_id, wallet.opening_balance, wallet.opened_on) == (
        usd,
        150000000,
        opened_on,
    )
    assert SyncChange.objects.count() == before

    # Forged POST trying to change currency is refused without writing, with or without entries.
    category = make_category("Chi")
    for with_entry in (False, True):
        if with_entry:
            services.create_ledger_entry(
                mode=PRIVATE,
                now=NOW,
                flow="expense",  # type: ignore[arg-type]
                wallet_id=wallet.pk,
                category_id=category.pk,
                amount="1.00",
                note=CANARY,
            )
        before_try, rev = SyncChange.objects.count(), wallet.rev
        forged = client.post(url, {**change_token(client, url), **values, "currency": str(vnd)})
        assert forged.status_code == 200
        assert services.WalletCurrencyFixed.public_message in forged.content.decode()
        api_refused = client.patch(
            f"/api/wallets/{wallet.pk}", {"currency": str(vnd)}, content_type=FORMAT
        )
        assert api_refused.status_code == 400
        assert api_refused.json() == {"detail": services.WalletCurrencyFixed.public_message}
        wallet.refresh_from_db()
        assert (wallet.currency_id, wallet.rev) == (usd, rev)
        assert SyncChange.objects.count() == before_try

    # Sending the same currency again is accepted by both API and admin.
    assert (
        client.patch(
            f"/api/wallets/{wallet.pk}", {"currency": str(usd)}, content_type=FORMAT
        ).status_code
        == 200
    )
    assert (
        client.post(url, {**change_token(client, url), **values, "currency": str(usd)}).status_code
        == 302
    )
    assert client.post(url, {**change_token(client, url), **values}).status_code == 302


def test_wallet_admin_orders_filters_and_shows_grouped_balances() -> None:
    client = _private_admin()
    bank = make_wallet(
        "Ngân hàng",
        wallet_type=WalletType.BANK,
        currency_id=currency_id("USD"),
        opening_balance="-1234567.89",
    )
    closed = make_wallet("Đã đóng")
    cash = make_wallet("Tiền mặt")
    services.update_wallet(closed.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    url = "/admin/finance/wallet/"
    response = client.get(url)
    assert list(response.context["cl"].result_list) == [cash, bank, closed]
    assert b"1 500 000 VND" in response.content
    assert b"-1 234 567.89 USD" in response.content
    for query, expected in (
        ({"wallet_type__exact": "cash"}, [cash, closed]),
        ({"currency__id__exact": str(bank.currency_id)}, [bank]),
        ({"closed__exact": "1"}, [closed]),
    ):
        filtered = client.get(url, query)
        assert list(filtered.context["cl"].result_list) == expected


def test_wallet_admin_currency_filter_offers_only_currencies_of_live_wallets() -> None:
    client = _private_admin()
    vnd, usd = currency_id("VND"), currency_id("USD")
    make_wallet(currency_id=vnd)
    closed = make_wallet(currency_id=usd)
    services.update_wallet(closed.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    trashed = make_wallet(currency_id=currency_id("KWD"))
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)

    response = client.get("/admin/finance/wallet/")
    changelist = response.context["cl"]
    currency_filter = next(
        item for item in changelist.filter_specs if item.field_path == "currency"
    )
    assert {identifier for identifier, _ in currency_filter.lookup_choices} == {vnd, usd}


def test_wallet_admin_refuses_filter_counts_even_when_requested() -> None:
    client = _private_admin()
    make_wallet()
    page = client.get("/admin/finance/wallet/", {"_facets": "1"})
    assert page.status_code == 200
    assert not page.context["cl"].add_facets


def test_category_admin_orders_tree_and_parent_choices_and_filters_flow() -> None:
    client = _private_admin()
    root_d_stroke = make_category("Đèn")
    root_d = make_category("Dừa")
    child = make_category("Ô mai", parent_id=root_d.pk)
    income = make_category("Thu", flow=CategoryFlow.INCOME)
    url = "/admin/finance/category/"
    response = client.get(url)
    expected = selectors.list_categories(mode=PRIVATE)
    assert list(response.context["cl"].result_list) == expected
    filtered = client.get(url, {"flow__exact": "income"})
    assert list(filtered.context["cl"].result_list) == [c for c in expected if c.flow == "income"]
    form = client.get(url + f"{child.pk}/change/").context["adminform"].form
    parent = form.fields["parent"]
    assert list(parent.queryset) == [
        c for c in expected if c.parent is None and c.flow == "expense"
    ]
    options = {str(value): str(label) for value, label in parent.choices}
    assert options[str(root_d.pk)] == f"Chi · {root_d.name}"
    assert options[str(root_d_stroke.pk)] == f"Chi · {root_d_stroke.name}"
    assert str(income.pk) not in options
    assert parent.help_text == (
        "Chỉ danh mục cấp trên cùng loại Thu/Chi. Danh mục đang có danh mục con "
        "thì không chuyển được."
    )
    root_form = client.get(url + f"{root_d.pk}/change/").context["adminform"].form
    assert not root_form.fields["parent"].queryset.exists()


def test_category_admin_delete_confirmation_names_children_only_in_private() -> None:
    top = make_category("Cha")
    child = make_category("Con <b>thử</b>", parent_id=top.pk)
    assert CANARY in child.name  # make_category adds the marker to the stored name
    url = f"/admin/finance/category/{top.pk}/delete/"
    client = make_owner_client()
    public = client.get(url)
    assert public.status_code == 302
    assert CANARY.encode() not in public.content
    location = unquote_plus(public["Location"])
    assert CANARY not in location
    assert top.name not in location
    assert child.name not in location
    unlock(client)
    confirm = client.post(url, {"post": "yes"})
    assert confirm.status_code == 200
    assert child.name in confirm.context["protected"]
    assert str(child.pk).encode() not in confirm.content
    assert b"&lt;b&gt;" in confirm.content
    assert Category.objects.filter(pk=top.pk).exists()


def test_category_admin_name_error_matches_the_api() -> None:
    client = _private_admin()
    existing = make_category("Trùng")
    posted = {"name": existing.name, "flow": "expense"}
    result = client.post("/api/categories", posted, content_type=FORMAT)
    assert result.status_code == 400
    assert result.json() == {"detail": "Đã có danh mục cùng tên ở cấp này."}
    admin_result = client.post("/admin/finance/category/add/", posted)
    errors = admin_result.context["adminform"].form.non_field_errors()
    assert result.json()["detail"] in errors


def test_wallet_admin_explains_a_cleared_start_date_and_names_the_currency_filter() -> None:
    wallet = make_wallet()
    client = make_owner_client()
    unlock(client)
    url = f"/admin/finance/wallet/{wallet.pk}/change/"
    response = client.post(
        url,
        {
            **change_token(client, url),
            "wallet_type": wallet.wallet_type,
            "currency": wallet.currency_id,
            "opening_balance_text": "0",
        },
    )
    assert response.status_code == 200
    assert list(response.context["adminform"].form.errors["opened_on"]) == [WALLET_DATE_REQUIRED]
    make_wallet(currency_id=currency_id("USD"))
    wallet_list = client.get("/admin/finance/wallet/").content.decode()
    assert ">VND · Đồng Việt Nam</a>" in wallet_list


def test_create_wallet_refuses_unknown_keys() -> None:
    client = make_owner_client()
    unlock(client)
    typo = client.post(
        "/api/wallets",
        {**_wallet_payload(), "sensitivity_overide": "PRIVATE"},
        content_type=FORMAT,
    )
    assert typo.status_code == 422
    assert not Wallet.objects.exists()
