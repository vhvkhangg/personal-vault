"""A story's row in the markdown export (docs/modules/portability.md → Columns)."""

from datetime import UTC, datetime

import pytest

from apps.fiction.exports import COLUMNS, fiction_rows
from apps.fiction.models import FictionFormat
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.people.models import CreditRole, PersonRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.vault import services as vault
from apps.vault.models import Country, Language, NameLanguage, ProgressStatus, Tag
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_a_story_row_has_every_column() -> None:
    korea = Country.objects.get(code="KR")
    korean = Language.objects.get(code="ko")
    story = make_fiction(
        "Truyện đầy đủ",
        format=FictionFormat.COMIC,
        work=WorkData(
            country_id=korea.pk, original_language_id=korean.pk, year=2020,
            release_status="completed", status=ProgressStatus.IN_PROGRESS, progress="Chương 9",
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
        "Số chương": "120",
        "Tác giả": "Tác giả A; Họa sĩ B (Họa sĩ)",
        "Tag": "HE",
        "Điểm": "8",
        "Yêu thích": "★",
        "Nhận xét": "Hay\nlắm",  # the renderer puts it on one line
    }
    assert row.private is False


@pytest.mark.django_db
def test_rows_follow_the_mode_and_mark_private_ones() -> None:
    make_fiction("Công khai")
    make_fiction("Riêng CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    assert [r.cells[0] for r in fiction_rows(mode=PUBLIC)] == ["Công khai"]
    marks = {r.cells[0]: r.private for r in fiction_rows(mode=PRIVATE)}
    assert marks == {"Công khai": False, "Riêng CANARY-PRIVATE": True}


@pytest.mark.django_db
def test_an_empty_story_has_empty_cells() -> None:
    make_fiction("Trống", at=datetime(2026, 1, 1, tzinfo=UTC))
    [row] = fiction_rows(mode=PUBLIC)
    assert row.cells[1:] == ("", "Truyện chữ", *[""] * 12)


@pytest.mark.django_db
def test_a_row_naming_a_hidden_author_hides_the_name_and_is_marked_private() -> None:
    story = make_fiction("Truyện công khai")
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    add_credit(story.pk, mode=PRIVATE, person_id=friend.pk, role=CreditRole.AUTHOR)
    [public_row] = fiction_rows(mode=PUBLIC)
    assert dict(zip(COLUMNS, public_row.cells, strict=True))["Tác giả"] == ""
    [private_row] = fiction_rows(mode=PRIVATE)
    assert dict(zip(COLUMNS, private_row.cells, strict=True))["Tác giả"] == "Bạn CANARY-PRIVATE"
    assert private_row.private is True  # the row shows a PRIVATE person
