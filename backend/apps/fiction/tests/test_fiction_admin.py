"""Story admin writes through the services."""

from decimal import Decimal
from typing import Any

import pytest
from django.test import Client

from apps.fiction.models import STATUS_LABELS, Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault import services as vault
from apps.vault.models import ProgressStatus
from apps.vault.selectors import visible
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind
from tests.helpers import change_token, make_owner_client, unlock


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_admin_adds_a_story_with_its_name_and_progress(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "Truyện từ admin", "format": FictionFormat.TEXT, "progress": "  Chương 12 ",
         "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story = Fiction.objects.get()
    assert story.kind == Fiction.entry_kind()
    assert story.names.get().text == "Truyện từ admin"
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("12"))


@pytest.mark.django_db
def test_admin_form_keeps_story_fields_and_progress_after_status(admin_client: Client) -> None:
    add_page = admin_client.get("/admin/fiction/fiction/add/")
    add_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in next(iter(add_page.context["adminform"]))
        for field in line
    ]
    assert add_fields == [
        "name",
        "format",
        "chapter_count",
        "volume_chapters",
        "status",
        "progress",
        "release_status",
        "year",
        "country",
        "original_language",
        "review",
        "summary",
        "ideas",
        "nsfw",
    ]
    story = make_fiction("Truyện thứ tự")
    change_page = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/")
    change_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in next(iter(change_page.context["adminform"]))
        for field in line
    ]
    assert change_fields == [
        "format",
        "chapter_count",
        "volume_chapters",
        "status",
        "progress",
        "release_status",
        "year",
        "country",
        "original_language",
        "review",
        "marked_chapters",
        "summary",
        "ideas",
        "arcs",
        "ai_summaries",
        "chapters",
        "credits",
        "adaptations",
        "pv_state",
        "entry_box",  # "Nằm trong bộ sưu tập" (`vault.entry_boxes`)
        "nsfw",
    ]


@pytest.mark.django_db
def test_admin_edits_through_the_service(admin_client: Client) -> None:
    story = make_fiction()
    rev = story.rev
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {**change_token(admin_client, url), "format": FictionFormat.COMIC, "progress": "Chương 9",
         "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story.refresh_from_db()
    assert (story.format, story.progress_place) == (
        FictionFormat.COMIC,
        Place(0, PlaceKind.CHAPTER, Decimal("9")),
    )
    assert story.rev != rev  # stamped: went through save_with_stamp


@pytest.mark.django_db
def test_admin_shows_a_bad_year_as_a_form_error(admin_client: Client) -> None:
    story = make_fiction()
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {**change_token(admin_client, url), "format": FictionFormat.TEXT, "year": 3000,
         "progress": "", "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 200
    story.refresh_from_db()
    assert story.year is None


@pytest.mark.django_db
def test_admin_delete_moves_the_story_to_the_trash(admin_client: Client) -> None:
    story = make_fiction()
    admin_client.post(f"/admin/fiction/fiction/{story.pk}/delete/", {"post": "yes"})
    story.refresh_from_db()
    assert story.deleted_at is not None  # in the trash, not deleted for good
    other = make_fiction("Truyện khác")
    admin_client.post(
        "/admin/fiction/fiction/",
        {"action": "delete_selected", "_selected_action": [other.pk], "post": "yes"},
    )
    other.refresh_from_db()
    assert other.deleted_at is not None


@pytest.mark.django_db
def test_admin_lists_live_stories_only(admin_client: Client) -> None:
    shown = make_fiction("Còn")
    gone = make_fiction("Đã xóa")
    vault.trash_entry(gone.pk, mode=PrivacyMode.PRIVATE, now=T0)
    page = admin_client.get("/admin/fiction/fiction/").content.decode()
    assert "Còn" in page
    assert "Đã xóa" not in page
    assert admin_client.get(f"/admin/fiction/fiction/{shown.pk}/change/").status_code == 200


@pytest.mark.django_db
def test_admin_reads_statuses_as_reading(admin_client: Client) -> None:
    make_fiction(work=WorkData(status=ProgressStatus.IN_PROGRESS))
    page = admin_client.get("/admin/fiction/fiction/").content.decode()
    assert 'class="field-status_label">Đang đọc</td>' in page
    assert 'class="field-status_label">Đang xem</td>' not in page


def test_every_status_has_a_story_label() -> None:
    # A new status without a label would make the admin form refuse to save it.
    assert set(STATUS_LABELS) == set(ProgressStatus.values)


@pytest.mark.django_db
def test_admin_refuses_a_name_without_letters(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "???", "format": FictionFormat.TEXT, "progress": "", "review": "",
         "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 200  # a form error, not a 500
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_author_names_are_kept_out_of_autofill(admin_client: Client) -> None:
    page = admin_client.get("/admin/fiction/fiction/add/").content.decode()
    for field in ("name",):
        tag = (
            page.split(f'name="{field}"')[0].rsplit("<input", 1)[1]
            + page.split(f'name="{field}"')[1].split(">", 1)[0]
        )
        assert 'autocomplete="off"' in tag, field


@pytest.mark.django_db
def test_admin_can_add_a_private_story(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "Riêng CANARY-PRIVATE", "format": FictionFormat.TEXT, "nsfw": "on",
         "progress": "", "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story = Fiction.objects.get()
    assert story.nsfw is True
    assert not visible(Fiction.objects.all(), mode=PrivacyMode.PUBLIC).exists()


@pytest.mark.django_db
def test_story_admin_explains_an_out_of_range_year(admin_client: Client) -> None:
    from apps.vault.models import WORK_YEAR_MESSAGE

    response = admin_client.post(
        "/admin/fiction/fiction/add/", {"name": "Truyện thử", "format": "text", "year": 3000}
    )
    assert response.status_code == 200
    assert "Hãy sửa lỗi bên dưới." in response.content.decode()
    assert WORK_YEAR_MESSAGE in response.context["adminform"].form.errors["year"]
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_action_and_delete_confirmation_read_in_vietnamese(admin_client: Client) -> None:
    story = make_fiction("Truyện thử")
    page = admin_client.get("/admin/fiction/fiction/").content.decode()
    assert ">Chạy</button>" in page
    confirmation = admin_client.get(f"/admin/fiction/fiction/{story.pk}/delete/").content.decode()
    assert "Bỏ truyện “Truyện thử” vào Thùng rác?" in confirmation
    assert "Are you sure" not in confirmation
    assert "Yes, I\u2019m sure" not in confirmation
    assert "Take me back" not in confirmation


def _empty_story_post(**extra: object) -> dict[str, object]:
    return {
        "format": FictionFormat.TEXT,
        "progress": "",
        "review": "",
        "release_status": "",
        "status": "",
        **extra,
    }


def _fieldset_field_names(fieldset: Any) -> list[str]:
    return [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in fieldset
        for field in line
    ]


@pytest.mark.django_db
def test_story_add_and_change_pages_have_no_runs_and_keep_nsfw_in_first_fieldset(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    for url in ("/admin/fiction/fiction/add/", f"/admin/fiction/fiction/{story.pk}/change/"):
        page = admin_client.get(url)
        html = page.content.decode()
        assert "Các lần đọc" not in html
        assert "Thêm một lần đọc" not in html
        for field in ("new_run_status", "new_run_started", "new_run_ended", "new_run_note"):
            assert f'name="{field}"' not in html
            assert field not in page.context["adminform"].form.fields
        fieldsets = list(page.context["adminform"])
        assert len(fieldsets) == 1
        assert "nsfw" in _fieldset_field_names(fieldsets[0])


@pytest.mark.django_db
def test_posting_new_run_status_changes_nothing_and_saving_follows_django_redirects(
    admin_client: Client,
) -> None:
    # Add with extra new_run_status -> creates story, ignores run fields, returns to list.
    res_add = admin_client.post(
        "/admin/fiction/fiction/add/",
        _empty_story_post(
            name="Truyện không lần đọc",
            new_run_status="done",
            new_run_ended="20/12/2026",
        ),
    )
    assert res_add.status_code == 302
    assert res_add["Location"] == "/admin/fiction/fiction/"
    story = Fiction.objects.get()
    rev_before = story.rev
    url = f"/admin/fiction/fiction/{story.pk}/change/"

    # Change posting only new_run_status -> changes nothing on the story and returns to list.
    res_noop = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(new_run_status="done", new_run_ended="2026"),
        },
    )
    assert res_noop.status_code == 302
    assert res_noop["Location"] == "/admin/fiction/fiction/"
    story.refresh_from_db()
    assert story.rev == rev_before

    # Saving a real change returns to the list; "Lưu và tiếp tục" returns to the change page.
    res_save = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(progress="Chương 5", new_run_status="in_progress"),
        },
    )
    assert res_save.status_code == 302
    assert res_save["Location"] == "/admin/fiction/fiction/"
    story.refresh_from_db()
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("5"))

    res_continue = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(progress="Chương 6", _continue="Lưu và tiếp tục chỉnh sửa"),
        },
    )
    assert res_continue.status_code == 302
    assert res_continue["Location"] == url
    story.refresh_from_db()
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("6"))


@pytest.mark.django_db
def test_workrun_admin_address_answers_404() -> None:
    client = make_owner_client()
    assert client.get("/admin/vault/workrun/").status_code == 404
    unlock(client)
    assert client.get("/admin/vault/workrun/").status_code == 404
