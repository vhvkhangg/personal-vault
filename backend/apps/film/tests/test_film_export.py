"""A film's row in the markdown export (docs/modules/portability.md → Columns)."""

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.film import services
from apps.film.exports import COLUMNS, film_rows
from apps.film.models import FilmFormat, FilmStyle
from apps.film.tests.factories import T0, make_film
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.vault.models import Country, ProgressStatus
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_a_film_row_has_its_own_columns_and_episode_counts() -> None:
    japan = Country.objects.get(code="JP")
    film = make_film(
        "Phim hoạt hình",
        format=FilmFormat.SERIES,
        style=FilmStyle.ANIMATION,
        work=WorkData(country_id=japan.pk, status=ProgressStatus.DONE),
    )
    credits = (
        ("Đạo diễn B", CreditRole.DIRECTOR, ""), ("Diễn viên A", CreditRole.ACTOR, "Vai C"),
        ("Biên kịch D", CreditRole.SCREENWRITER, ""),
    )  # fmt: skip
    for name, role, character in credits:
        add_credit(
            film.pk, mode=PRIVATE, person_id=make_person(name).pk, role=role, character=character
        )
    services.update_film(
        film.pk, mode=PRIVATE, now=T0, changes={"adapted_from": make_fiction("Truyện E").pk}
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
        "Diễn viên A (vai Vai C)",
    )
    assert series["Người tham gia khác"] == "Biên kịch D (Biên kịch)"
    assert series["Chuyển thể từ"] == "Truyện E"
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


@pytest.mark.django_db
def test_a_row_naming_a_hidden_source_hides_it_and_is_marked_private() -> None:
    film = make_film("Phim công khai")
    hidden = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    services.update_film(film.pk, mode=PRIVATE, now=T0, changes={"adapted_from": hidden.pk})
    [public_row] = film_rows(mode=PUBLIC)
    assert dict(zip(COLUMNS, public_row.cells, strict=True))["Chuyển thể từ"] == ""
    assert public_row.private is False
    by_name = {row.cells[0]: row for row in film_rows(mode=PRIVATE)}
    assert by_name["Phim công khai"].private is True  # the row shows a PRIVATE story
