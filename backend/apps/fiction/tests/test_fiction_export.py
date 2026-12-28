"""A story's row in the markdown export (docs/modules/portability.md → Columns)."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from apps.fiction.exports import COLUMNS, fiction_rows
from apps.fiction.models import FictionFormat
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.people.models import CreditRole, PersonRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.portability.selectors import export_module
from apps.vault import services as vault
from apps.vault.models import Country, Language, NameLanguage, ProgressStatus, RunStatus, Tag
from apps.vault.services import RunData, WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_a_story_row_has_every_column() -> None:
    korea = Country.objects.get(code="KR")
    korean = Language.objects.get(code="ko")
    story = make_fiction(
        "Truyện đầy đủ",
        format=FictionFormat.COMIC,
        progress=Place(0, PlaceKind.CHAPTER, Decimal("9")),
        work=WorkData(
            country_id=korea.pk, original_language_id=korean.pk, year=2020,
            release_status="completed", status=ProgressStatus.IN_PROGRESS,
            review="Hay\nlắm",
        ),
    )  # fmt: skip
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": 120})
    for name, role in (("Tác giả A", CreditRole.AUTHOR), ("Họa sĩ B", CreditRole.ARTIST)):
        add_credit(story.pk, mode=PRIVATE, person_id=make_person(name).pk, role=role)
    vault.add_name(
        story.pk, mode=PRIVATE, text="Full story", language=NameLanguage.EN, primary=False,
        now=T0,
    )  # fmt: skip
    vault.tag_entry(story.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)
    vault.set_rating(story.pk, mode=PRIVATE, rating=8, now=T0)
    vault.set_favorite(story.pk, mode=PRIVATE, favorite=True, now=T0)
    [row] = fiction_rows(mode=PUBLIC)
    assert dict(zip(COLUMNS, row.cells, strict=True)) == {
        "Tên": "Truyện đầy đủ",
        "Tên khác": "Full story",
        "Định dạng": "Truyện tranh",
        "Quốc gia": korea.name_vi,
        "Ngôn ngữ gốc": korean.name_vi,
        "Năm": "2020",
        "Phát hành": "Hoàn thành",
        "Trạng thái": "Đang đọc",
        "Tiến độ": "Chương 9",
        "Các lần đọc": "",
        "Số chương": "120",
        "Tác giả": "Tác giả A; Họa sĩ B (Họa sĩ)",
        "Tag": "HE",
        "Điểm": "8",
        "Yêu thích": "★",
        "Nhận xét": "Hay\nlắm",  # the renderer puts it on one line
    }


@pytest.mark.django_db
def test_rows_follow_the_mode() -> None:
    make_fiction("Thường")
    make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    assert [r.cells[0] for r in fiction_rows(mode=PUBLIC)] == ["Thường"]
    assert {r.cells[0] for r in fiction_rows(mode=PRIVATE)} == {"Thường", "Riêng CANARY-PRIVATE"}


@pytest.mark.django_db
def test_an_empty_story_has_empty_cells() -> None:
    make_fiction("Trống", at=datetime(2026, 1, 1, tzinfo=UTC))
    [row] = fiction_rows(mode=PUBLIC)
    assert row.cells[1:] == ("", "Truyện chữ", *[""] * 13)


@pytest.mark.django_db
def test_story_export_formats_none_one_several_runs_and_escapes_pipe_and_newline() -> None:
    assert COLUMNS.index("Các lần đọc") == COLUMNS.index("Tiến độ") + 1
    make_fiction("A Không có")
    one = make_fiction("B Một lần")
    several = make_fiction("C Nhiều lần")
    vault.add_run(
        one.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, ended_on="2022", note="Bản | đầu\ndòng hai"),
    )
    long_note = "Ghi chú đầy đủ " + ("a" * 110)
    dec = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
    vault.add_run(
        several.pk,
        mode=PRIVATE,
        now=dec,
        run=RunData(RunStatus.IN_PROGRESS, started_on="12/12/2026"),
    )
    vault.add_run(
        several.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="2019", ended_on="05/2020", note=long_note),
    )
    by_name = {
        row.cells[0]: dict(zip(COLUMNS, row.cells, strict=True))
        for row in fiction_rows(mode=PUBLIC)
    }
    assert by_name["A Không có"]["Các lần đọc"] == ""
    assert by_name["B Một lần"]["Các lần đọc"] == "Lần 1: 2022 · Đã đọc · Bản | đầu\ndòng hai"
    assert by_name["C Nhiều lần"]["Các lần đọc"] == (
        f"Lần 1: 2019 → 05/2020 · Đã đọc · {long_note}; Lần 2: từ 12/12/2026 · Đang đọc"
    )
    rendered = export_module("fiction", mode=PUBLIC, now=T0, fetch_site=None).text
    assert r"Lần 1: 2022 · Đã đọc · Bản \| đầu dòng hai" in rendered


@pytest.mark.django_db
def test_a_row_hides_the_name_of_an_nsfw_author_only() -> None:
    story = make_fiction("Truyện thường")
    hidden = make_person("Bút danh CANARY-PRIVATE", nsfw=True)
    friend = make_person("Bạn thử", role=PersonRole.ACQUAINTANCE)
    for person in (hidden, friend):
        add_credit(story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR)
    [public_row] = fiction_rows(mode=PUBLIC)
    assert dict(zip(COLUMNS, public_row.cells, strict=True))["Tác giả"] == "Bạn thử"
    [private_row] = fiction_rows(mode=PRIVATE)
    assert dict(zip(COLUMNS, private_row.cells, strict=True))["Tác giả"] == (
        "Bút danh CANARY-PRIVATE; Bạn thử"
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("place", "expected"),
    [
        (Place(0, PlaceKind.CHAPTER, Decimal("15.5")), "Chương 15.5"),
        (Place(0, PlaceKind.EXTRA, Decimal("2")), "Ngoại truyện 2"),
        (Place(3, PlaceKind.CHAPTER, Decimal("2")), "Quyển 3, chương 2"),
        (Place(3, PlaceKind.EXTRA, Decimal("1")), "Quyển 3, ngoại truyện 1"),
    ],
)
def test_progress_exports_in_all_four_shapes(place: Place, expected: str) -> None:
    make_fiction("Truyện tiến độ", progress=place)
    [row] = fiction_rows(mode=PUBLIC)
    assert dict(zip(COLUMNS, row.cells, strict=True))["Tiến độ"] == expected
