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
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_a_film_row_has_its_own_columns_and_episode_counts() -> None:
    assert COLUMNS == (
        "Tên",
        "Tên khác",
        "Định dạng",
        "Hình thức",
        "Quốc gia",
        "Ngôn ngữ gốc",
        "Năm",
        "Phát hành",
        "Trạng thái",
        "Số tập",
        "Đạo diễn",
        "Diễn viên",
        "Người tham gia khác",
        "Chuyển thể từ",
        "Tag",
        "Điểm",
        "Yêu thích",
        "Nhận xét",
    )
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
    make_film("Phim lẻ", format=FilmFormat.MOVIE)
    rows = {
        row.cells[0]: dict(zip(COLUMNS, row.cells, strict=True)) for row in film_rows(mode=PUBLIC)
    }
    series = rows["Phim hoạt hình"]
    assert (series["Định dạng"], series["Hình thức"]) == ("Phim bộ", "Hoạt hình")
    assert (series["Quốc gia"], series["Trạng thái"]) == (japan.name_vi, "Đã xem")
    assert (series["Số tập"], series["Đạo diễn"], series["Diễn viên"]) == (
        "12",
        "Đạo diễn B",
        "Diễn viên A (vai Vai C)",
    )
    assert series["Người tham gia khác"] == "Biên kịch D (Biên kịch)"
    assert series["Chuyển thể từ"] == "Truyện E"
    assert rows["Phim lẻ"]["Số tập"] == ""


@pytest.mark.django_db
def test_hidden_films_are_left_out_in_public_mode() -> None:
    make_film("Thường")
    make_film("Riêng CANARY-PRIVATE", nsfw=True)
    assert [row.cells[0] for row in film_rows(mode=PUBLIC)] == ["Thường"]
    assert {row.cells[0] for row in film_rows(mode=PRIVATE)} == {"Thường", "Riêng CANARY-PRIVATE"}


@pytest.mark.django_db
def test_a_row_hides_the_name_of_an_nsfw_source() -> None:
    film = make_film("Phim thường")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    services.update_film(film.pk, mode=PRIVATE, now=T0, changes={"adapted_from": hidden.pk})
    [public_row] = film_rows(mode=PUBLIC)
    assert dict(zip(COLUMNS, public_row.cells, strict=True))["Chuyển thể từ"] == ""
    [private_row] = film_rows(mode=PRIVATE)
    assert dict(zip(COLUMNS, private_row.cells, strict=True))["Chuyển thể từ"] == (
        "Truyện CANARY-PRIVATE"
    )
