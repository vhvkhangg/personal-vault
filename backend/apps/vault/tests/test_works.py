"""The rules every work keeps (docs/modules/vault.md → Phase 3 — Work).

Tested through `Fiction`, the first work; film reuses the same functions, so these
tests guard both (Template Method: a module adds rules, never drops one).
"""

import unicodedata

import pytest

from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault.models import Country, Language, NameLanguage
from apps.vault.selectors import ReferenceNotFound, search_global
from apps.vault.services import (
    InvalidWorkValue,
    NewName,
    PrivateRecordNeedsPrivateMode,
    WorkData,
    create_work,
    update_work,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def update(story: Fiction, **changes: object) -> Fiction:
    return update_work(Fiction, story.pk, mode=PRIVATE, now=T0, changes=changes, own_fields=())


@pytest.mark.django_db
def test_texts_are_stored_nfc_and_trimmed() -> None:
    decomposed = unicodedata.normalize("NFD", "  Thiên Tằm Thổ Đậu  ")
    story = make_fiction(
        work=WorkData(creators_text=decomposed, review=unicodedata.normalize("NFD", "Hay"))
    )
    story.refresh_from_db()
    assert story.creators_text == unicodedata.normalize("NFC", "Thiên Tằm Thổ Đậu")
    assert story.review == unicodedata.normalize("NFC", "Hay")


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
    # A module passes its own keys; anything else (kind, sensitivity, ids) is refused.
    story = make_fiction()
    for key in ("kind", "nsfw", "sensitivity_override", "rev", "format"):
        with pytest.raises(InvalidWorkValue):
            update(story, **{key: "x"})


@pytest.mark.django_db
def test_an_empty_change_writes_nothing() -> None:
    story = make_fiction()
    rev = story.rev
    update(story)
    story.refresh_from_db()
    assert story.rev == rev


@pytest.mark.parametrize(
    ("nsfw", "override", "refused"),
    [
        (True, None, True),
        (False, Sensitivity.PRIVATE, True),
        (True, Sensitivity.PUBLIC, True),  # NSFW always wins
        (False, Sensitivity.PUBLIC, False),
        (False, None, False),
    ],
)
@pytest.mark.django_db
def test_public_mode_creates_only_public_works(
    nsfw: bool, override: Sensitivity | None, refused: bool
) -> None:
    def create() -> Fiction:
        return create_work(
            Fiction,
            mode=PUBLIC,
            now=T0,
            names=[NewName("Truyện tên riêng CANARY-PRIVATE", NameLanguage.VI)],
            work=WorkData(review="lời riêng CANARY-PRIVATE"),
            nsfw=nsfw,
            sensitivity_override=override,
            format=FictionFormat.TEXT,
        )

    if refused:
        with pytest.raises(PrivateRecordNeedsPrivateMode):
            create()
        # Rolled back completely: no entry, no name, no search document.
        assert not Fiction.objects.exists()
        assert search_global("truyện tên riêng canary", mode=PRIVATE, tag_ids=[]).groups == []
        assert search_global("lời riêng CANARY-PRIVATE", mode=PRIVATE, tag_ids=[]).groups == []
    else:
        assert create().names.count() == 1
