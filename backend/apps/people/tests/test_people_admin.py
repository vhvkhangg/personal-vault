"""People admin writes through the services."""

import re

import pytest
from django.test import Client

from apps.people import selectors, services
from apps.people.models import Person, PersonRole, RelationshipKind
from apps.people.tests.factories import T0, make_person
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_FORM_MESSAGE
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client, unlock

EMPTY = {
    "relationship_note": "",
    "gender": "",
    "note": "",
    "country": "",
    "birth_year": "",
    "birth_month": "",
    "birth_day": "",
}


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _checked_relationships(html: str) -> list[str]:
    return re.findall(
        r'<input[^>]*name="relationships"[^>]*value="([^"]+)"[^>]*checked',
        html,
    ) + re.findall(
        r'<input[^>]*checked[^>]*name="relationships"[^>]*value="([^"]+)"',
        html,
    )


@pytest.mark.django_db
def test_admin_adds_and_edits_a_person_through_the_services(admin_client: Client) -> None:
    added = admin_client.post(
        "/admin/people/person/add/",
        {"name": "Người từ admin", "role": PersonRole.ACQUAINTANCE, **EMPTY, "birth_year": 1995},
    )
    assert added.status_code == 302
    person = Person.objects.get()
    assert (person.names.get().text, person.birth_year) == ("Người từ admin", 1995)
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
def test_admin_walkthroughs_1_to_5_and_filters(admin_client: Client) -> None:
    # Add page starts with "Người lạ" ticked.
    add_html = admin_client.get("/admin/people/person/add/").content.decode()
    assert _checked_relationships(add_html) == [RelationshipKind.STRANGER]
    assert "Chọn một hoặc nhiều. Chọn quan hệ khác thì “Người lạ” tự bỏ." in add_html

    # 1. Cousin: leaves "Người lạ" ticked + ticks "Gia đình", note "anh họ".
    added_a = admin_client.post(
        "/admin/people/person/add/",
        {
            "name": "Nguyễn Văn A",
            "role": PersonRole.ACQUAINTANCE,
            "relationships": [RelationshipKind.STRANGER, RelationshipKind.FAMILY],
            **EMPTY,
            "relationship_note": "anh họ",
        },
    )
    assert added_a.status_code == 302
    a = selectors.list_people(mode=PrivacyMode.PRIVATE).get()
    assert selectors.relationship_text(a) == "Gia đình"
    assert a.relationship_note == "anh họ"
    a_html = admin_client.get(f"/admin/people/person/{a.pk}/change/").content.decode()
    assert _checked_relationships(a_html) == [RelationshipKind.FAMILY]

    # 2. Friend and colleague: list shows "Bạn bè, Đồng nghiệp", found under either filter.
    added_b = admin_client.post(
        "/admin/people/person/add/",
        {
            "name": "Trần Thị B",
            "role": PersonRole.ACQUAINTANCE,
            "relationships": [RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE],
            **EMPTY,
        },
    )
    assert added_b.status_code == 302
    b = Person.objects.exclude(pk=a.pk).get()
    list_html = admin_client.get("/admin/people/person/").content.decode()
    assert "Bạn bè, Đồng nghiệp" in list_html
    assert "Gia đình" in list_html
    for kind in (RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE):
        filtered = admin_client.get(f"/admin/people/person/?relationship={kind}").content.decode()
        assert "Trần Thị B" in filtered
        assert "Nguyễn Văn A" not in filtered

    # 3. Out of touch: ticks lost_contact, found under Bạn bè + Không còn liên lạc: Có.
    b_url = f"/admin/people/person/{b.pk}/change/"
    edited_b = admin_client.post(
        b_url,
        {
            **change_token(admin_client, b_url),
            "role": PersonRole.ACQUAINTANCE,
            "relationships": [RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE],
            **EMPTY,
            "lost_contact": "on",
        },
    )
    assert edited_b.status_code == 302
    lost_friends = admin_client.get(
        "/admin/people/person/?relationship=friend&lost_contact__exact=1"
    ).content.decode()
    assert "Trần Thị B" in lost_friends
    assert "Nguyễn Văn A" not in lost_friends

    # 4. Idol / author: changes nothing -> "Người lạ".
    added_c = admin_client.post(
        "/admin/people/person/add/",
        {
            "name": "Idol C",
            "role": PersonRole.PUBLIC_FIGURE,
            "relationships": [RelationshipKind.STRANGER],
            **EMPTY,
        },
    )
    assert added_c.status_code == 302
    me = make_person("Chính tôi thử", role=PersonRole.ME)
    me_html = admin_client.get(f"/admin/people/person/{me.pk}/change/").content.decode()
    assert _checked_relationships(me_html) == []
    me_list = admin_client.get(
        f"/admin/people/person/?role__exact={PersonRole.ME}"
    ).content.decode()
    assert "Chính tôi thử" in me_list
    assert '<td class="field-relationship_display"></td>' in me_list
    strangers = admin_client.get("/admin/people/person/?relationship=stranger").content.decode()
    assert "Idol C" in strangers
    assert "Chính tôi thử" not in strangers
    assert "Trần Thị B" not in strangers

    # 5. Unticks colleague -> friend stays; unticks everything -> stranger again.
    un_col = admin_client.post(
        b_url,
        {
            **change_token(admin_client, b_url),
            "role": PersonRole.ACQUAINTANCE,
            "relationships": [RelationshipKind.FRIEND],
            **EMPTY,
            "lost_contact": "on",
        },
    )
    assert un_col.status_code == 302
    assert selectors.relationship_text(selectors.get_person(b.pk, mode=PrivacyMode.PRIVATE)) == (
        "Bạn bè"
    )
    un_all = admin_client.post(
        b_url,
        {
            **change_token(admin_client, b_url),
            "role": PersonRole.ACQUAINTANCE,
            **EMPTY,
            "lost_contact": "on",
        },
    )
    assert un_all.status_code == 302
    assert selectors.relationship_text(selectors.get_person(b.pk, mode=PrivacyMode.PRIVATE)) == (
        "Người lạ"
    )


@pytest.mark.django_db
def test_admin_me_refusal_keeps_what_was_typed(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/people/person/add/",
        {
            "name": "Tôi thử",
            "role": PersonRole.ME,
            "relationships": [RelationshipKind.FRIEND],
            **EMPTY,
            "relationship_note": "ghi chú giữ lại",
            "lost_contact": "on",
        },
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert services.MeHasNoRelationship.public_message in html
    assert "ghi chú giữ lại" in html
    assert _checked_relationships(html) == [RelationshipKind.FRIEND]
    assert not Person.objects.exists()


@pytest.mark.django_db
def test_admin_stale_form_refused_after_relationships_changed_elsewhere(
    admin_client: Client,
) -> None:
    person = make_person("Trần Thị B", role=PersonRole.ACQUAINTANCE)
    url = f"/admin/people/person/{person.pk}/change/"
    token = change_token(admin_client, url)
    services.update_person(
        person.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        changes={"relationships": [RelationshipKind.FRIEND]},
    )
    response = admin_client.post(
        url,
        {
            **token,
            "role": PersonRole.ACQUAINTANCE,
            "relationships": [RelationshipKind.FAMILY],
            **EMPTY,
            "relationship_note": "tab cũ",
        },
    )
    assert response.status_code == 200
    assert STALE_FORM_MESSAGE in response.content.decode()
    loaded = selectors.get_person(person.pk, mode=PrivacyMode.PRIVATE)
    assert selectors.relationship_kinds(loaded) == [RelationshipKind.FRIEND]
    assert loaded.relationship_note == ""


@pytest.mark.django_db
def test_admin_escapes_html_in_relationship_note(admin_client: Client) -> None:
    person = make_person(
        "Nguyễn Văn A",
        role=PersonRole.ACQUAINTANCE,
        details=services.PersonDetails(
            relationships=[RelationshipKind.FAMILY],
            relationship_note="anh <b>họ</b>",
        ),
    )
    html = admin_client.get(f"/admin/people/person/{person.pk}/change/").content.decode()
    assert "anh &lt;b&gt;họ&lt;/b&gt;" in html
    assert "<b>họ</b>" not in html


@pytest.mark.django_db
def test_old_relationship_admin_is_gone(admin_client: Client) -> None:
    assert admin_client.get("/admin/people/relationship/").status_code == 404


@pytest.mark.django_db
def test_name_inputs_are_kept_out_of_autofill(admin_client: Client) -> None:
    page = admin_client.get("/admin/people/person/add/").content.decode()
    tag = (
        page.split('name="name"')[0].rsplit("<input", 1)[1]
        + page.split('name="name"')[1].split(">", 1)[0]
    )
    assert 'autocomplete="off"' in tag


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("details", "constraint_name", "field"),
    [
        ({"birth_year": 999}, "people_person_birth_year_range", "__all__"),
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


@pytest.mark.django_db
def test_admin_add_and_change_pages_have_no_height_or_weight(admin_client: Client) -> None:
    person = make_person("Người thử")
    for url in ("/admin/people/person/add/", f"/admin/people/person/{person.pk}/change/"):
        html = admin_client.get(url).content.decode().casefold()
        for label in ("chiều cao", "cân nặng", "height_cm", "weight_kg"):
            assert label not in html
