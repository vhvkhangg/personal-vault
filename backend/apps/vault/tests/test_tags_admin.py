"""Tag admin writes through the services (no direct model writes)."""

import pytest
from django.test import Client

from apps.vault.models import Tag, TagGroup
from tests.helpers import make_owner_client, unlock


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
    admin_client.post(f"/admin/vault/taggroup/{group.pk}/delete/", {"post": "yes"})
    assert TagGroup.objects.filter(pk=group.pk).exists()


@pytest.mark.django_db
def test_admin_bulk_delete_of_tags_goes_through_the_service(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Cặp đôi")
    tags = list(Tag.objects.filter(group=group).values_list("pk", flat=True))
    admin_client.post(
        "/admin/vault/tag/",
        {"action": "delete_selected", "_selected_action": tags, "post": "yes"},
    )
    assert not Tag.objects.filter(pk__in=tags).exists()


@pytest.mark.django_db
def test_renaming_a_tag_to_a_taken_name_is_a_form_error(admin_client: Client) -> None:
    group = TagGroup.objects.get(name="Bối cảnh")
    modern = Tag.objects.get(group=group, name="Hiện Đại")
    response = admin_client.post(f"/admin/vault/tag/{modern.pk}/change/", {"name": "cổ trang"})
    assert response.status_code == 200
    modern.refresh_from_db()
    assert modern.name == "Hiện Đại"
