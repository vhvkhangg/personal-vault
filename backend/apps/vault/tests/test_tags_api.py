"""Tags over HTTP (docs/modules/vault.md → Slice 5 → API)."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from django.test import Client

from apps.vault import services
from apps.vault.models import Tag
from apps.vault.schemas import MAX_TAG_FILTER
from apps.vault.tests.factories import make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def tag_id(name: str) -> UUID:
    return Tag.objects.get(name=name).pk


def tagged(*names: str, nsfw: bool = False) -> UUID:
    entry = make_entry(nsfw=nsfw)
    for name in names:
        services.tag_entry(entry.pk, tag_id(name), mode=PrivacyMode.PRIVATE, now=T0)
    return entry.pk


@pytest.mark.django_db
def test_filter_by_two_tags_needs_both(client_public: Client) -> None:
    both = tagged("HE", "Cổ Trang")
    tagged("HE")
    query = f"tags={tag_id('HE')}&tags={tag_id('Cổ Trang')}"
    body = client_public.get(f"/api/entries?{query}").json()
    assert [item["id"] for item in body["items"]] == [str(both)]


@pytest.mark.django_db
def test_too_many_tags_in_a_filter_is_refused(client_public: Client) -> None:
    query = "&".join(f"tags={new_id()}" for _ in range(MAX_TAG_FILTER + 1))
    assert client_public.get(f"/api/entries?{query}").status_code == 422


@pytest.mark.django_db
def test_tag_list_in_public_mode_has_groups_and_visible_counts(client_public: Client) -> None:
    tagged("HE")
    tagged("HE", "1v1", nsfw=True)
    tagged("BE", nsfw=True)
    groups = client_public.get("/api/tags").json()
    ending = next(g for g in groups if g["name"] == "Kết thúc")
    assert ending == {
        "id": ending["id"],
        "name": "Kết thúc",
        "single_choice": True,
        "tags": [
            {"id": str(tag_id("HE")), "name": "HE", "count": 1},
            {"id": str(tag_id("OE")), "name": "OE", "count": 0},
        ],
    }
    assert "Cặp đôi" not in {g["name"] for g in groups}  # its only tag is on an NSFW entry


@pytest.mark.django_db
def test_entry_tags_of_a_visible_entry(client_public: Client) -> None:
    shown = tagged("HE")
    body = client_public.get(f"/api/entries/{shown}/tags").json()
    assert body == [{"id": str(tag_id("HE")), "name": "HE", "group_id": body[0]["group_id"]}]


@pytest.mark.django_db
def test_entry_tags_of_a_hidden_entry_is_404_like_a_missing_one(client_public: Client) -> None:
    hidden = tagged("HE", nsfw=True)
    hidden_response = client_public.get(f"/api/entries/{hidden}/tags")
    missing_response = client_public.get(f"/api/entries/{new_id()}/tags")
    assert hidden_response.status_code == missing_response.status_code == 404
    assert hidden_response.json() == missing_response.json()
