"""Chapters, volumes, progress and next-chapter rules (docs/modules/work-parts.md)."""

from __future__ import annotations

import unicodedata
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from apps.fiction import selectors, services
from apps.fiction.models import (
    CHAPTER_NOTE_NEEDS_MARK_MESSAGE,
    CHAPTER_NUMBER_MESSAGE,
    CHAPTERS_MAX,
    DUPLICATE_CHAPTER_MESSAGE,
    VOLUME_MESSAGE,
    Chapter,
    ChapterKind,
    Fiction,
    FictionFormat,
)
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault import services as vault
from apps.vault.models import (
    PART_TITLE_MESSAGE,
    NameLanguage,
    ProgressStatus,
    RunStatus,
    SyncChange,
)
from apps.vault.selectors import VaultError, search_module
from apps.vault.services import NewName, RunData, WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def ch(number: str | int, *, volume: int = 0) -> Place:
    return Place(volume, PlaceKind.CHAPTER, Decimal(str(number)))


def ex(number: str | int, *, volume: int = 0) -> Place:
    return Place(volume, PlaceKind.EXTRA, Decimal(str(number)))


# --- chapter list ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_chapter_choices_count_only_rows_only_and_both_without_doubles() -> None:
    # Count only
    counted = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Chỉ có số chương", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=3,
    )
    assert selectors.chapter_choices(counted.pk, mode=PRIVATE) == [ch(1), ch(2), ch(3)]

    # Rows only
    rows_only = make_fiction("Chỉ có dòng")
    services.add_chapter(rows_only.pk, mode=PRIVATE, number=Decimal("12"))
    services.add_chapter(rows_only.pk, mode=PRIVATE, number=Decimal("0"))
    services.add_chapter(rows_only.pk, mode=PRIVATE, kind=ChapterKind.EXTRA, number=Decimal("1"))
    assert selectors.chapter_choices(rows_only.pk, mode=PRIVATE) == [ch(0), ch(12), ex(1)]

    # Both without doubles, 0 first, 15.5 between 15 and 16, row past count, extra last
    both = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Cả hai", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=16,
    )
    services.add_chapter(both.pk, mode=PRIVATE, number=Decimal("12"), title="Trùng trong 16")
    services.add_chapter(both.pk, mode=PRIVATE, number=Decimal("15.5"))
    services.add_chapter(both.pk, mode=PRIVATE, number=Decimal("0"))
    services.add_chapter(both.pk, mode=PRIVATE, number=Decimal("20"))
    services.add_chapter(both.pk, mode=PRIVATE, kind=ChapterKind.EXTRA, number=Decimal("1"))
    choices = selectors.chapter_choices(both.pk, mode=PRIVATE)
    assert choices.count(ch(12)) == 1
    assert choices[0] == ch(0)
    assert choices[choices.index(ch(15)) : choices.index(ch(16)) + 1] == [
        ch(15),
        ch("15.5"),
        ch(16),
    ]
    assert choices[-2:] == [ch(20), ex(1)]


@pytest.mark.django_db
def test_chapter_choices_with_volumes_side_stories_and_volume_of_zero() -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Chia quyển", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="2, 0, 2",
    )
    services.add_chapter(
        story.pk, mode=PRIVATE, volume=1, kind=ChapterKind.EXTRA, number=Decimal("1")
    )
    services.add_chapter(story.pk, mode=PRIVATE, volume=2, number=Decimal("1.5"))
    services.add_chapter(
        story.pk, mode=PRIVATE, volume=None, kind=ChapterKind.EXTRA, number=Decimal("1")
    )
    services.add_chapter(
        story.pk, mode=PRIVATE, volume=3, kind=ChapterKind.EXTRA, number=Decimal("1")
    )

    assert selectors.chapter_choices(story.pk, mode=PRIVATE) == [
        ch(1, volume=1),
        ch(2, volume=1),
        ex(1, volume=1),
        ch("1.5", volume=2),
        ch(1, volume=3),
        ch(2, volume=3),
        ex(1, volume=3),
        ex(1, volume=0),
    ]

    three_vols = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Ba quyển", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="12, 10, 15",
    )
    listed = selectors.chapter_choices(three_vols.pk, mode=PRIVATE)
    assert len(listed) == 37
    assert (listed[0], listed[11], listed[12], listed[-1]) == (
        ch(1, volume=1),
        ch(12, volume=1),
        ch(1, volume=2),
        ch(15, volume=3),
    )


# --- volumes --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_volumes_set_chapter_count_refuse_count_alone_accept_same_and_keep_when_emptied() -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Truyện quyển", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="12, 10, 15",
    )
    assert (story.volume_chapters, story.chapter_count) == ("12, 10, 15", 37)

    # Create with both matching accepted; mismatched refused.
    matched = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Khớp cả hai", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="12, 10, 15",
        chapter_count=37,
    )
    assert (matched.volume_chapters, matched.chapter_count) == ("12, 10, 15", 37)

    with pytest.raises(services.ChapterCountManagedByVolumes) as err:
        services.create_fiction(
            mode=PRIVATE,
            now=T0,
            names=[NewName("Lệch cả hai", NameLanguage.VI)],
            format=FictionFormat.TEXT,
            volume_chapters="12, 10, 15",
            chapter_count=50,
        )
    assert err.value.public_message == "Truyện đang chia quyển: sửa ở ô Số chương từng quyển."

    # Changing chapter_count alone refused; same count accepted (no-op).
    rev = story.rev
    with pytest.raises(services.ChapterCountManagedByVolumes):
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": 40})
    with pytest.raises(services.ChapterCountManagedByVolumes):
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": None})
    same = services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": 37})
    assert same.rev == rev

    # Updating volume_chapters updates chapter_count.
    updated = services.update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0 + timedelta(minutes=1),
        changes={"volume_chapters": "12, 10, 15, 8"},
    )
    assert (updated.volume_chapters, updated.chapter_count) == ("12, 10, 15, 8", 45)

    # Emptying volume_chapters keeps chapter_count.
    emptied = services.update_fiction(
        story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=2), changes={"volume_chapters": ""}
    )
    assert (emptied.volume_chapters, emptied.chapter_count) == ("", 45)


@pytest.mark.parametrize(
    "bad",
    [
        ", ".join(["1"] * 501),  # 501 volumes
        "10000, 10001",  # total over 20 000
        "20001",
        "abc",
        "12, -1",
        "12, , 10",
        "12,",
        "12 10",
        "12.5",
        "9" * 5000,
        ("0" * 5000) + "1",
        None,
    ],
)
@pytest.mark.django_db
def test_bad_volume_chapters_are_refused(bad: object) -> None:
    story = make_fiction("Truyện thử")
    with pytest.raises(services.InvalidVolumeChapters) as err:
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"volume_chapters": bad})
    assert err.value.public_message == (
        "Số chương từng quyển ghi như 12, 10, 15; tối đa 500 quyển và 20.000 chương."
    )


# --- progress and next_chapter --------------------------------------------------------------


@pytest.mark.django_db
def test_progress_survives_count_lowering_and_row_removal_and_leaves_work_fields_untouched() -> (
    None
):
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Truyện tiến độ", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=20,
        progress=ch("15.5"),
        work=WorkData(status=ProgressStatus.ON_HOLD),
    )
    vault.set_rating(story.pk, mode=PRIVATE, rating=8, now=T0)
    run = vault.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.IN_PROGRESS, started_on="2026")
    )
    row = services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("15.5"))

    # Removing the row and lowering the count leave progress intact.
    services.remove_chapter(row.pk, mode=PRIVATE)
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": 10})
    story.refresh_from_db()
    assert story.progress_place == ch("15.5")

    # Advancing progress leaves status, runs and rating untouched.
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": 20})
    moved = services.next_chapter(story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))
    assert moved.progress_place == ch(16)
    run.refresh_from_db()
    assert (moved.status, moved.rating, run.status) == (
        ProgressStatus.ON_HOLD,
        8,
        RunStatus.IN_PROGRESS,
    )

    # DB enforces progress_kind and progress_number both or none.
    with pytest.raises(IntegrityError), transaction.atomic():
        Fiction.objects.filter(pk=story.pk).update(progress_kind="", progress_number=Decimal("5"))
    with pytest.raises(IntegrityError), transaction.atomic():
        Fiction.objects.filter(pk=story.pk).update(progress_kind="chapter", progress_number=None)


@pytest.mark.django_db
def test_next_chapter_known_list_volumes_extras_missing_place_and_end() -> None:
    # Known count with 15.5 and side story
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Biết số chương", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=16,
    )
    services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("15.5"))
    services.add_chapter(story.pk, mode=PRIVATE, kind=ChapterKind.EXTRA, number=Decimal("1"))

    # Nothing chosen -> Chương 1
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch(1)
    # Inside -> 15 -> 15.5 -> 16 -> Ngoại truyện 1 -> refused
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": ch(15)})
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch("15.5")
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch(16)
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ex(1)
    with pytest.raises(services.AtLastChapter) as err:
        services.next_chapter(story.pk, mode=PRIVATE, now=T0)
    assert err.value.public_message == (
        "Đang ở chương cuối trong danh sách. Truyện ra thêm thì sửa số chương rồi bấm lại."
    )

    # Current place not in list: between 10 and 11 -> 11; past end -> refused
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": ch("10.5")})
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch(11)
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": ex(5)})
    with pytest.raises(services.AtLastChapter):
        services.next_chapter(story.pk, mode=PRIVATE, now=T0)

    # Across volumes
    vol_story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Qua quyển", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="2, 2",
        progress=ch(2, volume=1),
    )
    assert services.next_chapter(vol_story.pk, mode=PRIVATE, now=T0).progress_place == ch(
        1, volume=2
    )


@pytest.mark.django_db
def test_next_chapter_when_count_unknown_and_with_volume_of_zero() -> None:
    # Count unknown
    story = make_fiction("Chưa biết số chương")
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch(1)

    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": ch(15)})
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch(16)

    # With a row for 15.5: 15 -> 15.5 -> 16
    services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("15.5"))
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": ch(15)})
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch("15.5")
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ch(16)

    # Typed side story without a row -> next whole side story
    services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": ex(2)})
    assert services.next_chapter(story.pk, mode=PRIVATE, now=T0).progress_place == ex(3)

    # A volume of 0: 1,12 -> 2,1 -> 2,1.5 (row) -> 2,2
    vol0 = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Quyển chưa rõ", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="2, 0, 2",
        progress=ch(2, volume=1),
    )
    services.add_chapter(vol0.pk, mode=PRIVATE, volume=2, number=Decimal("1.5"))
    assert services.next_chapter(vol0.pk, mode=PRIVATE, now=T0).progress_place == ch(1, volume=2)
    assert services.next_chapter(vol0.pk, mode=PRIVATE, now=T0).progress_place == ch(
        "1.5", volume=2
    )
    assert services.next_chapter(vol0.pk, mode=PRIVATE, now=T0).progress_place == ch(2, volume=2)

    # Volumes with any 0 and a typed volumeless side story (no row) -> advances to Ngoại truyện 3.
    for vols in ("0, 0", "12, 0"):
        story_vol0 = services.create_fiction(
            mode=PRIVATE,
            now=T0,
            names=[NewName(f"Quyển 0 ({vols})", NameLanguage.VI)],
            format=FictionFormat.TEXT,
            volume_chapters=vols,
            progress=ex(2),
        )
        assert services.next_chapter(story_vol0.pk, mode=PRIVATE, now=T0).progress_place == ex(3)

    # When every volume count is known, a typed volumeless side story past the end is refused.
    known_vols = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Đủ quyển", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        volume_chapters="12, 10",
        progress=ex(2),
    )
    with pytest.raises(services.AtLastChapter):
        services.next_chapter(known_vols.pk, mode=PRIVATE, now=T0)


# --- chapters CRUD, mark/note rules, search, story rev untouched ----------------------------


@pytest.mark.django_db
def test_chapter_crud_rules_validation_and_story_rev_untouched() -> None:
    story = make_fiction("Truyện có chương")
    story_rev = story.rev

    # Add with NFD title/note/summary; writing a note sets marked=True automatically.
    c12 = services.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("12.00"),
        title=unicodedata.normalize("NFD", "  Đại chiến Hắc Phong  "),
        note=unicodedata.normalize("NFD", "  Cảnh đấu kiếm trong mưa  "),
        summary=unicodedata.normalize("NFD", "  Hai bên giao đấu  "),
    )
    assert (c12.volume, c12.kind, c12.number, c12.marked) == (
        0,
        ChapterKind.CHAPTER,
        Decimal("12"),
        True,
    )
    assert c12.title == unicodedata.normalize("NFC", "Đại chiến Hắc Phong")
    assert c12.note == unicodedata.normalize("NFC", "Cảnh đấu kiếm trong mưa")
    assert c12.summary == unicodedata.normalize("NFC", "Hai bên giao đấu")
    story.refresh_from_db()
    assert story.rev == story_rev

    # Duplicate on add refused with exact text.
    with pytest.raises(services.DuplicateChapter) as dup_add:
        services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("12"))
    assert dup_add.value.public_message == DUPLICATE_CHAPTER_MESSAGE

    # Mark off while a note stands refused; emptying note with mark off accepted.
    with pytest.raises(services.ChapterNoteNeedsMark) as mark_err:
        services.update_chapter(c12.pk, mode=PRIVATE, changes={"marked": False})
    assert mark_err.value.public_message == CHAPTER_NOTE_NEEDS_MARK_MESSAGE
    updated = services.update_chapter(c12.pk, mode=PRIVATE, changes={"marked": False, "note": ""})
    assert (updated.marked, updated.note) == (False, "")

    # Change every field including volume, kind and number.
    c13 = services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("13"))
    with pytest.raises(services.DuplicateChapter) as dup_edit:
        services.update_chapter(c13.pk, mode=PRIVATE, changes={"number": Decimal("12")})
    assert dup_edit.value.public_message == DUPLICATE_CHAPTER_MESSAGE

    edited = services.update_chapter(
        c13.pk,
        mode=PRIVATE,
        changes={
            "volume": 2,
            "kind": ChapterKind.EXTRA,
            "number": Decimal("1.50"),
            "title": "Ngoại truyện mùa thu",
            "note": "Đoạn cuối cảm động",
            "summary": "Tóm tắt mới",
        },
    )
    assert (edited.volume, edited.kind, edited.number, edited.marked) == (
        2,
        ChapterKind.EXTRA,
        Decimal("1.5"),
        True,
    )

    # No-op writes nothing (same rev, no new SyncChange).
    rev_before = edited.rev
    outbox_before = SyncChange.objects.filter(entity_id=edited.pk).count()
    same = services.update_chapter(
        edited.pk, mode=PRIVATE, changes={"title": "  Ngoại truyện mùa thu  "}
    )
    assert same.rev == rev_before
    assert SyncChange.objects.filter(entity_id=edited.pk).count() == outbox_before

    # 201 chars title refused.
    with pytest.raises(vault.PartTitleTooLong) as title_err:
        services.update_chapter(edited.pk, mode=PRIVATE, changes={"title": "a" * 201})
    assert title_err.value.public_message == PART_TITLE_MESSAGE

    # Null for each non-nullable field refused.
    for field in ("kind", "number", "title", "marked", "note", "summary"):
        with pytest.raises(VaultError):
            services.update_chapter(edited.pk, mode=PRIVATE, changes={field: None})

    # Bad volume and chapter number refused with exact messages.
    for bad_vol in (0, -1, 501):
        with pytest.raises(services.InvalidVolume) as vol_err:
            services.update_chapter(edited.pk, mode=PRIVATE, changes={"volume": bad_vol})
        assert vol_err.value.public_message == VOLUME_MESSAGE
    for bad_num in (Decimal("-1"), Decimal("1.234"), Decimal("100000")):
        with pytest.raises(services.InvalidChapterNumber) as num_err:
            services.update_chapter(edited.pk, mode=PRIVATE, changes={"number": bad_num})
        assert num_err.value.public_message == CHAPTER_NUMBER_MESSAGE

    # Removing a chapter leaves story rev untouched.
    services.remove_chapter(c12.pk, mode=PRIVATE)
    assert not Chapter.objects.filter(pk=c12.pk).exists()
    story.refresh_from_db()
    assert story.rev == story_rev


@pytest.mark.django_db
def test_search_indexes_chapter_title_note_and_summary_on_write_edit_and_delete() -> None:
    story = make_fiction("Truyện tìm kiếm")
    chapter = services.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("5"),
        title="Ngọn núi tuyết",
        note="Màn sương bình minh",
        summary="Cuộc gặp bên suối",
    )

    def found(word: str) -> list[object]:
        return [
            e.pk
            for e in search_module(word, mode=PUBLIC, module="fiction", tag_ids=[], limit=10).items
        ]

    assert found("núi tuyết") == [story.pk]
    assert found("sương bình minh") == [story.pk]
    assert found("bên suối") == [story.pk]

    services.update_chapter(
        chapter.pk, mode=PRIVATE, changes={"title": "Đồi hoa", "note": "", "summary": "Hết chương"}
    )
    assert found("núi tuyết") == []
    assert found("sương bình minh") == []
    assert found("bên suối") == []
    assert found("đồi hoa") == [story.pk]
    assert found("hết chương") == [story.pk]

    services.remove_chapter(chapter.pk, mode=PRIVATE)
    assert found("đồi hoa") == []
    assert found("hết chương") == []


@pytest.mark.django_db
def test_chapter_count_limit_is_20000() -> None:
    assert CHAPTERS_MAX == 20_000
    with pytest.raises(services.InvalidChapterCount) as err:
        services.create_fiction(
            mode=PRIVATE,
            now=T0,
            names=[NewName("Quá giới hạn", NameLanguage.VI)],
            format=FictionFormat.TEXT,
            chapter_count=20_001,
        )
    assert err.value.public_message == "Số chương từ 0 đến 20.000."


@pytest.mark.django_db
def test_chapter_normalises_crlf_cr_in_note_and_summary_and_collapses_title_whitespace() -> None:
    story = make_fiction("Truyện chuẩn hóa")
    chapter = services.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="  Dòng một\r\nDòng hai\t\tba   bốn  ",
        note="  Dòng 1\r\nDòng 2\rDòng 3  ",
        summary="  Tóm tắt 1\r\nTóm tắt 2\rTóm tắt 3  ",
    )
    assert chapter.title == "Dòng một Dòng hai ba bốn"
    assert chapter.note == "Dòng 1\nDòng 2\nDòng 3"
    assert chapter.summary == "Tóm tắt 1\nTóm tắt 2\nTóm tắt 3"

    # Whitespace collapse happens before the 200-character limit.
    collapsed_200 = ("a" * 198) + "   \n\t  b"
    updated = services.update_chapter(
        chapter.pk,
        mode=PRIVATE,
        changes={"title": collapsed_200, "note": "a\r\nb", "summary": "x\ry"},
    )
    assert updated.title == ("a" * 198) + " b"
    assert len(updated.title) == 200
    assert (updated.note, updated.summary) == ("a\nb", "x\ny")

    with pytest.raises(vault.PartTitleTooLong):
        services.update_chapter(
            chapter.pk, mode=PRIVATE, changes={"title": ("a" * 199) + " \n\t b"}
        )
