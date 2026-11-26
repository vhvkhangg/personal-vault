"""What PUBLIC mode may see of stories (docs/modules/fiction.md → Privacy notes)."""

from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.fiction import selectors, services
from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault.models import Entry, ProgressStatus
from apps.vault.selectors import EntryNotFound, visible
from apps.vault.services import InvalidWorkValue, WorkData
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_public_mode_sees_only_public_stories() -> None:
    shown = make_fiction("Công khai")
    make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    make_fiction("Ghi đè CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    assert [s.pk for s in selectors.list_fiction(mode=PUBLIC)] == [shown.pk]
    assert len(selectors.list_fiction(mode=PRIVATE)) == 3


@pytest.mark.django_db
def test_hidden_stories_look_missing_everywhere() -> None:
    hidden = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    for entry_id in (hidden.pk, new_id()):
        with pytest.raises(EntryNotFound):
            selectors.get_fiction(entry_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            services.update_fiction(entry_id, mode=PUBLIC, now=T0, changes={"progress": "1"})
    hidden.refresh_from_db()
    assert hidden.progress == ""


@pytest.mark.django_db
def test_public_mode_cannot_make_a_story_private_by_updating_it() -> None:
    # The sensitivity fields are not part of a story's update (vault.set_sensitivity).
    story = make_fiction()
    with pytest.raises(InvalidWorkValue):
        services.update_fiction(story.pk, mode=PUBLIC, now=T0, changes={"nsfw": True})


# --- property: the PUBLIC list is the list without hidden entries -------------------

specs = st.lists(
    st.tuples(
        st.booleans(),  # nsfw
        st.sampled_from([None, Sensitivity.PUBLIC, Sensitivity.PRIVATE]),
        st.sampled_from([FictionFormat.TEXT, FictionFormat.COMIC]),
        st.sampled_from(["", ProgressStatus.IN_PROGRESS]),
    ),
    max_size=8,
)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs, format=st.sampled_from([None, FictionFormat.COMIC]))
def test_public_list_equals_the_list_without_hidden_stories(
    specs: list[tuple[bool, Sensitivity | None, FictionFormat, str]],
    format: FictionFormat | None,
) -> None:
    Entry.objects.all().delete()
    for number, (nsfw, override, fmt, status) in enumerate(specs):
        name = f"Truyện {number} CANARY-PRIVATE" if nsfw or override else f"Truyện {number}"
        make_fiction(
            name, format=fmt, nsfw=nsfw, override=override, work=WorkData(status=status or None)
        )

    def listed(mode: PrivacyMode) -> list[UUID]:
        return [s.pk for s in selectors.list_fiction(mode=mode, format=format)]

    public = listed(PUBLIC)
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    assert public == listed(PRIVATE)
    assert all(Fiction.objects.filter(pk=pk).exists() for pk in public)
