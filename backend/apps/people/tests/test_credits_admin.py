"""Credits, the source story and an account's holder in admin, through the services."""

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.film import services as film_services
from apps.film.models import Film
from apps.film.tests.factories import T0, make_film
from apps.people import services
from apps.people.models import Account, Credit, CreditRole, Person
from apps.people.tests.factories import PRIVATE, make_account, make_person
from tests.helpers import change_token, delete_token, form_token, make_owner_client, unlock

FILM_FORM = {
    "format": "series", "style": "live_action", "country": "",
    "original_language": "", "year": "", "release_status": "", "status": "",
    "review": "",
}  # fmt: skip


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_credit_add_page_labels_work_and_person_in_vietnamese(admin_client: Client) -> None:
    response = admin_client.get("/admin/people/credit/add/")
    assert response.status_code == 200
    fields = response.context["adminform"].form.fields
    assert fields["work"].label == "Tác phẩm"
    assert fields["person"].label == "Người"
    html = response.content.decode()
    assert "Tác phẩm:" in html
    assert "Người:" in html
    assert ">Work:<" not in html
    assert ">Person:<" not in html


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
    delete_url = f"/admin/people/credit/{credit.pk}/delete/"
    admin_client.post(delete_url, {**delete_token(admin_client, delete_url), "post": "yes"})
    assert not Credit.objects.exists()


@pytest.mark.django_db
def test_a_credit_edited_into_a_role_the_person_has_is_a_form_error(admin_client: Client) -> None:
    movie, person = make_film(), make_person()
    services.add_credit(movie.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.DIRECTOR)
    actor = services.add_credit(movie.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR)
    url = f"/admin/people/credit/{actor.pk}/change/"
    form = {**change_token(admin_client, url), "character": "", "position": 2}
    refused = admin_client.post(url, {**form, "role": CreditRole.DIRECTOR})
    assert refused.status_code == 200
    assert services.DuplicateCredit.public_message in refused.content.decode()
    actor.refresh_from_db()
    assert actor.role == CreditRole.ACTOR
    assert admin_client.post(url, {**form, "role": CreditRole.ACTOR}).status_code == 302


@pytest.mark.django_db
def test_admin_picks_the_source_story_by_name(admin_client: Client) -> None:
    story, movie = make_fiction("Truyện gốc A"), make_film("Phim B")
    url = f"/admin/film/film/{movie.pk}/change/"
    page = admin_client.get(url)
    assert "Truyện gốc A" in page.content.decode()
    saved = admin_client.post(url, {**form_token(page), **FILM_FORM, "adapted_from": story.pk})
    assert saved.status_code == 302
    assert Film.objects.get(pk=movie.pk).adapted_from_id == story.pk


HIDDEN_LINK = "Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi."


@pytest.mark.django_db
def test_the_source_story_changes_in_admin_without_the_pin() -> None:
    client = make_owner_client()
    story, movie = make_fiction("Truyện gốc A"), make_film("Phim B")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    url = f"/admin/film/film/{movie.pk}/change/"
    changed = {**FILM_FORM, "adapted_from": story.pk}
    assert client.post(url, {**change_token(client, url), **changed}).status_code == 302
    assert Film.objects.get(pk=movie.pk).adapted_from_id == story.pk

    film_services.update_film(movie.pk, mode=PRIVATE, now=T0, changes={"adapted_from": hidden.pk})
    page = client.get(url)
    assert str(hidden.pk) not in page.content.decode()
    refused = client.post(url, {**form_token(page), **changed})
    assert refused.status_code == 200  # a form error
    assert HIDDEN_LINK in refused.content.decode()
    kept = client.post(url, {**form_token(page), **FILM_FORM, "year": "2020", "adapted_from": ""})
    assert kept.status_code == 302
    saved = Film.objects.get(pk=movie.pk)
    assert (saved.adapted_from_id, saved.year) == (hidden.pk, 2020)


@pytest.mark.django_db
def test_the_holder_changes_in_admin_without_the_pin() -> None:
    client = make_owner_client()
    owner = make_person("Người A")
    hidden = make_person("Bạn CANARY-PRIVATE", nsfw=True)
    account = make_account("Kênh thử")
    form = {
        "platform": account.platform_id, "handle": account.handle, "external_id": "", "url": "",
        "note": "", "holder": owner.pk,
    }  # fmt: skip
    url = f"/admin/people/account/{account.pk}/change/"
    assert client.post(url, {**change_token(client, url), **form}).status_code == 302
    assert Account.objects.get(pk=account.pk).holder_id == owner.pk

    services.update_account(account.pk, mode=PRIVATE, now=T0, changes={"person": hidden.pk})
    page = client.get(url)
    assert str(hidden.pk) not in page.content.decode()
    refused = client.post(url, {**form_token(page), **form})
    assert refused.status_code == 200
    assert HIDDEN_LINK in refused.content.decode()
    kept = client.post(url, {**form_token(page), **form, "holder": "", "note": "Ghi chú mới"})
    assert kept.status_code == 302
    saved = Account.objects.get(pk=account.pk)
    assert (saved.holder_id, saved.note) == (hidden.pk, "Ghi chú mới")


@pytest.mark.django_db
def test_an_account_that_clashes_with_a_hidden_one_gets_the_fixed_text() -> None:
    client = make_owner_client()
    hidden = make_account("Kênh CANARY-PRIVATE", external_id="555", nsfw=True)
    shown = make_account("Kênh thường", handle="thuong", external_id="777")
    form = {"platform": hidden.platform_id, "handle": "moi", "url": "", "note": "", "holder": ""}
    url = f"/admin/people/account/{shown.pk}/change/"
    new = {"name": "Kênh mới", "new_status": ""}
    for page, extra in (("/admin/people/account/add/", new), (url, change_token(client, url))):
        refused = client.post(page, {**form, **extra, "external_id": "555"})
        assert refused.status_code == 200
        html = refused.content.decode()
        assert services.HiddenAccountExists.public_message in html
        assert services.AccountExists.public_message not in html
        assert "CANARY-PRIVATE" not in html
        # Another mistake on the same form never stops this check, so the answer is the same.
        for mistake in ({"new_status": "followed", "new_decided_on": "2999-01-01"},
                        {"url": "không phải link"}):  # fmt: skip
            both = client.post(page, {**form, **extra, "external_id": "555", **mistake})
            assert both.status_code == 200
            errors = both.context["adminform"].form.errors
            assert errors["external_id"] == [services.HiddenAccountExists.public_message]
            assert errors["__all__"]
            assert services.AccountExists.public_message not in both.content.decode()
    seen = client.post("/admin/people/account/add/", {**form, **new, "external_id": "777"})
    assert services.AccountExists.public_message in seen.content.decode()


@pytest.mark.django_db
def test_credits_are_ordered_in_admin_without_the_pin() -> None:
    client = make_owner_client()
    movie = make_film()
    names = {"A": make_person("A"), "B": make_person("B"), "C": make_person("C")}
    hidden = make_person("Bí mật CANARY-PRIVATE", nsfw=True)
    first = services.add_credit(movie.pk, mode=PRIVATE, person_id=names["A"].pk, role="actor")
    services.add_credit(movie.pk, mode=PRIVATE, person_id=hidden.pk, role="actor")
    services.add_credit(movie.pk, mode=PRIVATE, person_id=names["B"].pk, role="actor")
    url = f"/admin/people/credit/{first.pk}/change/"
    moved = {**change_token(client, url), "role": "actor", "character": "", "position": 2}
    assert client.post(url, moved).status_code == 302
    ordered = list(Credit.objects.order_by("position").values_list("person_id", flat=True))
    assert ordered == [names["B"].pk, hidden.pk, names["A"].pk]
    add = {"work": movie.pk, "person": names["C"].pk, "new_person_name": "", "role": "actor",
           "character": ""}  # fmt: skip
    past = client.post("/admin/people/credit/add/", {**add, "position": 9})
    assert past.status_code == 200  # a form error, not a 500
    assert services.InvalidCredit.public_message in past.content.decode()
    assert client.post("/admin/people/credit/add/", {**add, "position": 1}).status_code == 302
    assert Credit.objects.order_by("position", "id").first() == Credit.objects.get(
        person=names["C"]
    )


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
