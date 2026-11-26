"""A film's row in the markdown export (docs/modules/portability.md → Columns)."""

import pytest

from apps.film import services
from apps.film.exports import COLUMNS, film_rows
from apps.film.models import FilmFormat, FilmStyle
from apps.film.tests.factories import T0, make_film
from apps.vault.models import Country, ProgressStatus
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_a_film_row_has_its_own_columns_and_episode_counts() -> None:
    japan = Country.objects.get(code="JP")
    film = make_film(
        "Phim hoạt hình",
        format=FilmFormat.SERIES,
        style=FilmStyle.ANIMATION,
        cast_text="Diễn viên A",
        work=WorkData(country_id=japan.pk, status=ProgressStatus.DONE, creators_text="Đạo diễn B"),
    )
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=12)
    services.mark_watched_up_to(film.pk, mode=PRIVATE, now=T0, season=1, number=8)
    make_film("Phim lẻ", format=FilmFormat.MOVIE)
    rows = {
        row.cells[0]: dict(zip(COLUMNS, row.cells, strict=True)) for row in film_rows(mode=PUBLIC)
    }
    series = rows["Phim hoạt hình"]
    assert (series["Định dạng"], series["Hình thức"]) == ("Phim bộ", "Hoạt hình")
    assert (series["Quốc gia"], series["Trạng thái"]) == (japan.name_vi, "Đã xem")
    assert (series["Tập"], series["Đạo diễn"], series["Diễn viên"]) == (
        "đã xem 8/12",
        "Đạo diễn B",
        "Diễn viên A",
    )
    assert rows["Phim lẻ"]["Tập"] == ""


@pytest.mark.django_db
def test_hidden_films_are_left_out_in_public_mode() -> None:
    make_film("Công khai")
    make_film("Riêng CANARY-PRIVATE", nsfw=True)
    assert [row.cells[0] for row in film_rows(mode=PUBLIC)] == ["Công khai"]
    assert {row.cells[0]: row.private for row in film_rows(mode=PRIVATE)} == {
        "Công khai": False,
        "Riêng CANARY-PRIVATE": True,
    }
