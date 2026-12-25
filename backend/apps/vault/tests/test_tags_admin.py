"""Tag admin writes through the services (no direct model writes)."""

import re
from datetime import UTC, datetime

import pytest
from django.test import Client

from apps.vault import services
from apps.vault.models import Tag, TagGroup
from apps.vault.tests.factories import make_entry
from shared.privacy import PrivacyMode
from tests.helpers import bulk_delete_token, change_token, make_owner_client, unlock

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_adding_a_tag_in_admin_applies_the_service_rules(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    response = admin_client.post("/admin/vault/tag/add/", {"group": group.pk, "name": "tiên hiệp"})
    assert response.status_code == 302
    assert Tag.objects.filter(group=group, name="Tiên Hiệp").exists()  # word capitals


@pytest.mark.django_db
def test_admin_refuses_a_duplicate_tag_with_a_form_error(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    response = admin_client.post("/admin/vault/tag/add/", {"group": group.pk, "name": "CỔ TRANG"})
    assert response.status_code == 200  # the form comes back with an error
    assert Tag.objects.filter(group=group).count() == 2


@pytest.mark.django_db
def test_admin_cannot_delete_a_group_that_has_tags(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    response = admin_client.post(
        f"/admin/vault/taggroup/{group.pk}/delete/", {"post": "yes"}, follow=True
    )
    assert services.GroupNotEmpty.public_message in response.content.decode()
    assert TagGroup.objects.filter(pk=group.pk).exists()


@pytest.mark.django_db
def test_bulk_delete_explains_why_a_group_with_tags_is_kept(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    response = admin_client.post(
        "/admin/vault/taggroup/",
        {"action": "delete_selected", "_selected_action": [group.pk], "post": "yes"},
    )
    assert response.status_code == 200
    assert services.GroupNotEmpty.public_message in response.content.decode()
    assert TagGroup.objects.filter(pk=group.pk).exists()


@pytest.mark.django_db
def test_admin_bulk_delete_of_tags_goes_through_the_service(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Cặp đôi")
    tags = list(Tag.objects.filter(group=group).values_list("pk", flat=True))
    token = bulk_delete_token(admin_client, "/admin/vault/tag/", tags)
    admin_client.post(
        "/admin/vault/tag/",
        {"action": "delete_selected", "_selected_action": tags, "post": "yes", **token},
    )
    assert not Tag.objects.filter(pk__in=tags).exists()


@pytest.mark.django_db
def test_renaming_a_tag_to_a_taken_name_is_a_form_error(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    modern = Tag.objects.get(group=group, name="Hiện Đại")
    url = f"/admin/vault/tag/{modern.pk}/change/"
    response = admin_client.post(url, {**change_token(admin_client, url), "name": "cổ trang"})
    assert response.status_code == 200
    modern.refresh_from_db()
    assert modern.name == "Hiện Đại"


@pytest.mark.django_db
def test_adding_a_tag_without_a_group_is_a_form_error(admin_client: Client) -> None:
    response = admin_client.post("/admin/vault/tag/add/", {"name": "Sủng"})
    assert response.status_code == 200
    assert not Tag.objects.filter(name="Sủng").exists()


@pytest.mark.django_db
def test_admin_pages_show_group_names_not_ids(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    tag = Tag.objects.filter(group=group).first()
    assert tag is not None
    for url in ("/admin/vault/tag/", "/admin/vault/tag/add/", f"/admin/vault/tag/{tag.pk}/change/"):
        page = admin_client.get(url).content.decode()
        assert "Bối cảnh" in page, url
        # Ids may sit in attributes (option values, links), never in the visible text.
        assert not re.search(rf">\s*{group.pk}\s*<", page), url


@pytest.mark.django_db
def test_admin_refuses_single_choice_while_an_entry_has_two_tags(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    entry = make_entry()
    for tag in Tag.objects.filter(group=group):
        services.tag_entry(entry.pk, tag.pk, mode=PrivacyMode.PRIVATE, now=T0)
    url = f"/admin/vault/taggroup/{group.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "name": group.name,
            "single_choice": "on",
            "position": group.position,
        },
    )
    assert response.status_code == 200
    assert services.GroupHasMultiTagEntries.public_message in response.content.decode()
    group.refresh_from_db()
    assert group.single_choice is False
