"""What PUBLIC mode may find (docs/modules/vault.md → Slice 7 → Privacy)."""

from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import services
from apps.vault.models import Entry, Tag
from apps.vault.selectors import search, search_global, search_module, visible
from apps.vault.tests.factories import MARKABLE_KIND, PLAIN_KIND
from apps.vault.tests.search_helpers import OTHER_MODULE_KIND, T0, named
from shared.ids import new_id
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def global_ids(text: str, *, mode: PrivacyMode) -> list[UUID]:
    return [e.pk for g in search_global(text, mode=mode, tag_ids=[]).groups for e in g.items]


@pytest.mark.django_db
def test_public_mode_never_finds_a_private_entry() -> None:
    shown = named("Hoa rơi công khai")
    hidden = named("Hoa rơi CANARY-PRIVATE", nsfw=True)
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
        named(f"Hoa rơi CANARY-PRIVATE {number}", nsfw=True)
    page = search_module("hoa rơi", mode=PUBLIC, module="test", tag_ids=[], limit=1)
    assert (page.count, page.more) == (1, False)


@pytest.mark.django_db
def test_an_entry_hidden_or_purged_after_ranking_drops_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ranking and loading are two statements: whatever changed in between is filtered
    # again (made PRIVATE: dropped; purged: dropped, never a 500).
    shown = named("Hoa rơi")
    hidden = named("Hoa rơi CANARY-PRIVATE", nsfw=True)
    ranked = [hidden.pk, shown.pk, new_id()]
    monkeypatch.setattr(search, "_search_ranked_ids", lambda *args, **kwargs: ranked)
    assert global_ids("hoa", mode=PUBLIC) == [shown.pk]
    page = search_module("hoa", mode=PUBLIC, module="test", tag_ids=[], limit=10)
    assert [e.pk for e in page.items] == [shown.pk]


# --- property: PUBLIC answers are the answers as if hidden entries did not exist ------

WORDS = ["hoa", "rơi", "trăng", "hoa rơi", "trăng hoa rơi", "花园日记", "花园日落"]
entry_specs = st.lists(
    st.tuples(
        st.sampled_from([MARKABLE_KIND, PLAIN_KIND, OTHER_MODULE_KIND]),
        st.booleans(),  # nsfw
        st.lists(st.sampled_from(WORDS), min_size=1, max_size=2, unique=True),
        st.booleans(),  # tagged HE
        st.booleans(),  # trashed
    ),
    max_size=8,
)


def answers(query: str, *, mode: PrivacyMode, tag_ids: list[UUID]) -> tuple[object, ...]:
    found = search_global(query, mode=mode, tag_ids=tag_ids)
    page = search_module(query, mode=mode, module="test", tag_ids=tag_ids, limit=2, offset=1)
    return (
        [(g.module, g.count, [e.pk for e in g.items]) for g in found.groups],
        found.more,
        ([e.pk for e in page.items], page.count, page.more),
    )


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    specs=entry_specs,
    query=st.sampled_from(["hoa", "rơi", "hoa rơi", "trăng h", "花园", "花园日"]),
    with_tag=st.booleans(),
)
def test_public_results_equal_results_without_hidden_entries(
    monkeypatch: pytest.MonkeyPatch,
    specs: list[tuple[str, bool, list[str], bool, bool]],
    query: str,
    with_tag: bool,
) -> None:
    # Tiny caps, so a few entries cross them: a cut made before the visibility filter
    # would let PRIVATE entries push PUBLIC ones out, and this test would see it.
    monkeypatch.setattr(search, "GLOBAL_SEARCH_MAX", 2)
    monkeypatch.setattr(search, "MODULE_SEARCH_MAX", 3)
    Entry.objects.all().delete()
    he = Tag.objects.get(name="HE")
    for number, (kind, nsfw, names, tagged, trashed) in enumerate(specs):
        marked = [f"{n} CANARY-PRIVATE" if nsfw else n for n in names]
        at = T0.replace(minute=number)
        entry = named(*marked, kind=kind, nsfw=nsfw, at=at)
        if tagged:
            services.tag_entry(entry.pk, he.pk, mode=PRIVATE, now=at)
        if trashed:
            services.trash_entry(entry.pk, mode=PRIVATE, now=at)
    tag_ids = [he.pk] if with_tag else []
    public = answers(query, mode=PUBLIC, tag_ids=tag_ids)
    hidden = Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk"))
    hidden.delete()
    assert public == answers(query, mode=PRIVATE, tag_ids=tag_ids)
