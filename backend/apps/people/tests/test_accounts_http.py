"""Accounts and platforms over HTTP, in admin and in the export (docs/modules/people.md →
Slice 2)."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.people.exports import ACCOUNT_COLUMNS, account_rows
from apps.people.models import Account, PersonRole
from apps.people.tests.factories import make_account, make_person, tiktok
from apps.vault.models import SyncChange
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE, NotFoundError
from apps.vault.services import PublicModeCanOnlyHide
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

NOT_FOUND = {"detail": NotFoundError.public_message}


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_create_read_list_and_change(client_public: Client) -> None:
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    created = send(client_public, "post", "/api/accounts", {
        "names": [{"text": "Kênh thử", "language": "vi"}],
        "platform": str(tiktok().pk),
        "handle": "@kenh_thu",
        "external_id": "123",
        "url": "https://www.tiktok.com/@kenh_thu",
        "person": str(idol.pk),
    })  # fmt: skip
    assert created.status_code == 201
    body = created.json()
    assert (body["name"], body["handle"], body["platform"]) == ("Kênh thử", "kenh_thu", {
        "id": str(tiktok().pk), "name": "TikTok"})  # fmt: skip
    assert body["person"] == {"id": str(idol.pk), "name": "Idol"}
    account_id = body["id"]
    assert client_public.get(f"/api/accounts/{account_id}").json()["external_id"] == "123"
    listed = client_public.get(f"/api/accounts?person={idol.pk}").json()["items"]
    assert [item["id"] for item in listed] == [account_id]
    assert [a["id"] for a in client_public.get(f"/api/people/{idol.pk}/accounts").json()] == [
        account_id
    ]
    changed = send(client_public, "patch", f"/api/accounts/{account_id}", {"note": "Nhảy"})
    assert (changed.status_code, changed.json()["note"]) == (200, "Nhảy")


@pytest.mark.django_db
def test_clashes_and_bad_input(client_public: Client) -> None:
    make_account("Riêng CANARY-PRIVATE", external_id="999", nsfw=True)
    base = {"names": [{"text": "Mới", "language": "vi"}], "platform": str(tiktok().pk)}
    hidden = send(client_public, "post", "/api/accounts", {**base, "external_id": "999"})
    assert hidden.json() == {"detail": PRIVATE_EXACT_MESSAGE}
    assert "CANARY" not in hidden.content.decode()
    nothing = send(client_public, "post", "/api/accounts", {**base, "handle": ""})
    assert nothing.status_code == 400
    unknown = send(client_public, "post", "/api/accounts", {**base, "platform": str(new_id()),
                                                            "handle": "x"})  # fmt: skip
    assert unknown.json() == NOT_FOUND


@pytest.mark.django_db
def test_hidden_accounts_and_people_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_account("Riêng CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    shown = make_account("Kênh của bạn", person=friend)
    for account_id in (hidden.pk, new_id()):
        assert client_public.get(f"/api/accounts/{account_id}").json() == NOT_FOUND
        patched = send(client_public, "patch", f"/api/accounts/{account_id}", {"note": "x"})
        assert patched.json() == NOT_FOUND
    body = client_public.get(f"/api/accounts/{shown.pk}").json()
    assert body["person"] is None  # the link to a hidden person vanishes
    assert client_public.get(f"/api/people/{friend.pk}/accounts").json() == NOT_FOUND
    assert "CANARY" not in client_public.get("/api/accounts").content.decode()


@pytest.mark.django_db
def test_platforms_over_http(client_public: Client) -> None:
    names = [p["name"] for p in client_public.get("/api/platforms").json()]
    assert "TikTok" in names
    refused = send(client_public, "post", "/api/platforms", {"name": "Threads"})
    assert refused.status_code == 400
    unlock(client_public)
    added = send(client_public, "post", "/api/platforms", {"name": "Threads"})
    assert (added.status_code, added.json()["name"]) == (201, "Threads")
    renamed = send(client_public, "patch", f"/api/platforms/{added.json()['id']}", {"name": "Th"})
    assert renamed.json()["name"] == "Th"


@pytest.mark.django_db
def test_admin_adds_an_account_through_the_service() -> None:
    client = make_owner_client()
    unlock(client)
    idol = make_person("Idol thử", role=PersonRole.PUBLIC_FIGURE)
    form = client.get("/admin/people/account/add/").content.decode()
    assert "Idol thử" in form  # people picked by name
    assert ">TikTok<" in form  # platforms picked by name
    added = client.post("/admin/people/account/add/", {
        "name": "Kênh admin", "platform": tiktok().pk, "handle": "@admin_kenh",
        "external_id": "", "url": "", "holder": idol.pk, "note": "",
    })  # fmt: skip
    assert added.status_code == 302
    account = Account.objects.get()
    assert (account.handle, account.holder_id) == ("admin_kenh", idol.pk)
    client.post(f"/admin/people/account/{account.pk}/delete/", {"post": "yes"})
    account.refresh_from_db()
    assert account.deleted_at is not None
    page = client.get(f"/admin/people/person/{idol.pk}/change/").content.decode()
    assert "admin_kenh" not in page  # trashed accounts leave the person page


@pytest.mark.django_db
def test_an_account_row_in_the_export() -> None:
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    make_account(
        "Kênh thử", handle="kenh", external_id="1", url="https://x.com/kenh", person=friend
    )
    rows = list(account_rows(mode=PrivacyMode.PUBLIC))
    cells = dict(zip(ACCOUNT_COLUMNS, rows[0].cells, strict=True))
    assert (cells["Nền tảng"], cells["Handle"], cells["ID"]) == ("TikTok", "kenh", "1")
    assert cells["Người"] == ""  # hidden in a PUBLIC export
    private = dict(zip(ACCOUNT_COLUMNS, next(iter(account_rows(mode=PrivacyMode.PRIVATE))).cells,
                       strict=True))  # fmt: skip
    assert private["Người"] == "Bạn CANARY-PRIVATE"


@pytest.mark.django_db
def test_admin_shows_refusals_as_form_errors() -> None:
    client = make_owner_client()
    unlock(client)
    base = {"name": "Kênh", "platform": tiktok().pk, "external_id": "", "holder": "", "note": ""}
    for handle, url in (("@", ""), ("", "ftp://example.com"), ("", "javascript:alert(1)")):
        page = client.post("/admin/people/account/add/", {**base, "handle": handle, "url": url})
        assert page.status_code == 200  # a form error, not a 500
    for name in ("tiktok", "!!!"):
        page = client.post("/admin/people/platform/add/", {"name": name})
        assert page.status_code == 200
    assert not Account.objects.exists()


@pytest.mark.django_db
def test_the_all_export_marks_a_row_that_names_a_private_person() -> None:
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    make_account("Kênh của bạn", handle="ban", person=friend)
    make_account("Kênh riêng", handle="rieng")
    marks = {r.cells[0]: r.private for r in account_rows(mode=PrivacyMode.PRIVATE)}
    assert marks == {"Kênh của bạn": True, "Kênh riêng": False}


@pytest.mark.django_db
def test_create_account_accepts_sensitivity_override_and_refuses_unknown_keys(
    client_public: Client,
) -> None:
    base = {
        "names": [{"text": "Kênh CANARY-PRIVATE", "language": "vi"}],
        "platform": str(tiktok().pk),
        "handle": "kenh_rieng",
    }
    pin = send(client_public, "post", "/api/accounts", {**base, "sensitivity_override": "PUBLIC"})
    assert (pin.status_code, pin.json()) == (400, {"detail": PublicModeCanOnlyHide.public_message})
    typo = send(client_public, "post", "/api/accounts", {**base, "sensitivity_overide": "PRIVATE"})
    assert typo.status_code == 422
    assert not Account.objects.exists()

    unlock(client_public)
    created = send(
        client_public, "post", "/api/accounts", {**base, "sensitivity_override": "PRIVATE"}
    )
    assert created.status_code == 201
    account_id = created.json()["id"]
    assert created.json()["sensitivity"] == "PRIVATE"
    account = Account.objects.get(pk=account_id)
    assert account.sensitivity_override == Sensitivity.PRIVATE
    assert SyncChange.objects.filter(entity_id=account.pk).count() == 2
    assert client_public.post("/api/privacy/lock").status_code == 204
    assert client_public.get(f"/api/accounts/{account_id}").status_code == 404
