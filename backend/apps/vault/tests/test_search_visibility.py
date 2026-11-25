"""What PUBLIC mode may find (docs/modules/vault.md → Slice 7 → Privacy)."""

from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import services
from apps.vault.models import Entry
from apps.vault.selectors import search_global, search_module, visible
from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND
from apps.vault.tests.search_helpers import OTHER_MODULE_KIND, T0, named
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def global_ids(text: str, *, mode: PrivacyMode) -> list[UUID]:
    return [e.pk for g in search_global(text, mode=mode, tag_ids=[]).groups for e in g.items]


@pytest.mark.django_db
def test_public_mode_never_finds_a_private_entry() -> None:
    shown = named("Hoa rơi công khai")
    hidden = named("Hoa rơi CANARY-PRIVATE", kind=PRIVATE_KIND)
    assert global_ids("hoa rơi", mode=PUBLIC) == [shown.pk]
    assert set(global_ids("hoa rơi", mode=PRIVATE)) == {shown.pk, hidden.pk}
    assert global_ids("canary private", mode=PUBLIC) == []


@pytest.mark.django_db
def test_trashed_entries_are_not_found() -> None:
    entry = named("Hoa rơi")
    services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE):
        assert global_ids("hoa rơi", mode=mode) == []
    services.restore_entry(entry.pk, mode=PRIVATE, now=T0)
    assert global_ids("hoa rơi", mode=PUBLIC) == [entry.pk]


@pytest.mark.django_db
def test_public_counts_and_more_ignore_private_entries() -> None:
    named("Hoa rơi một")
    for number in range(3):
        named(f"Hoa rơi CANARY-PRIVATE {number}", kind=PRIVATE_KIND)
    page = search_module("hoa rơi", mode=PUBLIC, module="test", tag_ids=[], limit=1)
    assert (page.count, page.more) == (1, False)


# --- property: PUBLIC answers are the answers as if hidden entries did not exist ------

WORDS = ["hoa", "rơi", "trăng", "hoa rơi", "trăng hoa rơi"]
entry_specs = st.lists(
    st.tuples(
        st.sampled_from([PUBLIC_KIND, PRIVATE_KIND, OTHER_MODULE_KIND]),
        st.lists(st.sampled_from(WORDS), min_size=1, max_size=2, unique=True),
        st.booleans(),  # trashed
    ),
    max_size=8,
)


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs, query=st.sampled_from(["hoa", "rơi", "hoa rơi", "trăng h"]))
def test_public_results_equal_results_without_hidden_entries(
    specs: list[tuple[str, list[str], bool]], query: str
) -> None:
    Entry.objects.all().delete()
    for number, (kind, names, trashed) in enumerate(specs):
        marked = [f"{n} CANARY-PRIVATE" if kind == PRIVATE_KIND else n for n in names]
        entry = named(*marked, kind=kind, at=T0.replace(minute=number))
        if trashed:
            services.trash_entry(entry.pk, mode=PRIVATE, now=T0.replace(minute=number))
    public = search_global(query, mode=PUBLIC, tag_ids=[])
    hidden = Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk"))
    hidden.delete()
    without_hidden = search_global(query, mode=PRIVATE, tag_ids=[])
    shape = [(g.module, g.count, [e.pk for e in g.items]) for g in public.groups]
    assert shape == [(g.module, g.count, [e.pk for e in g.items]) for g in without_hidden.groups]
    assert public.more == without_hidden.more
