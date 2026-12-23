import json
from datetime import UTC, datetime

import pytest
from django.test import Client

from apps.vault import services
from apps.vault.models import NameLanguage
from apps.vault.tests.factories import MARKABLE_KIND, make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


@pytest.mark.django_db
def test_list_shows_only_public_entries_in_public_mode(client_public: Client) -> None:
    shown = make_entry(kind=MARKABLE_KIND, rating=8)
    make_entry(nsfw=True)
    body = client_public.get("/api/entries").json()
    assert body["count"] == 1
    assert body["items"] == [
        {
            "id": str(shown.pk),
            "kind": MARKABLE_KIND,
            "rating": 8,
            "favorite": False,
            "nsfw": False,
            "name": "",
        }
    ]


@pytest.mark.django_db
def test_with_the_pin_each_path_lists_its_own_kind(client_public: Client) -> None:
    shown = make_entry()
    hidden = make_entry(nsfw=True)
    unlock(client_public)
    for path, entry in (("/api/entries", shown), ("/api/nsfw/entries", hidden)):
        body = client_public.get(path).json()
        assert body["count"] == 1
        assert [(item["id"], item["nsfw"]) for item in body["items"]] == [
            (str(entry.pk), entry.nsfw)
        ]


@pytest.mark.django_db
def test_detail_of_a_hidden_entry_is_a_plain_404(client_public: Client) -> None:
    hidden = make_entry(nsfw=True)
    hidden_response = client_public.get(f"/api/entries/{hidden.pk}")
    missing_response = client_public.get(f"/api/entries/{new_id()}")
    assert hidden_response.status_code == missing_response.status_code == 404
    assert hidden_response.json() == missing_response.json()
    unlock(client_public)
    assert client_public.get(f"/api/entries/{hidden.pk}").json() == missing_response.json()
    assert client_public.get(f"/api/nsfw/entries/{hidden.pk}").status_code == 200


@pytest.mark.django_db
def test_entries_need_a_login() -> None:
    assert Client().get("/api/entries").status_code == 401


def add_name(entry_id: object, text: str) -> None:
    services.add_name(
        entry_id,  # type: ignore[arg-type]
        mode=PrivacyMode.PRIVATE,
        text=text,
        language=NameLanguage.VI,
        primary=False,
        now=T0,
    )


def dedup(client: Client, text: str, kind: str | None = None) -> dict[str, object]:
    body = json.dumps({"text": text, "kind": kind, "all_kinds": kind is None})
    response = client.post("/api/dedup", data=body, content_type="application/json")
    assert response.status_code == 200
    return response.json()  # type: ignore[no-any-return]


@pytest.mark.django_db
def test_dedup_endpoint_answers_exact_and_similar(client_public: Client) -> None:
    entry = make_entry(kind=MARKABLE_KIND)
    add_name(entry.pk, "Đấu Phá Thương Khung")
    body = dedup(client_public, "đấu phá thương khung!")
    assert body["exact"] == [
        {"entry_id": str(entry.pk), "kind": MARKABLE_KIND, "name": "Đấu Phá Thương Khung",
         "language": "vi", "in_trash": False}
    ]  # fmt: skip
    assert body["nsfw_exact"] is False
    assert body["message"] is None


@pytest.mark.django_db
def test_dedup_endpoint_hides_private_matches_in_public_mode(client_public: Client) -> None:
    hidden = make_entry(nsfw=True)
    add_name(hidden.pk, "Bí mật riêng CANARY-PRIVATE")
    body = dedup(client_public, "Bí mật riêng CANARY-PRIVATE")
    assert body["exact"] == []
    assert body["similar"] == []
    assert body["nsfw_exact"] is True
    assert body["message"] == "Đã có trong mục NSFW"
    assert str(hidden.pk) not in json.dumps(body)
    assert "CANARY-PRIVATE" not in json.dumps(body)


@pytest.mark.django_db
def test_dedup_kind_filter_keeps_hidden_flags_across_kinds(client_public: Client) -> None:
    hidden = make_entry(nsfw=True)
    add_name(hidden.pk, "Bí mật riêng CANARY-PRIVATE")

    assert dedup(client_public, "Bí mật riêng CANARY-PRIVATE", MARKABLE_KIND)["nsfw_exact"] is True
    assert dedup(client_public, "Bí mật riêng", MARKABLE_KIND)["nsfw_similar"] is True


@pytest.mark.django_db
def test_dedup_is_post_only(client_public: Client) -> None:
    assert client_public.get("/api/dedup").status_code == 405


@pytest.mark.django_db
def test_names_endpoint_and_primary_name_in_entries(client_public: Client) -> None:
    entry = make_entry(kind=MARKABLE_KIND)
    add_name(entry.pk, "Tên chính")
    add_name(entry.pk, "Bí danh")
    names = client_public.get(f"/api/entries/{entry.pk}/names").json()
    assert [(n["text"], n["is_primary"]) for n in names] == [
        ("Tên chính", True),
        ("Bí danh", False),
    ]
    assert client_public.get(f"/api/entries/{entry.pk}").json()["name"] == "Tên chính"
    hidden = make_entry(nsfw=True)
    assert client_public.get(f"/api/entries/{hidden.pk}/names").status_code == 404


@pytest.mark.django_db
def test_dedup_needs_a_kind_or_all_kinds(client_public: Client) -> None:
    for body in ({"text": "x"}, {"text": "x", "kind": MARKABLE_KIND, "all_kinds": True}):
        response = client_public.post(
            "/api/dedup", data=json.dumps(body), content_type="application/json"
        )
        assert response.status_code == 422
