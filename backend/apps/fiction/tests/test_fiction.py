"""Stories and the Work rules they share with films (docs/modules/fiction.md, vault.md →
Phase 3)."""

from datetime import timedelta
from decimal import Decimal

import pytest

from apps.fiction import selectors, services
from apps.fiction.models import PROGRESS_MESSAGE, Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.vault import services as vault_services
from apps.vault.models import (
    Country,
    Language,
    NameLanguage,
    ProgressStatus,
    ReleaseStatus,
    SyncChange,
    Tag,
)
from apps.vault.selectors import EntryNotFound, ReferenceNotFound, search_module
from apps.vault.services import InvalidWorkValue, NewName, NsfwNeedsPin, WorkData
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_create_keeps_every_field_and_the_names() -> None:
    china = Country.objects.get(code="CN")
    chinese = Language.objects.get(code="zh")
    story = services.create_fiction(
        mode=PUBLIC,
        now=T0,
        names=[
            NewName("Đấu Phá Thương Khung", NameLanguage.VI),
            NewName("斗破苍穹", NameLanguage.ZH),
        ],
        format=FictionFormat.TEXT,
        chapter_count=1648,
        progress=Place(0, PlaceKind.CHAPTER, Decimal("15.5")),
        work=WorkData(
            country_id=china.pk,
            original_language_id=chinese.pk,
            year=2009,
            release_status=ReleaseStatus.COMPLETED,
            status=ProgressStatus.IN_PROGRESS,
            review="Hay ở đoạn đầu.",
        ),
    )
    story.refresh_from_db()
    assert story.kind == Fiction.entry_kind()
    assert (story.country_id, story.original_language_id, story.year) == (
        china.pk,
        chinese.pk,
        2009,
    )
    assert (story.release_status, story.status) == (
        ReleaseStatus.COMPLETED,
        ProgressStatus.IN_PROGRESS,
    )
    assert (story.progress_place, story.chapter_count) == (
        Place(0, PlaceKind.CHAPTER, Decimal("15.5")),
        1648,
    )
    assert [(n.text, n.is_primary) for n in story.names.order_by("-is_primary", "id")] == [
        ("Đấu Phá Thương Khung", True),
        ("斗破苍穹", False),
    ]


@pytest.mark.django_db
def test_a_story_needs_a_name() -> None:
    with pytest.raises(InvalidWorkValue):
        services.create_fiction(mode=PRIVATE, now=T0, names=[], format=FictionFormat.TEXT)
    assert not Fiction.objects.exists()


@pytest.mark.parametrize(
    "work",
    [
        WorkData(year=999),
        WorkData(year=2101),
    ],
)
@pytest.mark.django_db
def test_work_values_are_checked(work: WorkData) -> None:
    with pytest.raises(InvalidWorkValue) as raised:
        make_fiction(work=work)
    assert raised.value.public_message == (
        "Tác phẩm cần có tên; năm (nếu có) từ 1000 đến 2100; trạng thái phải có trong danh sách."
    )
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_progress_stamps_only_when_changed_and_refuses_non_place() -> None:
    p15 = Place(0, PlaceKind.CHAPTER, Decimal("15.50"))
    story = make_fiction(progress=p15)
    story.refresh_from_db()
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("15.5"))

    outbox = SyncChange.objects.filter(entity_id=story.pk)
    count_before, rev_before = outbox.count(), story.rev
    p20 = Place(0, PlaceKind.CHAPTER, Decimal("20"))
    updated = services.update_fiction(
        story.pk, mode=PRIVATE, now=T0 + timedelta(hours=1), changes={"progress": p20}
    )
    assert updated.progress_place == p20
    assert updated.rev != rev_before
    assert outbox.count() == count_before + 1

    # Resending the same value writes nothing.
    rev_after, count_after = updated.rev, outbox.count()
    same = services.update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0 + timedelta(hours=2),
        changes={"progress": Place(0, PlaceKind.CHAPTER, Decimal("20.00"))},
    )
    assert (same.rev, outbox.count()) == (rev_after, count_after)

    # Non-Place value refused on create and update with the exact message.
    with pytest.raises(services.InvalidProgress) as create_err:
        make_fiction(progress="Chương 1")  # type: ignore[arg-type]
    assert create_err.value.public_message == PROGRESS_MESSAGE
    assert Fiction.objects.count() == 1

    with pytest.raises(services.InvalidProgress) as update_err:
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": "Chương 1"})
    assert update_err.value.public_message == PROGRESS_MESSAGE
    story.refresh_from_db()
    assert (story.progress_place, story.rev, outbox.count()) == (p20, rev_after, count_after)

    # Clearing with None clears all three columns.
    cleared = services.update_fiction(
        story.pk, mode=PRIVATE, now=T0 + timedelta(hours=3), changes={"progress": None}
    )
    assert (
        cleared.progress_place,
        cleared.progress_volume,
        cleared.progress_kind,
        cleared.progress_number,
    ) == (None, 0, "", None)


@pytest.mark.django_db
def test_unknown_reference_ids_are_not_found() -> None:
    with pytest.raises(ReferenceNotFound):
        make_fiction(work=WorkData(country_id=new_id()))
    with pytest.raises(ReferenceNotFound):
        make_fiction(work=WorkData(original_language_id=new_id()))


@pytest.mark.django_db
def test_a_format_outside_the_list_is_refused_with_its_message() -> None:
    with pytest.raises(services.InvalidFictionValue) as raised:
        services.create_fiction(
            mode=PRIVATE,
            now=T0,
            names=[NewName("Truyện", NameLanguage.VI)],
            format="manga",  # type: ignore[arg-type]
        )
    assert raised.value.public_message == "Định dạng truyện không có trong danh sách."
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_a_negative_chapter_count_is_refused() -> None:
    with pytest.raises(services.InvalidFictionValue):
        services.create_fiction(
            mode=PRIVATE, now=T0, names=[NewName("Truyện", NameLanguage.VI)],
            format=FictionFormat.TEXT, chapter_count=-1,
        )  # fmt: skip


@pytest.mark.django_db
def test_public_mode_cannot_add_an_nsfw_story() -> None:
    with pytest.raises(NsfwNeedsPin):
        services.create_fiction(
            mode=PUBLIC, now=T0, names=[NewName("Truyện CANARY-PRIVATE", NameLanguage.VI)],
            format=FictionFormat.TEXT, nsfw=True,
        )  # fmt: skip
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_update_changes_fields_and_stamps_the_entry() -> None:
    story = make_fiction()
    rev = story.rev
    end_place = Place(0, PlaceKind.CHAPTER, Decimal("120"))
    updated = services.update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0 + timedelta(days=1),
        changes={
            "status": ProgressStatus.DONE,
            "progress": end_place,
            "format": FictionFormat.COMIC,
        },
    )
    assert (updated.status, updated.progress_place, updated.format) == (
        ProgressStatus.DONE,
        end_place,
        FictionFormat.COMIC,
    )
    assert updated.rev != rev
    assert updated.updated_at == T0 + timedelta(days=1)


@pytest.mark.django_db
def test_update_checks_like_create() -> None:
    story = make_fiction()
    with pytest.raises(InvalidWorkValue):
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"year": 3000})
    with pytest.raises(InvalidWorkValue):
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"kind": "x"})
    with pytest.raises(services.InvalidFictionValue):
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"chapter_count": -5})


@pytest.mark.django_db
def test_a_trashed_story_cannot_be_read_or_changed() -> None:
    story = make_fiction()
    vault_services.trash_entry(story.pk, mode=PRIVATE, now=T0)
    with pytest.raises(EntryNotFound):
        selectors.get_fiction(story.pk, mode=PRIVATE)
    with pytest.raises(EntryNotFound):
        services.update_fiction(
            story.pk,
            mode=PRIVATE,
            now=T0,
            changes={"progress": Place(0, PlaceKind.CHAPTER, Decimal("1"))},
        )


@pytest.mark.django_db
def test_list_filters_and_order() -> None:
    korea = Country.objects.get(code="KR")
    old = make_fiction("Cũ", at=T0)
    comic = make_fiction(
        "Tranh",
        format=FictionFormat.COMIC,
        work=WorkData(country_id=korea.pk),
        at=T0 + timedelta(1),
    )
    reading = make_fiction(
        "Đang đọc", work=WorkData(status=ProgressStatus.IN_PROGRESS), at=T0 + timedelta(2)
    )
    he = Tag.objects.get(name="HE")
    vault_services.tag_entry(old.pk, he.pk, mode=PRIVATE, now=T0)

    def ids(**filters: object) -> list[object]:
        return [s.pk for s in selectors.list_fiction(mode=PRIVATE, **filters)]  # type: ignore[arg-type]

    assert ids() == [reading.pk, comic.pk, old.pk]  # newest first
    assert ids(format=FictionFormat.COMIC) == [comic.pk]
    assert ids(country_id=korea.pk) == [comic.pk]
    assert ids(status=ProgressStatus.IN_PROGRESS) == [reading.pk]
    assert ids(tag_ids=[he.pk]) == [old.pk]


@pytest.mark.django_db
def test_search_finds_a_story_by_review_and_its_author_as_a_person() -> None:
    story = make_fiction("Truyện thử", work=WorkData(review="Ngược tâm"))
    writer = make_person("Mặc Hương Đồng Khứu")
    add_credit(story.pk, mode=PRIVATE, person_id=writer.pk, role=CreditRole.AUTHOR)
    for text in ("ngược tâm", "truyện thử"):
        page = search_module(text, mode=PUBLIC, module="fiction", tag_ids=[], limit=10)
        assert [e.pk for e in page.items] == [story.pk], text
    # A credit is a link, not the story's text: the name finds the person (owner,
    # 2026-11-30), so a hidden author's name never rides on a PUBLIC story.
    assert (
        search_module("mặc hương", mode=PUBLIC, module="fiction", tag_ids=[], limit=10).items == []
    )
    people = search_module("mặc hương", mode=PUBLIC, module="people", tag_ids=[], limit=10)
    assert [e.pk for e in people.items] == [writer.pk]
