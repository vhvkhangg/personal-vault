from uuid import UUID

import pytest
from django.contrib import admin
from django.test import Client, RequestFactory

from apps.vault import services as vault
from apps.vault.models import NAME_MAX_LENGTH, Entry, SyncChange, Tag, TagGroup
from apps.vault.services import InvalidName
from apps.vault.tests.factories import force_nsfw
from shared.privacy import PrivacyMode
from tests.helpers import change_token, form_token, make_owner_client, unlock

LIST = "/admin/knowledge/note/"
ADD = f"{LIST}add/"
PRIVATE = PrivacyMode.PRIVATE
TITLE = "Cách pha cà phê phin"
BODY = "## Dụng cụ\n- Phin nhôm\n- 20 g cà phê"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def test_admin_create_and_edit_walkthrough(owner: Client) -> None:
    from apps.knowledge.tests.factories import T0

    group = TagGroup.objects.get(name="Chủ đề")
    food = vault.create_tag(group.pk, mode=PRIVATE, name="ẩm thực")
    form = owner.get(ADD).context["adminform"].form
    assert list(form.fields) == ["name", "body", "tags", "favorite"]
    assert form.fields["name"].label == "Tiêu đề"
    assert form.fields["name"].widget.attrs["maxlength"] == NAME_MAX_LENGTH
    assert form.fields["body"].widget.attrs["rows"] == 20
    assert ("Chủ đề", [(food.pk, "Ẩm Thực")]) in form.fields["tags"].choices

    assert owner.post(ADD, {"name": TITLE, "body": BODY, "tags": [food.pk]}).status_code == 302
    note = Entry.objects.get(kind="knowledge.note")
    entry_url = f"{LIST}{note.pk}/change/"
    initial_page = owner.get(entry_url)
    initial = initial_page.context["adminform"].form
    assert initial["name"].value() == TITLE
    assert initial["tags"].value() == [food.pk]
    row = owner.get(LIST).content.decode()
    assert ">## Dụng cụ - Phin nhôm - 20 g cà phê</td>" in row
    assert ">Ẩm Thực</td>" in row
    assert '<td class="field-star"></td>' in row
    other = owner.post(ADD, {"name": "Mục mới hơn", "body": ""})
    assert other.status_code == 302
    before = SyncChange.objects.filter(entity_id=note.pk).count()

    edited_title = "Pha cà phê phin"
    response = owner.post(
        entry_url,
        {
            **form_token(initial_page),
            "name": edited_title,
            "body": f"{BODY}\n- Nước 92 °C",
            "tags": [food.pk],
            "favorite": "on",
        },
    )
    assert response.status_code == 302
    note.refresh_from_db()
    assert note.favorite
    assert list(note.names.values_list("text", flat=True)) == [edited_title]
    assert SyncChange.objects.filter(entity_id=note.pk).count() == before + 3
    html = owner.get(LIST).content.decode()
    assert html.index(f">{edited_title}</a>") < html.index(">Mục mới hơn</a>")
    assert ">★</td>" in html
    assert "rating" not in html

    vault.set_favorite(note.pk, favorite=False, now=T0, mode=PRIVATE)
    html = owner.get(LIST).content.decode()
    assert ">13/12/2026 14:05</td>" in html


def test_admin_add_after_edit_starts_with_empty_tags_and_saves_the_selection(owner: Client) -> None:
    from apps.knowledge.tests.factories import T0, make_note

    existing = make_note()
    tag = Tag.objects.get(name="1v1")
    vault.tag_entry(existing.pk, tag.pk, mode=PRIVATE, now=T0)
    opened = owner.get(f"{LIST}{existing.pk}/change/").context["adminform"].form
    assert opened["tags"].value() == [tag.pk]

    add_form = owner.get(ADD).context["adminform"].form
    title = "Ghi chú mới"
    response = owner.post(ADD, {"name": title, "body": "", "tags": [tag.pk]})
    assert response.status_code == 302
    saved = Entry.objects.get(kind="knowledge.note", names__text=title)
    assert (
        bool(add_form["tags"].value()),
        list(saved.tag_links.values_list("tag_id", flat=True)),
    ) == (
        False,
        [tag.pk],
    )


def test_admin_reports_two_single_choice_tags_under_the_field_without_saving(owner: Client) -> None:
    from apps.knowledge.tests.factories import make_note

    note = make_note()
    ids = list(Tag.objects.filter(name__in=("HE", "BE")).values_list("pk", flat=True))
    before = SyncChange.objects.count()
    url = f"{LIST}{note.pk}/change/"
    response = owner.post(
        url, {**change_token(owner, url), "name": "Tên mới", "body": "Chữ mới", "tags": ids}
    )
    assert response.status_code == 200
    assert response.context["adminform"].form["tags"].errors == [
        "Nhóm tag chỉ chọn một (như Kết thúc) chỉ nhận một tag cho mỗi mục."
    ]
    note.refresh_from_db()
    assert (note.names.get().text, note.body, note.tag_links.count()) == ("Ghi chú thử", "", 0)
    assert SyncChange.objects.count() == before


@pytest.mark.parametrize("title", ["", "???"])
def test_admin_validates_the_title_on_edit(owner: Client, title: str) -> None:
    from apps.knowledge.tests.factories import make_note

    note = make_note()
    url = f"{LIST}{note.pk}/change/"
    response = owner.post(url, {**change_token(owner, url), "name": title, "body": "Nội dung mới"})
    assert response.status_code == 200
    assert response.context["adminform"].form["name"].errors == [InvalidName.public_message]
    note.refresh_from_db()
    assert note.body == ""


def test_admin_body_limit_is_reported_under_the_body_field(owner: Client) -> None:
    response = owner.post(ADD, {"name": TITLE, "body": "x" * 200_001})
    assert response.status_code == 200
    assert response.context["adminform"].form["body"].errors == [
        "Nội dung dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú."
    ]
    assert not Entry.objects.filter(kind="knowledge.note").exists()


def test_tag_filter_only_offers_visible_ids_and_invalid_values_give_no_rows(owner: Client) -> None:
    from apps.knowledge.admin import NoteAdmin
    from apps.knowledge.models import Note
    from apps.knowledge.tests.factories import T0, make_note
    from apps.vault.admin_kit import TagFilter

    visible = make_note()
    hidden = make_note("Ghi chú CANARY-PRIVATE")
    force_nsfw(hidden)
    he, be = [Tag.objects.get(name=name).pk for name in ("HE", "BE")]
    vault.tag_entry(visible.pk, he, mode=PRIVATE, now=T0)
    vault.tag_entry(hidden.pk, be, mode=PRIVATE, now=T0)

    # PUBLIC admin is PIN-gated. Exercise the shared filter itself with the default mode.
    request = RequestFactory().get(LIST)
    notes = NoteAdmin(Note, admin.site)
    for tag_id, expected in [(str(he), [visible]), (str(be), []), ("invalid", [])]:
        tag_filter = TagFilter(request, {"tag": [tag_id]}, Note, notes)
        offered = dict(tag_filter.lookup_choices)
        assert offered[str(he)] == "Kết thúc · HE"
        assert str(be) not in offered  # only on an NSFW entry
        assert list(tag_filter.queryset(request, notes.get_queryset(request))) == expected
    assert "Kết thúc · BE" in owner.get(LIST, {"tag": str(be)}).content.decode()
    assert "Ghi chú CANARY-PRIVATE" not in owner.get(LIST, {"tag": str(he)}).content.decode()


def test_admin_delete_moves_the_note_to_the_trash(owner: Client) -> None:
    assert owner.post(ADD, {"name": TITLE, "body": ""}).status_code == 302
    note = Entry.objects.get(kind="knowledge.note")
    entry_id: UUID = note.pk
    assert owner.post(f"{LIST}{entry_id}/delete/", {"post": "yes"}).status_code == 302
    note.refresh_from_db()
    assert note.deleted_at is not None
    assert TITLE not in owner.get(LIST).content.decode()
