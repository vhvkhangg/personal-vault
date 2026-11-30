"""Stories and the Work rules they share with films (docs/modules/fiction.md, vault.md →
Phase 3)."""

from datetime import timedelta

import pytest

from apps.fiction import selectors, services
from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.vault import services as vault_services
from apps.vault.models import Country, Language, NameLanguage, ProgressStatus, ReleaseStatus, Tag
from apps.vault.selectors import EntryNotFound, ReferenceNotFound, search_module
from apps.vault.services import InvalidWorkValue, NewName, PrivateRecordNeedsPrivateMode, WorkData
from shared.ids import new_id
from shared.privacy import PrivacyMode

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
        work=WorkData(
            country_id=china.pk,
            original_language_id=chinese.pk,
            year=2009,
            release_status=ReleaseStatus.COMPLETED,
            status=ProgressStatus.IN_PROGRESS,
            progress="  Chương 15.5 ",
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
    assert (story.progress, story.chapter_count) == ("Chương 15.5", 1648)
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
        WorkData(progress="x" * 51),
    ],
)
@pytest.mark.django_db
def test_work_values_are_checked(work: WorkData) -> None:
    with pytest.raises(InvalidWorkValue):
        make_fiction(work=work)
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_unknown_reference_ids_are_not_found() -> None:
    with pytest.raises(ReferenceNotFound):
        make_fiction(work=WorkData(country_id=new_id()))
    with pytest.raises(ReferenceNotFound):
        make_fiction(work=WorkData(original_language_id=new_id()))


@pytest.mark.django_db
def test_a_negative_chapter_count_is_refused() -> None:
    with pytest.raises(services.InvalidFictionValue):
        services.create_fiction(
            mode=PRIVATE, now=T0, names=[NewName("Truyện", NameLanguage.VI)],
            format=FictionFormat.TEXT, chapter_count=-1,
        )  # fmt: skip


@pytest.mark.django_db
def test_public_mode_cannot_add_a_private_story() -> None:
    with pytest.raises(PrivateRecordNeedsPrivateMode):
        services.create_fiction(
            mode=PUBLIC, now=T0, names=[NewName("Truyện CANARY-PRIVATE", NameLanguage.VI)],
            format=FictionFormat.TEXT, nsfw=True,
        )  # fmt: skip
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_update_changes_fields_and_stamps_the_entry() -> None:
    story = make_fiction()
    rev = story.rev
    updated = services.update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0 + timedelta(days=1),
        changes={"status": ProgressStatus.DONE, "progress": "Hết", "format": FictionFormat.COMIC},
    )
    assert (updated.status, updated.progress, updated.format) == (
        ProgressStatus.DONE,
        "Hết",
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
        services.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": "1"})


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
