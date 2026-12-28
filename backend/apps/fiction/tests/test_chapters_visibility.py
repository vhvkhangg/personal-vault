"""Privacy rules for chapters (docs/modules/work-parts.md → Privacy)."""

from __future__ import annotations

import re
from contextlib import suppress
from decimal import Decimal
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.fiction import selectors, services
from apps.fiction.models import Chapter, ChapterKind, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import EntryNotFound, NotFoundError, visible
from apps.vault.services import NewName
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_chapters_of_nsfw_trashed_and_missing_stories_all_raise_not_found() -> None:
    nsfw_story = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    nsfw_chapter = services.add_chapter(
        nsfw_story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="CANARY-PRIVATE",
        note="CANARY-PRIVATE",
    )
    trashed_story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Trong thùng rác", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=5,
    )
    trashed_chapter = services.add_chapter(trashed_story.pk, mode=PRIVATE, number=Decimal("1"))
    vault.trash_entry(trashed_story.pk, mode=PRIVATE, now=T0)
    missing = new_id()

    for sid in (nsfw_story.pk, trashed_story.pk, missing):
        with pytest.raises(EntryNotFound):
            selectors.list_chapters(sid, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.chapter_counts(sid, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.chapter_choices(sid, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.marked_chapters(sid, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            services.check_chapter_unique(
                sid,
                mode=PUBLIC,
                volume=0,
                kind=ChapterKind.CHAPTER,
                number=Decimal("1"),
            )
        with pytest.raises(EntryNotFound):
            services.add_chapter(sid, mode=PUBLIC, number=Decimal("2"))
        with pytest.raises(EntryNotFound):
            services.next_chapter(sid, mode=PUBLIC, now=T0)

    for cid in (nsfw_chapter.pk, trashed_chapter.pk, missing):
        with pytest.raises(NotFoundError):
            selectors.get_chapter(cid, mode=PUBLIC)
        with pytest.raises(NotFoundError):
            services.update_chapter(cid, mode=PUBLIC, changes={"title": "Đổi"})
        with pytest.raises(NotFoundError):
            services.remove_chapter(cid, mode=PUBLIC)

    # Admin list filter for a hidden story vs a missing story shows no count and identical output.
    client = make_owner_client()
    hidden_page = client.get(f"/admin/fiction/chapter/?story={nsfw_story.pk}").content.decode()
    missing_page = client.get(f"/admin/fiction/chapter/?story={missing}").content.decode()
    assert "CANARY-PRIVATE" not in hidden_page
    csrf = re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"')
    assert csrf.sub("", hidden_page).replace(str(nsfw_story.pk), str(missing)) == csrf.sub(
        "", missing_page
    )


specs = st.lists(
    st.tuples(
        st.booleans(),  # nsfw
        st.booleans(),  # trashed
        st.integers(min_value=0, max_value=3),  # chapter count
    ),
    max_size=6,
)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs)
def test_public_list_chapters_equals_list_without_hidden_stories(
    specs: list[tuple[bool, bool, int]],
) -> None:
    Entry.objects.all().delete()
    stories: list[UUID] = []
    for index, (nsfw, trashed, count) in enumerate(specs):
        title = f"Truyện {index} CANARY-PRIVATE" if nsfw else f"Truyện {index}"
        story = make_fiction(title, nsfw=nsfw)
        stories.append(story.pk)
        for num in range(1, count + 1):
            services.add_chapter(
                story.pk,
                mode=PRIVATE,
                kind=ChapterKind.EXTRA if num == 3 else ChapterKind.CHAPTER,
                number=Decimal(num),
                title=f"Chương {num}" + (" CANARY-PRIVATE" if nsfw else ""),
            )
        if trashed:
            vault.trash_entry(story.pk, mode=PRIVATE, now=T0)

    def visible_ids(mode: PrivacyMode) -> tuple[list[UUID], dict[UUID, list[UUID]]]:
        rows = [c.pk for c in selectors.list_chapter_rows(mode=mode)]
        per_story: dict[UUID, list[UUID]] = {}
        for sid in stories:
            with suppress(EntryNotFound):
                per_story[sid] = [c.pk for c in selectors.list_chapters(sid, mode=mode)]
        return rows, per_story

    public_rows, public_per_story = visible_ids(PUBLIC)
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    private_rows, private_per_story = visible_ids(PRIVATE)
    assert public_rows == private_rows
    assert public_per_story == private_per_story
    assert all(Chapter.objects.filter(pk=pk).exists() for pk in public_rows)
