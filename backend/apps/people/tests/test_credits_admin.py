"""Credits and the source story in admin, through the services (PRIVATE-mode tool)."""

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.film import services as film_services
from apps.film.models import Film
from apps.film.tests.factories import T0, make_film
from apps.people import services
from apps.people.models import Credit, CreditRole, Person
from apps.people.tests.factories import PRIVATE, make_person
from tests.helpers import change_token, form_token, make_owner_client, unlock

FILM_FORM = {
    "format": "series", "style": "live_action", "country": "",
    "original_language": "", "year": "", "release_status": "", "status": "", "progress": "",
    "review": "", "sensitivity_override": "",
}  # fmt: skip


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_admin_credits_a_person_picked_by_name(admin_client: Client) -> None:
    movie, actor = make_film("Phim A"), make_person("Diễn viên A")
    form = admin_client.get(f"/admin/people/credit/add/?work={movie.pk}").content.decode()
    assert "Phim A" in form  # works and people are picked by name, not by id
    assert "Diễn viên A" in form
    assert "Ví dụ: Nhân vật chính." in form
    added = admin_client.post("/admin/people/credit/add/", {
        "work": movie.pk, "person": actor.pk, "new_person_name": "", "role": "actor",
        "character": "Vai A", "position": "",
    })  # fmt: skip
    assert added.status_code == 302
    credit = Credit.objects.get()
    assert (credit.role, credit.character, credit.position) == ("actor", "Vai A", 1)
    page = admin_client.get(f"/admin/film/film/{movie.pk}/change/").content.decode()
    assert "Diễn viên A" in page  # the film page lists its credits
    assert "Vai A" in page
    person_page = admin_client.get(f"/admin/people/person/{actor.pk}/change/").content.decode()
    assert "Phim A" in person_page  # the person page lists their works


@pytest.mark.django_db
def test_admin_types_a_new_person_and_checks_the_role(admin_client: Client) -> None:
    story = make_fiction("Truyện A")
    base = {"work": story.pk, "person": "", "character": "", "position": ""}
    wrong = admin_client.post(
        "/admin/people/credit/add/", {**base, "new_person_name": "Ai đó", "role": "actor"}
    )
    assert wrong.status_code == 200  # a form error, not a 500
    assert services.InvalidCredit.public_message in wrong.content.decode()
    assert not Person.objects.exists()
    neither = admin_client.post(
        "/admin/people/credit/add/", {**base, "new_person_name": "", "role": "author"}
    )
    assert neither.status_code == 200
    added = admin_client.post(
        "/admin/people/credit/add/", {**base, "new_person_name": "Tác giả mới", "role": "author"}
    )
    assert added.status_code == 302
    assert Person.objects.get().names.get().text == "Tác giả mới"


@pytest.mark.django_db
def test_admin_edits_and_removes_a_credit(admin_client: Client) -> None:
    movie, actor = make_film(), make_person()
    credit = services.add_credit(
        movie.pk, mode=PRIVATE, person_id=actor.pk, role=CreditRole.ACTOR, character="Vai A"
    )
    url = f"/admin/people/credit/{credit.pk}/change/"
    token = change_token(admin_client, url)
    wrong = admin_client.post(
        url, {**token, "role": "director", "character": "Vai A", "position": 1}
    )
    assert wrong.status_code == 200  # a director plays no character: a form error
    edited = admin_client.post(url, {**token, "role": "actor", "character": "Vai B", "position": 1})
    assert edited.status_code == 302
    credit.refresh_from_db()
    assert (credit.character, credit.position) == ("Vai B", 1)
    admin_client.post(f"/admin/people/credit/{credit.pk}/delete/", {"post": "yes"})
    assert not Credit.objects.exists()


@pytest.mark.django_db
def test_admin_picks_the_source_story_by_name(admin_client: Client) -> None:
    story, movie = make_fiction("Truyện gốc A"), make_film("Phim B")
    url = f"/admin/film/film/{movie.pk}/change/"
    page = admin_client.get(url)
    assert "Truyện gốc A" in page.content.decode()
    saved = admin_client.post(url, {**form_token(page), **FILM_FORM, "adapted_from": story.pk})
    assert saved.status_code == 302
    assert Film.objects.get(pk=movie.pk).adapted_from_id == story.pk


@pytest.mark.django_db
def test_person_and_character_names_are_kept_out_of_autofill(admin_client: Client) -> None:
    page = admin_client.get("/admin/people/credit/add/").content.decode()
    for field in ("new_person_name", "character"):
        tag = (
            page.split(f'name="{field}"')[0].rsplit("<input", 1)[1]
            + page.split(f'name="{field}"')[1].split(">", 1)[0]
        )
        assert 'autocomplete="off"' in tag, field


@pytest.mark.django_db
def test_admin_lists_the_films_made_from_a_story(admin_client: Client) -> None:
    story, other = make_fiction("Truyện gốc A"), make_fiction("Truyện B")
    from_story, plain = make_film("Phim chuyển thể"), make_film("Phim gốc")
    for film, source in ((from_story, story), (make_film("Phim từ B"), other)):
        film_services.update_film(
            film.pk, mode=PRIVATE, now=T0, changes={"adapted_from": source.pk}
        )
    story_page = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/").content.decode()
    assert f"/admin/film/film/?source={story.pk}" in story_page
    listed = admin_client.get(f"/admin/film/film/?source={story.pk}").content.decode()
    assert "Phim chuyển thể" in listed
    assert "Phim từ B" not in listed
    adapted = admin_client.get("/admin/film/film/?adapted=yes").content.decode()
    assert "Phim chuyển thể" in adapted
    assert "Phim gốc" not in adapted
    assert plain.pk  # listed under ?adapted=no
    assert "Phim gốc" in admin_client.get("/admin/film/film/?adapted=no").content.decode()
