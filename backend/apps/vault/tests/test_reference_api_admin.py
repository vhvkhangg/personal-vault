"""Reference data over HTTP and in admin (docs/modules/vault.md → Slice 8)."""

import pytest
from django.test import Client

from apps.vault.admin import SHOWN_IN_BOTH_MODES
from apps.vault.models import Country, Currency
from tests.helpers import change_token, make_owner_client, unlock


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_the_three_lists_answer_in_public_mode(client_public: Client) -> None:
    countries = client_public.get("/api/reference/countries").json()
    assert len(countries) == Country.objects.count()
    vietnam = next(row for row in countries if row["code"] == "VN")
    assert vietnam == {
        "id": str(Country.objects.get(code="VN").pk),
        "code": "VN",
        "alpha3": "VNM",
        "name_vi": "Việt Nam",
        "name_en": "Vietnam",
        "common": True,
    }
    languages = client_public.get("/api/reference/languages").json()
    assert {row["code"] for row in languages} >= {"vi", "zh", "en"}
    currencies = client_public.get("/api/reference/currencies").json()
    dong = next(row for row in currencies if row["code"] == "VND")
    assert (dong["symbol"], dong["minor_units"], dong["common"]) == ("₫", 0, True)


@pytest.mark.django_db
def test_admin_renames_through_the_service(admin_client: Client) -> None:
    vietnam = Country.objects.get(code="VN")
    url = f"/admin/vault/country/{vietnam.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "name_vi": "  Việt   Nam ",
            "name_en": "Viet Nam",
            "common": "on",
        },
    )
    assert response.status_code == 302
    vietnam.refresh_from_db()
    assert (vietnam.name_vi, vietnam.name_en, vietnam.code) == ("Việt Nam", "Viet Nam", "VN")


@pytest.mark.django_db
def test_admin_cannot_change_codes_add_or_delete(admin_client: Client) -> None:
    dong = Currency.objects.get(code="VND")
    url = f"/admin/vault/currency/{dong.pk}/change/"
    admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "code": "XXX",
            "symbol": "?",
            "minor_units": 5,
            "name_vi": "Đồng",
            "name_en": "Dong",
        },
    )
    dong.refresh_from_db()
    assert (dong.code, dong.symbol, dong.minor_units) == ("VND", "₫", 0)
    assert admin_client.get("/admin/vault/currency/add/").status_code == 403
    assert (
        admin_client.post(f"/admin/vault/currency/{dong.pk}/delete/", {"post": "yes"}).status_code
        == 403
    )
    assert Currency.objects.filter(pk=dong.pk).exists()


@pytest.mark.django_db
def test_an_empty_name_is_a_form_error(admin_client: Client) -> None:
    vietnam = Country.objects.get(code="VN")
    url = f"/admin/vault/country/{vietnam.pk}/change/"
    response = admin_client.post(
        url, {**change_token(admin_client, url), "name_vi": "   ", "name_en": "Vietnam"}
    )
    assert response.status_code == 200
    vietnam.refresh_from_db()
    assert vietnam.name_vi == "Việt Nam"


@pytest.mark.django_db
def test_admin_says_the_edits_show_in_public_mode(admin_client: Client) -> None:
    vietnam = Country.objects.get(code="VN")
    page = admin_client.get(f"/admin/vault/country/{vietnam.pk}/change/").content.decode()
    assert page.count(SHOWN_IN_BOTH_MODES) == 3  # names and "thường dùng"
