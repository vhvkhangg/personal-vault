"""Story admin writes through the services (PRIVATE-mode tool)."""

import pytest
from django.test import Client

from apps.fiction.models import STATUS_LABELS, Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.sync.models import ReceivedBundle
from apps.vault import services as vault
from apps.vault.models import ProgressStatus
from apps.vault.selectors import visible
from apps.vault.services import UnhideWaitsForHide, WorkData
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client, unlock


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_admin_adds_a_story_with_its_name(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "Truyện từ admin", "format": FictionFormat.TEXT, "progress": "", "review": "",
         "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story = Fiction.objects.get()
    assert story.kind == Fiction.entry_kind()
    assert story.names.get().text == "Truyện từ admin"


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
    assert (story.format, story.progress) == (FictionFormat.COMIC, "Chương 9")
    assert story.rev != rev  # stamped: went through save_with_stamp


@pytest.mark.django_db
def test_admin_shows_why_a_waiting_hide_refuses_an_edit(admin_client: Client) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    rev = story.rev
    ReceivedBundle.objects.create(
        machine="laptop", sequence=1, received_at=T0, pending_hides={str(story.pk): True}
    )

    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {**change_token(admin_client, url), "format": FictionFormat.COMIC, "progress": "",
         "review": "", "release_status": "", "status": ""}, follow=True,
    )  # fmt: skip

    assert response.status_code == 200
    assert UnhideWaitsForHide.public_message in response.content.decode()
    story.refresh_from_db()
    assert (story.rev, story.nsfw, story.format) == (rev, True, FictionFormat.TEXT)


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
    assert "Bạn có chắc" in confirmation
    assert "Are you sure" not in confirmation
    assert "Yes, I\u2019m sure" not in confirmation
    assert "Take me back" not in confirmation
