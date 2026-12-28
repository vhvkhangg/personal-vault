"""The rules every work keeps (docs/modules/vault.md → Phase 3 — Work).

Tested through `Fiction`, the first work; film reuses the same functions, so these
tests guard both (Template Method: a module adds rules, never drops one).
"""

import unicodedata
from collections.abc import Callable
from dataclasses import fields
from datetime import timedelta
from decimal import Decimal

import pytest

from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.services import update_film
from apps.film.tests.factories import make_film
from apps.vault.models import Country, Entry, Language, NameLanguage, SyncChange
from apps.vault.selectors import ReferenceNotFound, search_global
from apps.vault.services import (
    WORK_FIELDS,
    InvalidWorkValue,
    NewName,
    NsfwNeedsPin,
    WorkData,
    create_work,
    update_work,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def update(story: Fiction, **changes: object) -> Fiction:
    return update_work(Fiction, story.pk, mode=PRIVATE, now=T0, changes=changes, own_fields=())


def test_work_data_has_no_progress() -> None:
    assert "progress" not in {f.name for f in fields(WorkData)}
    assert "progress" not in WORK_FIELDS
    with pytest.raises(TypeError):
        WorkData(progress="Chương 1")  # type: ignore[call-arg]  # deliberate unknown kwarg


@pytest.mark.django_db
def test_texts_are_stored_nfc_and_trimmed() -> None:
    decomposed = unicodedata.normalize("NFD", "  Hay lắm  ")
    story = make_fiction(work=WorkData(review=decomposed))
    story.refresh_from_db()
    assert story.review == unicodedata.normalize("NFC", "Hay lắm")


@pytest.mark.parametrize("key", ["status", "release_status"])
@pytest.mark.django_db
def test_unknown_statuses_are_refused(key: str) -> None:
    story = make_fiction()
    with pytest.raises(InvalidWorkValue):
        update(story, **{key: "reading"})
    assert update(story, **{key: ""}).pk == story.pk  # "" clears it


@pytest.mark.django_db
def test_references_are_set_cleared_and_checked_on_update() -> None:
    story = make_fiction()
    japan, japanese = Country.objects.get(code="JP"), Language.objects.get(code="ja")
    story = update(story, country=japan.pk, original_language=japanese.pk)
    assert (story.country_id, story.original_language_id) == (japan.pk, japanese.pk)
    story = update(story, country=None)
    assert story.country_id is None
    with pytest.raises(ReferenceNotFound):
        update(story, original_language=new_id())


@pytest.mark.django_db
def test_only_known_fields_can_change() -> None:
    # A module passes its own keys; anything else (kind, the NSFW mark, ids) is refused.
    story = make_fiction()
    for key in ("kind", "nsfw", "rev", "format"):
        with pytest.raises(InvalidWorkValue):
            update(story, **{key: "x"})


@pytest.mark.django_db
def test_an_empty_change_writes_nothing() -> None:
    story = make_fiction()
    rev = story.rev
    update(story)
    story.refresh_from_db()
    assert story.rev == rev


@pytest.mark.parametrize("kind", ["story", "film"])
@pytest.mark.django_db
def test_resending_every_work_value_writes_nothing(kind: str) -> None:
    work = WorkData(
        country_id=Country.objects.get(code="JP").pk,
        original_language_id=Language.objects.get(code="ja").pk,
        year=2024,
        review="CANARY-PRIVATE example review",
    )
    changes = work.as_changes()
    entry: Entry
    update_entry: Callable[..., Entry]
    if kind == "story":
        story = entry = make_fiction(work=work, progress=Place(0, PlaceKind.CHAPTER, Decimal("1")))
        changes.update(
            format=story.format,
            chapter_count=story.chapter_count,
            volume_chapters=story.volume_chapters,
            progress=story.progress_place,
        )
        update_entry = update_fiction
    else:
        film = entry = make_film(work=work)
        changes.update(format=film.format, style=film.style, adapted_from=film.adapted_from_id)
        update_entry = update_film
    rev, updated_at = entry.rev, entry.updated_at
    outbox = SyncChange.objects.filter(entity_id=entry.pk)
    count = outbox.count()

    update_entry(entry.pk, mode=PRIVATE, now=T0 + timedelta(hours=1), changes=changes)

    entry.refresh_from_db()
    assert (entry.rev, entry.updated_at, outbox.count()) == (rev, updated_at, count)


@pytest.mark.parametrize("nsfw", [False, True])
@pytest.mark.django_db
def test_public_mode_creates_only_works_without_the_nsfw_mark(nsfw: bool) -> None:
    def create() -> Fiction:
        return create_work(
            Fiction,
            mode=PUBLIC,
            now=T0,
            names=[NewName("Truyện tên riêng CANARY-PRIVATE", NameLanguage.VI)],
            work=WorkData(review="lời riêng CANARY-PRIVATE"),
            nsfw=nsfw,
            format=FictionFormat.TEXT,
        )

    if nsfw:
        with pytest.raises(NsfwNeedsPin):
            create()
        # Rolled back completely: no entry, no name, no search document.
        assert not Fiction.objects.exists()
        assert search_global("truyện tên riêng canary", mode=PRIVATE, tag_ids=[]).groups == []
        assert search_global("lời riêng CANARY-PRIVATE", mode=PRIVATE, tag_ids=[]).groups == []
    else:
        assert create().names.count() == 1


@pytest.mark.django_db
def test_a_module_cannot_claim_a_shared_or_entry_field() -> None:
    # Its unchecked value would replace the checked one (year, texts) or skip the NSFW
    # rule: a programming error, refused at once.
    for own in (("year",), ("nsfw",), ("country_id",)):
        with pytest.raises(TypeError):
            update_work(Fiction, new_id(), mode=PRIVATE, now=T0, changes={}, own_fields=own)
    with pytest.raises(TypeError):
        create_work(
            Fiction, mode=PRIVATE, now=T0, names=[NewName("Truyện", NameLanguage.VI)],
            work=WorkData(), format=FictionFormat.TEXT, rating=10,
        )  # fmt: skip
    assert not Fiction.objects.exists()
