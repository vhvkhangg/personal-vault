"""People admin writes through the services."""

import pytest
from django.test import Client

from apps.people import services
from apps.people.models import Person, PersonRole, Relationship, RelationshipKind
from apps.people.tests.factories import T0, link, make_person
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode
from tests.helpers import change_token, delete_token, make_owner_client, unlock

EMPTY = {"gender": "", "note": "", "country": "", "birth_year": "", "birth_month": "",
         "birth_day": "", "height_cm": "", "weight_kg": ""}  # fmt: skip


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_admin_adds_and_edits_a_person_through_the_services(admin_client: Client) -> None:
    added = admin_client.post(
        "/admin/people/person/add/",
        {"name": "Người từ admin", "role": PersonRole.ACQUAINTANCE, **EMPTY, "height_cm": 170},
    )
    assert added.status_code == 302
    person = Person.objects.get()
    assert (person.names.get().text, person.height_cm) == ("Người từ admin", 170)
    rev = person.rev
    url = f"/admin/people/person/{person.pk}/change/"
    edited = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "role": PersonRole.ACQUAINTANCE,
            **EMPTY,
            "birth_month": 4,
            "birth_day": 31,
        },
    )
    assert edited.status_code == 200  # a form error (31/4), not a 500
    edited = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "role": PersonRole.ACQUAINTANCE,
            **EMPTY,
            "note": "Bạn học",
        },
    )
    assert edited.status_code == 302
    person.refresh_from_db()
    assert (person.note, person.rev != rev) == ("Bạn học", True)


@pytest.mark.django_db
def test_admin_delete_moves_the_person_to_the_trash(admin_client: Client) -> None:
    person = make_person()
    admin_client.post(f"/admin/people/person/{person.pk}/delete/", {"post": "yes"})
    person.refresh_from_db()
    assert person.deleted_at is not None


@pytest.mark.django_db
def test_admin_lists_live_people_with_their_names(admin_client: Client) -> None:
    make_person("Còn")
    gone = make_person("Đã xóa")
    vault.trash_entry(gone.pk, mode=PrivacyMode.PRIVATE, now=T0)
    page = admin_client.get("/admin/people/person/").content.decode()
    assert "Còn" in page
    assert "Đã xóa" not in page


@pytest.mark.django_db
def test_admin_adds_a_relationship_by_name(admin_client: Client) -> None:
    a, b = make_person("Người A"), make_person("Người B")
    form = admin_client.get("/admin/people/relationship/add/").content.decode()
    assert "Người A" in form  # people are picked by name, not by id
    added = admin_client.post(
        "/admin/people/relationship/add/",
        {"person_a": b.pk, "person_b": a.pk, "kind": RelationshipKind.FAMILY,
         "in_contact": "on", "description": "Anh em"},
    )  # fmt: skip
    assert added.status_code == 302
    relationship = Relationship.objects.get()
    assert relationship.person_a_id == min(a.pk, b.pk)
    page = admin_client.get(f"/admin/people/person/{a.pk}/change/").content.decode()
    assert "Người B" in page
    assert "Gia đình" in page


@pytest.mark.django_db
def test_admin_removes_a_relationship_through_the_service(admin_client: Client) -> None:
    a, b = make_person("A"), make_person("B")
    relationship = link(a, b)
    delete_url = f"/admin/people/relationship/{relationship.pk}/delete/"
    admin_client.post(delete_url, {**delete_token(admin_client, delete_url), "post": "yes"})
    assert not Relationship.objects.exists()
    # Through the service: the relationship's own tombstone, the people unchanged.
    assert SyncChange.objects.filter(entity_id=relationship.pk, operation="tombstone").exists()


@pytest.mark.django_db
def test_name_inputs_are_kept_out_of_autofill(admin_client: Client) -> None:
    page = admin_client.get("/admin/people/person/add/").content.decode()
    tag = (
        page.split('name="name"')[0].rsplit("<input", 1)[1]
        + page.split('name="name"')[1].split(">", 1)[0]
    )
    assert 'autocomplete="off"' in tag


@pytest.mark.django_db
def test_the_relationship_page_shows_names_not_ids(admin_client: Client) -> None:
    a, b = make_person("Người A"), make_person("Người B")
    relationship = link(a, b)
    page = admin_client.get(f"/admin/people/relationship/{relationship.pk}/change/")
    assert "Người A — Người B" in page.content.decode()  # both names, read-only


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("details", "constraint_name", "field"),
    [
        ({"height_cm": 10}, "people_person_height_range", "__all__"),
        ({"birth_day": 31, "birth_month": 2}, "people_person_birthday_month_and_day", "__all__"),
    ],
)
def test_admin_explains_the_invalid_person_detail(
    admin_client: Client, details: dict[str, int], constraint_name: str, field: str
) -> None:
    response = admin_client.post(
        "/admin/people/person/add/", {"name": "Người thử", "role": "creator", **details}
    )
    assert response.status_code == 200
    constraint = next(rule for rule in Person._meta.constraints if rule.name == constraint_name)
    assert list(response.context["adminform"].form.errors[field]) == [
        constraint.violation_error_message
    ]


@pytest.mark.django_db
def test_a_relationship_edited_into_a_kind_the_pair_has_is_a_form_error(
    admin_client: Client,
) -> None:
    a, b = make_person("Người A"), make_person("Người B")
    link(a, b, kind=RelationshipKind.FRIEND)
    family = link(a, b, kind=RelationshipKind.FAMILY)
    url = f"/admin/people/relationship/{family.pk}/change/"
    form = {**change_token(admin_client, url), "in_contact": "on", "description": ""}
    refused = admin_client.post(url, {**form, "kind": RelationshipKind.FRIEND})
    assert refused.status_code == 200
    assert services.DuplicateRelationship.public_message in refused.content.decode()
    assert admin_client.post(url, {**form, "kind": RelationshipKind.FAMILY}).status_code == 302


@pytest.mark.parametrize("trashed", [False, True])
@pytest.mark.django_db
def test_a_second_me_beside_a_hidden_one_gets_the_fixed_text(trashed: bool) -> None:
    client = make_owner_client()
    me = make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME, nsfw=True)
    if trashed:
        vault.trash_entry(me.pk, mode=PrivacyMode.PRIVATE, now=T0)
    writer = make_person("Nhà văn")
    url = f"/admin/people/person/{writer.pk}/change/"
    # A wrong birthday beside it changes nothing about the answer.
    for wrong_day in ({}, {"birth_day": 31, "birth_month": 2}):
        form = {**EMPTY, "role": PersonRole.ME, **wrong_day}
        for page, extra in (
            ("/admin/people/person/add/", {"name": "Tôi"}),
            (url, change_token(client, url)),
        ):
            refused = client.post(page, {**form, **extra})
            assert refused.status_code == 200
            assert refused.context["adminform"].form.errors["role"] == [
                services.HiddenMeExists.public_message
            ]
            html = refused.content.decode()
            assert services.OnlyOneMe.public_message not in html
            assert "CANARY-PRIVATE" not in html
    unlock(client)  # with the PIN the plain answer, once
    seen = client.post("/admin/people/person/add/", {**EMPTY, "name": "Tôi", "role": PersonRole.ME})
    assert seen.content.decode().count(services.OnlyOneMe.public_message) == 1
    assert Person.objects.filter(role=PersonRole.ME).count() == 1


@pytest.mark.django_db
def test_me_can_be_edited_in_admin(admin_client: Client) -> None:
    me = make_person("Tôi", role=PersonRole.ME)
    url = f"/admin/people/person/{me.pk}/change/"
    form = {**change_token(admin_client, url), **EMPTY, "role": PersonRole.ME, "note": "Mới"}
    assert admin_client.post(url, form).status_code == 302
