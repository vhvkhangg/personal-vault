import json

import pytest
from django.test import Client

from apps.finance import selectors
from apps.finance.models import Category, CategoryFlow, Wallet
from apps.finance.tests.factories import CANARY, PRIVATE, currency_id, make_category, make_wallet
from apps.vault.models import SyncChange
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
FORMAT = "application/json"
REFUSAL = {"detail": "Finance is used in PRIVATE mode only."}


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
    assert b'value="12.34"' in client.get(change).content
    assert (
        client.post(
            change, {**payload, "closed": "on", "opening_balance_text": "-0.05"}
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
    assert client.post(change, {"name": f"Đã đổi {CANARY}", "parent": ""}).status_code == 302
    child.refresh_from_db()
    assert child.name == f"Đã đổi {CANARY}"
    assert child.parent_id is None
    assert client.post(delete_top, {"post": "yes"}).status_code == 302
    assert SyncChange.objects.filter(entity_id=top.pk, operation="tombstone").exists()
