"""Story admin writes through the services (PRIVATE-mode tool)."""

import pytest
from django.test import Client

from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.tests.factories import make_fiction
from tests.helpers import make_owner_client, unlock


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
         "creators_text": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story = Fiction.objects.get()
    assert story.kind == Fiction.entry_kind()
    assert story.names.get().text == "Truyện từ admin"


@pytest.mark.django_db
def test_admin_edits_through_the_service(admin_client: Client) -> None:
    story = make_fiction()
    rev = story.rev
    response = admin_client.post(
        f"/admin/fiction/fiction/{story.pk}/change/",
        {"format": FictionFormat.COMIC, "progress": "Chương 9", "review": "", "creators_text": "",
         "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story.refresh_from_db()
    assert (story.format, story.progress) == (FictionFormat.COMIC, "Chương 9")
    assert story.rev != rev  # stamped: went through save_with_stamp


@pytest.mark.django_db
def test_admin_shows_a_bad_year_as_a_form_error(admin_client: Client) -> None:
    story = make_fiction()
    response = admin_client.post(
        f"/admin/fiction/fiction/{story.pk}/change/",
        {"format": FictionFormat.TEXT, "year": 3000, "progress": "", "review": "",
         "creators_text": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 200
    story.refresh_from_db()
    assert story.year is None
