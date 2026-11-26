"""Films and series on the Work base (docs/modules/film.md)."""

import unicodedata
from datetime import timedelta
from uuid import UUID

import pytest

from apps.film import selectors, services
from apps.film.models import Film, FilmFormat, FilmStyle
from apps.film.tests.factories import T0, make_film
from apps.vault import services as vault
from apps.vault.models import Country, NameLanguage, ProgressStatus, Tag
from apps.vault.selectors import EntryNotFound, search_module
from apps.vault.services import InvalidWorkValue, NewName, WorkData
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_create_keeps_the_film_fields() -> None:
    japan = Country.objects.get(code="JP")
    film = services.create_film(
        mode=PUBLIC,
        now=T0,
        names=[NewName("Phim tổng hợp", NameLanguage.VI)],
        format=FilmFormat.MOVIE,
        style=FilmStyle.ANIMATION,
        cast_text="  Diễn viên A, Diễn viên B ",
        work=WorkData(country_id=japan.pk, creators_text="Đạo diễn C", year=2016),
    )
    film.refresh_from_db()
    assert film.kind == Film.entry_kind()
    assert (film.format, film.style) == (FilmFormat.MOVIE, FilmStyle.ANIMATION)
    assert film.cast_text == "Diễn viên A, Diễn viên B"
    assert (film.country_id, film.creators_text, film.year) == (japan.pk, "Đạo diễn C", 2016)


@pytest.mark.django_db
def test_cast_text_is_stored_nfc() -> None:
    film = make_film(cast_text=unicodedata.normalize("NFD", "Diễn viên"))
    assert film.cast_text == unicodedata.normalize("NFC", "Diễn viên")


@pytest.mark.django_db
def test_film_values_are_checked() -> None:
    with pytest.raises(services.InvalidFilmValue):
        make_film(cast_text="x" * 501)
    film = make_film()
    with pytest.raises(services.InvalidFilmValue):
        services.update_film(film.pk, mode=PRIVATE, now=T0, changes={"style": "puppet"})


@pytest.mark.django_db
def test_the_work_rules_still_hold_for_films() -> None:
    # A film may add rules, never drop one (Template Method, vault.md → Phase 3).
    with pytest.raises(InvalidWorkValue):
        make_film(work=WorkData(year=3000))
    film = make_film()
    with pytest.raises(InvalidWorkValue):
        services.update_film(film.pk, mode=PRIVATE, now=T0, changes={"nsfw": True})
    with pytest.raises(InvalidWorkValue):
        services.create_film(
            mode=PRIVATE, now=T0, names=[], format=FilmFormat.MOVIE, style=FilmStyle.LIVE_ACTION
        )


@pytest.mark.django_db
def test_update_changes_fields() -> None:
    film = make_film()
    updated = services.update_film(
        film.pk,
        mode=PRIVATE,
        now=T0 + timedelta(days=1),
        changes={"style": FilmStyle.OTHER, "cast_text": "Ai đó", "progress": "S2E4"},
    )
    assert (updated.style, updated.cast_text, updated.progress) == (
        FilmStyle.OTHER,
        "Ai đó",
        "S2E4",
    )


@pytest.mark.django_db
def test_list_filters_and_order() -> None:
    korea = Country.objects.get(code="KR")
    movie = make_film("Lẻ", format=FilmFormat.MOVIE, at=T0)
    anime = make_film(
        "Hoạt hình",
        style=FilmStyle.ANIMATION,
        work=WorkData(country_id=korea.pk),
        at=T0 + timedelta(days=1),
    )
    watching = make_film(
        "Đang xem", work=WorkData(status=ProgressStatus.IN_PROGRESS), at=T0 + timedelta(days=2)
    )
    he = Tag.objects.get(name="HE")
    vault.tag_entry(movie.pk, he.pk, mode=PRIVATE, now=T0)

    def ids(**filters: object) -> list[UUID]:
        return [f.pk for f in selectors.list_film(mode=PRIVATE, **filters)]  # type: ignore[arg-type]

    assert ids() == [watching.pk, anime.pk, movie.pk]
    assert ids(format=FilmFormat.MOVIE) == [movie.pk]
    assert ids(style=FilmStyle.ANIMATION) == [anime.pk]
    assert ids(country_id=korea.pk) == [anime.pk]
    assert ids(status=ProgressStatus.IN_PROGRESS) == [watching.pk]
    assert ids(tag_ids=[he.pk]) == [movie.pk]


@pytest.mark.django_db
def test_a_trashed_film_cannot_be_read_or_changed() -> None:
    film = make_film()
    vault.trash_entry(film.pk, mode=PRIVATE, now=T0)
    with pytest.raises(EntryNotFound):
        selectors.get_film(film.pk, mode=PRIVATE)
    with pytest.raises(EntryNotFound):
        services.update_film(film.pk, mode=PRIVATE, now=T0, changes={"progress": "1"})


@pytest.mark.django_db
def test_search_finds_a_film_by_director_cast_and_review() -> None:
    film = make_film(
        "Phim thử",
        cast_text="Diễn viên Ánh Dương",
        work=WorkData(creators_text="Đạo diễn Minh Khải", review="Cảnh đẹp"),
    )
    for text in ("ánh dương", "minh khải", "cảnh đẹp"):
        page = search_module(text, mode=PUBLIC, module="film", tag_ids=[], limit=10)
        assert [e.pk for e in page.items] == [film.pk], text
