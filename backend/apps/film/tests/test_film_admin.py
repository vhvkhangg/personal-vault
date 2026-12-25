"""Film admin writes through the services."""

from datetime import UTC, date, datetime

import pytest
from django.test import Client

from apps.film import services
from apps.film.models import STATUS_LABELS, Film, FilmFormat, FilmStyle
from apps.film.tests.factories import T0, make_film
from apps.vault import services as vault
from apps.vault.models import (
    OPEN_RUN_HAS_END_MESSAGE,
    RUN_DATE_HELP,
    SECOND_OPEN_RUN_MESSAGE,
    ProgressStatus,
    RunStatus,
    WorkRun,
)
from apps.vault.selectors import visible
from apps.vault.services import InvalidRun, InvalidRunDate, RunData, RunDatesReversed, WorkData
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, change_token, make_owner_client, unlock

EMPTY_WORK = {"progress": "", "review": "", "release_status": "", "status": ""}


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_admin_adds_a_film_with_its_name(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/film/film/add/",
        {"name": "Phim từ admin", "format": FilmFormat.MOVIE, "style": FilmStyle.ANIMATION,
         **EMPTY_WORK},
    )  # fmt: skip
    assert response.status_code == 302
    film = Film.objects.get()
    assert (film.kind, film.style) == (Film.entry_kind(), FilmStyle.ANIMATION)
    assert film.names.get().text == "Phim từ admin"


@pytest.mark.django_db
def test_admin_edits_through_the_service(admin_client: Client) -> None:
    film = make_film()
    rev = film.rev
    url = f"/admin/film/film/{film.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "format": FilmFormat.SERIES,
            "style": FilmStyle.OTHER,
            **EMPTY_WORK,
            "progress": "S1E2",
        },
    )
    assert response.status_code == 302
    film.refresh_from_db()
    assert (film.style, film.progress) == (FilmStyle.OTHER, "S1E2")
    assert film.rev != rev  # stamped: went through save_with_stamp


@pytest.mark.django_db
def test_admin_shows_a_bad_year_as_a_form_error(admin_client: Client) -> None:
    film = make_film()
    url = f"/admin/film/film/{film.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "format": FilmFormat.SERIES,
            "style": FilmStyle.LIVE_ACTION,
            "year": 3000,
            **EMPTY_WORK,
        },
    )
    assert response.status_code == 200
    film.refresh_from_db()
    assert film.year is None


@pytest.mark.django_db
def test_admin_shows_the_episodes_by_season(admin_client: Client) -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PrivacyMode.PRIVATE, now=T0, season=1, first=1, last=4)
    services.mark_watched_up_to(
        film.pk, mode=PrivacyMode.PRIVATE, now=T0, season=1, number=3, watched_on=date(2026, 6, 1)
    )
    page = admin_client.get(f"/admin/film/film/{film.pk}/change/").content.decode()
    assert "Mùa 1: 4 tập, đã xem 3" in page
    assert "không rõ ngày" not in page


@pytest.mark.django_db
def test_admin_shows_undated_watched_episodes_count(admin_client: Client) -> None:
    film = make_film()
    [ep1, *_] = services.add_episodes(
        film.pk, mode=PrivacyMode.PRIVATE, now=T0, season=1, first=1, last=4
    )
    services.update_episode(
        ep1.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        changes={"watched": True, "watched_on": date(2026, 6, 1)},
    )
    services.mark_watched_up_to(film.pk, mode=PrivacyMode.PRIVATE, now=T0, season=1, number=3)
    page = admin_client.get(f"/admin/film/film/{film.pk}/change/").content.decode()
    assert "Mùa 1: 4 tập, đã xem 3 (2 tập không rõ ngày)" in page


@pytest.mark.django_db
def test_admin_reads_statuses_as_watching(admin_client: Client) -> None:
    make_film("Đang chạy", work=WorkData(status=ProgressStatus.IN_PROGRESS))
    page = admin_client.get("/admin/film/film/").content.decode()
    assert 'class="field-status_label">Đang xem</td>' in page
    assert "đọc" not in page.split('id="changelist"', 1)[1]
    assert "Đang chạy" not in admin_client.get("/admin/film/film/?status=done").content.decode()
    shown = admin_client.get("/admin/film/film/?status=in_progress").content.decode()
    assert "Đang chạy" in shown


def test_every_status_has_a_film_label() -> None:
    # A new status without a label would make the admin form refuse to save it.
    assert set(STATUS_LABELS) == set(ProgressStatus.values)


@pytest.mark.django_db
def test_admin_delete_moves_the_film_to_the_trash(admin_client: Client) -> None:
    film = make_film()
    admin_client.post(f"/admin/film/film/{film.pk}/delete/", {"post": "yes"})
    film.refresh_from_db()
    assert film.deleted_at is not None  # in the trash, not deleted for good
    other = make_film("Phim khác")
    admin_client.post(
        "/admin/film/film/",
        {"action": "delete_selected", "_selected_action": [other.pk], "post": "yes"},
    )
    other.refresh_from_db()
    assert other.deleted_at is not None


@pytest.mark.django_db
def test_admin_lists_live_films_only(admin_client: Client) -> None:
    shown = make_film("Còn")
    gone = make_film("Đã xóa")
    vault.trash_entry(gone.pk, mode=PrivacyMode.PRIVATE, now=T0)
    page = admin_client.get("/admin/film/film/").content.decode()
    assert "Còn" in page
    assert "Đã xóa" not in page
    assert admin_client.get(f"/admin/film/film/{shown.pk}/change/").status_code == 200


@pytest.mark.django_db
def test_admin_refuses_a_name_without_letters(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/film/film/add/",
        {"name": "???", "format": FilmFormat.MOVIE, "style": FilmStyle.OTHER, **EMPTY_WORK},
    )
    assert response.status_code == 200  # a form error, not a 500
    assert not Film.objects.exists()


@pytest.mark.django_db
def test_person_names_are_kept_out_of_autofill(admin_client: Client) -> None:
    page = admin_client.get("/admin/film/film/add/").content.decode()
    for field in ("name",):
        assert f'name="{field}"' in page
        tag = (
            page.split(f'name="{field}"')[0].rsplit("<input", 1)[1]
            + page.split(f'name="{field}"')[1].split(">", 1)[0]
        )
        assert 'autocomplete="off"' in tag, field


@pytest.mark.django_db
def test_admin_can_add_a_private_film(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/film/film/add/",
        {"name": "Riêng CANARY-PRIVATE", "format": FilmFormat.MOVIE,
         "style": FilmStyle.LIVE_ACTION, "nsfw": "on", **EMPTY_WORK},
    )  # fmt: skip
    assert response.status_code == 302
    film = Film.objects.get()
    assert film.nsfw is True
    assert not visible(Film.objects.all(), mode=PrivacyMode.PUBLIC).exists()


def _empty_film_post(**extra: object) -> dict[str, object]:
    return {
        "format": FilmFormat.MOVIE,
        "style": FilmStyle.LIVE_ACTION,
        **EMPTY_WORK,
        "new_run_status": "",
        "new_run_started": "",
        "new_run_ended": "",
        "new_run_note": "",
        **extra,
    }


@pytest.mark.django_db
def test_film_walkthrough_3_and_change_page_runs(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 12, 25, 9, 0, tzinfo=UTC)))
    add_response = admin_client.get("/admin/film/film/add/")
    add_page = add_response.content.decode()
    assert "Thêm một lần xem" in add_page
    assert RUN_DATE_HELP in add_page
    for field in ("new_run_status", "new_run_started", "new_run_ended", "new_run_note"):
        assert f'name="{field}"' in add_page
        snippet = (
            add_page.split(f'name="{field}"')[0].rsplit("<", 1)[1]
            + add_page.split(f'name="{field}"')[1].split(">", 1)[0]
        )
        assert 'autocomplete="off"' in snippet, field
    assert list(add_response.context["adminform"].form.fields["new_run_status"].choices) == [
        ("", "---------"),
        (RunStatus.IN_PROGRESS, "Đang xem"),
        (RunStatus.DONE, "Đã xem"),
        (RunStatus.DROPPED, "Bỏ dở"),
    ]

    # Walk-through 3: add film "Phim B" and its watch run in one save -> lands on film's page.
    res = admin_client.post(
        "/admin/film/film/add/",
        _empty_film_post(
            name="Phim B",
            new_run_status=RunStatus.DONE,
            new_run_ended="20/12/2026",
        ),
    )
    assert res.status_code == 302
    film = Film.objects.get()
    url = f"/admin/film/film/{film.pk}/change/"
    assert res["Location"] == url
    run1 = WorkRun.objects.get(entry=film)
    html = admin_client.get(url).content.decode()
    assert "Các lần xem" in html
    assert "Lần 1: 20/12/2026 · Đã xem" in html
    assert f'href="/admin/vault/workrun/{run1.pk}/change/"' in html

    # Nothing filled on change page -> no second run added, leads to list as before.
    save_blank = admin_client.post(
        url, {**change_token(admin_client, url), **_empty_film_post(progress="S1E1")}
    )
    assert save_blank.status_code == 302
    assert save_blank["Location"] == "/admin/film/film/"
    assert WorkRun.objects.filter(entry=film).count() == 1

    # Add a second run on the change page -> returns to the film's own change page.
    save_open = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_film_post(
                progress="S1E1",
                new_run_status=RunStatus.IN_PROGRESS,
                new_run_started="25/12/2026",
            ),
        },
    )
    assert save_open.status_code == 302
    assert save_open["Location"] == url
    assert "Lần 2: từ 25/12/2026 · Đang xem" in admin_client.get(url).content.decode()

    # "Lưu và thêm mới" still opens a fresh add form even when a run was added.
    save_another = admin_client.post(
        "/admin/film/film/add/",
        _empty_film_post(
            name="Phim thêm mới",
            new_run_status=RunStatus.DONE,
            new_run_ended="20/12/2026",
            _addanother="Lưu và thêm mới",
        ),
    )
    assert save_another.status_code == 302
    assert save_another["Location"] == "/admin/film/film/add/"

    # Adding a film with nothing filled in new-run box leads to list as before.
    add_blank = admin_client.post("/admin/film/film/add/", _empty_film_post(name="Phim không ghi"))
    assert add_blank.status_code == 302
    assert add_blank["Location"] == "/admin/film/film/"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "error_field", "expected_message"),
    [
        (
            {"new_run_status": RunStatus.DONE, "new_run_started": "2021", "new_run_ended": "2020"},
            "new_run_ended",
            RunDatesReversed.public_message,
        ),
        (
            {"new_run_status": RunStatus.DONE, "new_run_started": "1899"},
            "new_run_started",
            InvalidRunDate.public_message,
        ),
        (
            {
                "new_run_status": RunStatus.IN_PROGRESS,
                "new_run_started": "2025",
                "new_run_ended": "2026",
            },
            "new_run_ended",
            OPEN_RUN_HAS_END_MESSAGE,
        ),
        (
            {"new_run_status": "", "new_run_ended": "2024"},
            "new_run_status",
            InvalidRun.public_message,
        ),
    ],
)
def test_film_run_errors_keep_input_and_save_nothing(
    admin_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, str],
    error_field: str,
    expected_message: str,
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 12, 25, 9, 0, tzinfo=UTC)))
    film = make_film("Phim B")
    url = f"/admin/film/film/{film.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_film_post(progress="Chưa lưu", **fields),
        },
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert expected_message in form.errors[error_field]
    for key, typed in fields.items():
        assert form[key].value() == typed
    assert form["progress"].value() == "Chưa lưu"
    film.refresh_from_db()
    assert film.progress == ""
    assert not WorkRun.objects.exists()


@pytest.mark.django_db
def test_film_second_open_run_nsfw_fieldset_and_markup_escaping(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 12, 25, 9, 0, tzinfo=UTC)))
    film = make_film("Phim CANARY-PRIVATE", nsfw=True)
    vault.add_run(
        film.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        run=RunData(RunStatus.IN_PROGRESS, started_on="2026", note="<b>đậm</b>"),
    )
    url = f"/admin/film/film/{film.pk}/change/"
    page = admin_client.get(url)
    fieldsets = list(page.context["adminform"])
    assert len(fieldsets) == 2
    first_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in fieldsets[0]
        for field in line
    ]
    last_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in fieldsets[-1]
        for field in line
    ]
    assert "nsfw" in first_fields
    assert "nsfw" not in last_fields
    assert fieldsets[-1].name == "Thêm một lần xem"
    html = page.content.decode()
    assert "<b>đậm</b>" not in html
    assert "&lt;b&gt;đậm&lt;/b&gt;" in html

    refused = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_film_post(new_run_status=RunStatus.IN_PROGRESS, new_run_started="2026"),
        },
    )
    assert refused.status_code == 200
    assert SECOND_OPEN_RUN_MESSAGE in refused.context["adminform"].form.errors["new_run_status"]
    assert WorkRun.objects.filter(entry=film).count() == 1
