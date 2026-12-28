"""Admin pages for stages (`WorkArcAdmin`) and work summary/ideas/stages sections
(docs/modules/work-parts.md → Admin)."""

from __future__ import annotations

from decimal import Decimal
from html import escape

import pytest
from django.test import Client
from django.urls import reverse

from apps.fiction.models import FictionFormat
from apps.fiction.tests.factories import make_fiction
from apps.film.models import FilmFormat, FilmStyle
from apps.film.tests.factories import make_film
from apps.vault import services
from apps.vault.admin_kit import STALE_CHECK_FIELD, STALE_DELETE_MESSAGE, STALE_FORM_MESSAGE
from apps.vault.models import SyncChange, WorkArc
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode
from shared.work_place import FILM_RANGE, STORY_RANGE, RangeEnd
from tests.helpers import change_token, make_owner_client, unlock

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _field_names(page: object) -> list[str]:
    adminform = page.context["adminform"]  # type: ignore[attr-defined]
    return [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in next(iter(adminform))
        for field in line
    ]


def test_story_and_film_pages_show_fields_in_spec_order_and_add_hides_readonly_sections(
    admin_client: Client,
) -> None:
    # Add pages show summary and ideas after review, without marked parts or stages.
    story_add = _field_names(admin_client.get("/admin/fiction/fiction/add/"))
    assert "marked_chapters" not in story_add
    assert "arcs" not in story_add
    assert story_add[story_add.index("review") : story_add.index("ideas") + 1] == [
        "review",
        "summary",
        "ideas",
    ]

    film_add = _field_names(admin_client.get("/admin/film/film/add/"))
    assert "marked_episodes" not in film_add
    assert "arcs" not in film_add
    assert film_add[film_add.index("review") : film_add.index("ideas") + 1] == [
        "review",
        "summary",
        "ideas",
    ]

    # Change pages show marked parts, summary, ideas, stages right after review.
    story = make_fiction("Truyện thứ tự")
    story_change = _field_names(admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/"))
    assert story_change[story_change.index("review") : story_change.index("chapters") + 1] == [
        "review",
        "marked_chapters",
        "summary",
        "ideas",
        "arcs",
        "ai_summaries",
        "chapters",
    ]

    film = make_film("Phim thứ tự")
    film_change = _field_names(admin_client.get(f"/admin/film/film/{film.pk}/change/"))
    assert film_change[film_change.index("review") : film_change.index("episodes") + 1] == [
        "review",
        "marked_episodes",
        "summary",
        "ideas",
        "arcs",
        "ai_summaries",
        "episodes",
    ]


def test_saving_story_or_film_with_same_two_line_texts_in_crlf_writes_nothing(
    admin_client: Client,
) -> None:
    two_lines = WorkData(
        review="Nhận xét 1\nNhận xét 2",
        summary="Tóm tắt 1\nTóm tắt 2",
        ideas="Ý tưởng 1\nÝ tưởng 2",
    )
    story = make_fiction("Truyện CRLF", work=two_lines)
    story_url = f"/admin/fiction/fiction/{story.pk}/change/"
    story_rev = story.rev
    outbox_before = SyncChange.objects.filter(entity_id=story.pk).count()
    response = admin_client.post(
        story_url,
        {
            **change_token(admin_client, story_url),
            "format": FictionFormat.TEXT,
            "chapter_count": "",
            "volume_chapters": "",
            "status": "",
            "progress": "",
            "release_status": "",
            "year": "",
            "country": "",
            "original_language": "",
            "review": "Nhận xét 1\r\nNhận xét 2",
            "summary": "Tóm tắt 1\r\nTóm tắt 2",
            "ideas": "Ý tưởng 1\r\nÝ tưởng 2",
        },
    )
    assert response.status_code == 302
    story.refresh_from_db()
    assert story.rev == story_rev
    assert SyncChange.objects.filter(entity_id=story.pk).count() == outbox_before

    film = make_film("Phim CRLF", work=two_lines)
    film_url = f"/admin/film/film/{film.pk}/change/"
    film_rev = film.rev
    film_outbox = SyncChange.objects.filter(entity_id=film.pk).count()
    response = admin_client.post(
        film_url,
        {
            **change_token(admin_client, film_url),
            "format": FilmFormat.SERIES,
            "style": FilmStyle.LIVE_ACTION,
            "adapted_from": "",
            "status": "",
            "release_status": "",
            "year": "",
            "country": "",
            "original_language": "",
            "review": "Nhận xét 1\r\nNhận xét 2",
            "summary": "Tóm tắt 1\r\nTóm tắt 2",
            "ideas": "Ý tưởng 1\r\nÝ tưởng 2",
        },
    )
    assert response.status_code == 302
    film.refresh_from_db()
    assert film.rev == film_rev
    assert SyncChange.objects.filter(entity_id=film.pk).count() == film_outbox


def test_add_edit_add_another_filter_and_delete_arc_from_story_and_film(
    admin_client: Client,
) -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ")
    film = make_film("Mùa hè năm ấy")
    story_url = f"/admin/fiction/fiction/{story.pk}/change/"
    film_url = f"/admin/film/film/{film.pk}/change/"
    story_add = reverse("admin:vault_workarc_add") + f"?entry={story.pk}"
    film_add = reverse("admin:vault_workarc_add") + f"?entry={film.pk}"

    # Story page links to add stage; add page shows story help text and capitalized labels.
    assert story_add in admin_client.get(story_url).content.decode()
    story_add_page = admin_client.get(story_add)
    assert story_add_page.status_code == 200
    story_form = story_add_page.context["adminform"].form
    assert story_form.fields["first_text"].help_text == STORY_RANGE.range_help
    assert story_form.fields["last_text"].help_text == STORY_RANGE.range_help
    for field in story_form.fields.values():
        assert field.label
        assert field.label[0].isupper()

    # Add a ranged stage from story -> redirects back to story and shows the formatted line.
    added = admin_client.post(
        story_add,
        {
            "entry": str(story.pk),
            "name": "Đại hội tông môn",
            "first_text": "40",
            "last_text": "62",
            "summary": "Đoạn cao trào.",
        },
        follow=True,
    )
    assert added.redirect_chain == [(story_url, 302)]
    story_html = added.content.decode()
    arc = WorkArc.objects.get(entry=story, name="Đại hội tông môn")
    arc_url = reverse("admin:vault_workarc_change", args=[arc.pk])
    assert f'<a href="{arc_url}">Đại hội tông môn (chương 40 → 62)</a>' in story_html

    # "Lưu và thêm mới" keeps `?entry=<story.pk>`.
    add_another = admin_client.post(
        story_add,
        {
            "entry": str(story.pk),
            "name": "Chặng không số",
            "first_text": "",
            "last_text": "",
            "summary": "",
            "_addanother": "1",
        },
    )
    assert add_another.status_code == 302
    assert add_another["Location"] == story_add
    bare_arc = WorkArc.objects.get(entry=story, name="Chặng không số")
    bare_url = reverse("admin:vault_workarc_change", args=[bare_arc.pk])
    assert (
        f'<a href="{bare_url}">Chặng không số</a>' in admin_client.get(story_url).content.decode()
    )

    # Film add page shows film help text, accepts film range and redirects back to film.
    film_add_page = admin_client.get(film_add)
    film_form = film_add_page.context["adminform"].form
    assert film_form.fields["first_text"].help_text == FILM_RANGE.range_help
    assert film_form.fields["last_text"].help_text == FILM_RANGE.range_help
    film_added = admin_client.post(
        film_add,
        {
            "entry": str(film.pk),
            "name": "Mùa mở đầu",
            "first_text": "Mùa 2 tập 4",
            "last_text": "9",
            "summary": "",
        },
        follow=True,
    )
    assert film_added.redirect_chain == [(film_url, 302)]
    assert "Mùa mở đầu (mùa 2, tập 4 → 9)" in film_added.content.decode()

    # Changelist filter `?entry=<story.pk>` shows only that story's stages.
    filtered = admin_client.get(reverse("admin:vault_workarc_changelist") + f"?entry={story.pk}")
    filtered_html = filtered.content.decode()
    assert "Đại hội tông môn" in filtered_html
    assert "Mùa mở đầu" not in filtered_html

    # Editing an existing stage updates name, range and summary and returns to the story.
    arc_token = change_token(admin_client, arc_url)
    edited = admin_client.post(
        arc_url,
        {
            **arc_token,
            "name": "Đại hội võ lâm",
            "first_text": "Quyển 3 chương 2",
            "last_text": "chương 8",
            "summary": "Tóm tắt mới.",
        },
        follow=True,
    )
    assert edited.redirect_chain == [(story_url, 302)]
    assert "Đại hội võ lâm (quyển 3, chương 2 → 8)" in edited.content.decode()
    arc.refresh_from_db()
    assert arc.summary == "Tóm tắt mới."

    # Opening a rangeless stage's change page works cleanly and keeps range empty.
    bare_page = admin_client.get(bare_url)
    assert bare_page.status_code == 200
    assert bare_page.context["adminform"].form.initial.get("first_text") in (None, "")

    # Bare add page and malformed `?entry=` load cleanly without leaking.
    assert admin_client.get(reverse("admin:vault_workarc_add")).status_code == 200
    assert (
        admin_client.get(reverse("admin:vault_workarc_add") + "?entry=not-a-uuid").status_code
        == 200
    )

    # Deleting a stage from its change page redirects back to its owning work.
    delete_url = reverse("admin:vault_workarc_delete", args=[arc.pk])
    confirm = admin_client.get(delete_url)
    assert confirm.status_code == 200
    token = confirm.context[STALE_CHECK_FIELD]
    deleted = admin_client.post(delete_url, {"post": "yes", STALE_CHECK_FIELD: token})
    assert deleted.status_code == 302
    assert deleted["Location"] == story_url
    assert not WorkArc.objects.filter(pk=arc.pk).exists()


def test_refusal_keeps_typed_inputs_stale_form_refused_and_html_escaped(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện <b>an toàn</b>")
    arc = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Chặng <b>thử</b>",
        first=RangeEnd(None, Decimal("10")),
        last=RangeEnd(None, Decimal("20")),
        summary="Tóm tắt gốc",
    )

    # HTML is escaped on the work page and changelist.
    story_html = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/").content.decode()
    assert escape("Chặng <b>thử</b> (chương 10 → 20)") in story_html
    assert "Chặng <b>thử</b>" not in story_html
    list_html = admin_client.get(reverse("admin:vault_workarc_changelist")).content.decode()
    assert escape("Chặng <b>thử</b>") in list_html
    assert "Chặng <b>thử</b>" not in list_html

    # Invalid range keeps typed values in the form boxes and writes nothing.
    arc_url = reverse("admin:vault_workarc_change", args=[arc.pk])
    token = change_token(admin_client, arc_url)
    refused = admin_client.post(
        arc_url,
        {
            **token,
            "name": "Tên đang gõ",
            "first_text": "62",
            "last_text": "40",
            "summary": "Đang viết dở",
        },
    )
    assert refused.status_code == 200
    html = refused.content.decode()
    assert STORY_RANGE.range_error in html
    assert 'value="Tên đang gõ"' in html
    assert 'value="62"' in html
    assert 'value="40"' in html
    assert "Đang viết dở" in html

    # Punctuation-only name and duplicate name are refused on the form with their spec messages.
    other = services.add_arc(story.pk, mode=PRIVATE, name="Chặng khác")
    bad_name = admin_client.post(
        arc_url,
        {**token, "name": "!!!", "first_text": "10", "last_text": "20", "summary": ""},
    )
    assert bad_name.status_code == 200
    assert services.InvalidArcName.public_message in bad_name.content.decode()
    dup_name = admin_client.post(
        arc_url,
        {**token, "name": "CHẶNG KHÁC!", "first_text": "10", "last_text": "20", "summary": ""},
    )
    assert dup_name.status_code == 200
    assert services.DuplicateArc.public_message in dup_name.content.decode()
    assert WorkArc.objects.filter(pk=other.pk).exists()

    # Stale change form is refused without overwriting newer changes.
    services.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Sửa ở tab khác"})
    stale = admin_client.post(
        arc_url,
        {
            **token,
            "name": "Chặng <b>thử</b>",
            "first_text": "Chương 10",
            "last_text": "Chương 20",
            "summary": "Bản cũ đè lên",
        },
    )
    assert stale.status_code == 200
    assert STALE_FORM_MESSAGE in stale.content.decode()
    arc.refresh_from_db()
    assert arc.summary == "Sửa ở tab khác"

    # Stale delete confirmation is also refused.
    delete_url = reverse("admin:vault_workarc_delete", args=[arc.pk])
    delete_token = admin_client.get(delete_url).context[STALE_CHECK_FIELD]
    services.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Sửa trước khi xóa"})
    stale_del = admin_client.post(
        delete_url, {"post": "yes", STALE_CHECK_FIELD: delete_token}, follow=True
    )
    assert STALE_DELETE_MESSAGE in stale_del.content.decode()
    assert WorkArc.objects.filter(pk=arc.pk).exists()


def test_admin_list_orders_stages_within_a_work_and_groups_works_without_mixing(
    admin_client: Client,
) -> None:
    story_b = make_fiction("Truyện B")
    film_a = make_film("Phim A")

    # Add stages interleaved and out of order across both works.
    no_range = services.add_arc(story_b.pk, mode=PRIVATE, name="Chú thích cuối")
    film_s2 = services.add_arc(
        film_a.pk,
        mode=PRIVATE,
        name="Mùa hai",
        first=RangeEnd(2, None),
        last=RangeEnd(2, None),
    )
    later = services.add_arc(
        story_b.pk,
        mode=PRIVATE,
        name="Trận cuối",
        first=RangeEnd(None, Decimal("40")),
        last=RangeEnd(None, Decimal("62")),
    )
    tie_b = services.add_arc(
        story_b.pk,
        mode=PRIVATE,
        name="Giai đoạn B",
        first=RangeEnd(None, Decimal("10")),
        last=RangeEnd(None, Decimal("15")),
    )
    film_s1 = services.add_arc(
        film_a.pk,
        mode=PRIVATE,
        name="Mùa một",
        first=RangeEnd(1, None),
        last=RangeEnd(1, None),
    )
    tie_a = services.add_arc(
        story_b.pk,
        mode=PRIVATE,
        name="Giai đoạn A",
        first=RangeEnd(None, Decimal("10")),
        last=RangeEnd(None, Decimal("30")),
    )
    vol_ch = services.add_arc(
        story_b.pk,
        mode=PRIVATE,
        name="Quyển 1 đầu",
        first=RangeEnd(1, Decimal("1")),
        last=RangeEnd(1, Decimal("4")),
    )
    vol_whole = services.add_arc(
        story_b.pk,
        mode=PRIVATE,
        name="Toàn quyển 1",
        first=RangeEnd(1, None),
        last=RangeEnd(1, None),
    )
    early = services.add_arc(
        story_b.pk,
        mode=PRIVATE,
        name="Khởi đầu",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("5")),
    )

    changelist = reverse("admin:vault_workarc_changelist")
    filtered = admin_client.get(f"{changelist}?entry={story_b.pk}")
    assert filtered.status_code == 200
    expected_story_order = [
        early.pk,
        tie_a.pk,
        tie_b.pk,
        later.pk,
        vol_whole.pk,
        vol_ch.pk,
        no_range.pk,
    ]
    assert [row.pk for row in filtered.context["cl"].result_list] == expected_story_order

    # Unfiltered list keeps each work's stages grouped together without mixing.
    unfiltered = admin_client.get(changelist)
    assert unfiltered.status_code == 200
    assert [row.pk for row in unfiltered.context["cl"].result_list] == [
        film_s1.pk,
        film_s2.pk,
        *expected_story_order,
    ]
