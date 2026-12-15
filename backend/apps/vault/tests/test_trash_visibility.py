"""What PUBLIC mode may see of the trash (docs/modules/vault.md → Slice 6 → Privacy)."""

from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import services
from apps.vault.models import Entry, NameLanguage, Tag
from apps.vault.selectors import (
    EntryNotFound,
    dedup_primary_names,
    find_duplicates,
    find_live_entries,
    in_trash,
    list_tag_groups,
    list_trash,
    visible,
)
from apps.vault.sensitivity import public_entries
from apps.vault.tests.factories import (
    CONDITIONAL_KIND,
    JOINED_KIND,
    PRIVATE_KIND,
    PUBLIC_KIND,
    UNKNOWN_KIND,
    make_entry,
)
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def trashed(*, kind: str = PUBLIC_KIND, name: str | None = None) -> Entry:
    entry = make_entry(kind=kind)
    if name is not None:
        services.add_name(
            entry.pk, mode=PRIVATE, text=name, language=NameLanguage.VI, primary=True, now=T0
        )
    services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    return entry


@pytest.mark.django_db
def test_public_trash_lists_only_public_entries() -> None:
    shown = trashed()
    trashed(kind=PRIVATE_KIND)
    assert [e.pk for e in list_trash(mode=PUBLIC)] == [shown.pk]
    assert len(list_trash(mode=PRIVATE)) == 2


@pytest.mark.django_db
def test_hidden_entries_look_missing_to_every_trash_service() -> None:
    live_hidden = make_entry(kind=PRIVATE_KIND)
    trashed_hidden = trashed(kind=PRIVATE_KIND)
    with pytest.raises(EntryNotFound):
        services.trash_entry(live_hidden.pk, mode=PUBLIC, now=T0)
    with pytest.raises(EntryNotFound):
        services.restore_entry(trashed_hidden.pk, mode=PUBLIC, now=T0)
    with pytest.raises(EntryNotFound):
        services.purge_entry(trashed_hidden.pk, mode=PUBLIC)
    assert Entry.objects.filter(pk=trashed_hidden.pk, deleted_at__isnull=False).exists()
    assert Entry.objects.filter(pk=live_hidden.pk, deleted_at__isnull=True).exists()


@pytest.mark.django_db
def test_tag_counts_ignore_trashed_entries() -> None:
    he = Tag.objects.get(name="HE")
    for _ in range(2):
        services.tag_entry(make_entry().pk, he.pk, mode=PRIVATE, now=T0)
    gone = make_entry()
    services.tag_entry(gone.pk, he.pk, mode=PRIVATE, now=T0)
    services.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE):
        counts = {t.name: t.count for g in list_tag_groups(mode=mode) for t in g.tags}
        assert counts["HE"] == 2, mode


@pytest.mark.django_db
def test_dedup_finds_a_trashed_match_and_says_so() -> None:
    entry = trashed(name="Truyện đã xóa")
    for mode in (PUBLIC, PRIVATE):
        result = find_duplicates("truyện đã xóa", mode=mode, kind=None)
        assert [(m.entry_id, m.in_trash) for m in result.exact] == [(entry.pk, True)], mode
        assert result.message is None


@pytest.mark.django_db
def test_dedup_shows_a_trashed_private_match_only_as_the_fixed_message() -> None:
    entry = trashed(kind=PRIVATE_KIND, name="Truyện riêng CANARY-PRIVATE")
    public = find_duplicates("Truyện riêng CANARY-PRIVATE", mode=PUBLIC, kind=None)
    assert public.exact == []
    assert public.private_exact is True
    private = find_duplicates("Truyện riêng CANARY-PRIVATE", mode=PRIVATE, kind=None)
    assert [(m.entry_id, m.in_trash) for m in private.exact] == [(entry.pk, True)]


@pytest.mark.django_db
def test_live_dedup_matches_are_not_marked() -> None:
    entry = make_entry()
    services.add_name(
        entry.pk, mode=PRIVATE, text="Còn sống", language=NameLanguage.VI, primary=True, now=T0
    )
    result = find_duplicates("còn sống", mode=PUBLIC, kind=None)
    assert [(m.entry_id, m.in_trash) for m in result.exact] == [(entry.pk, False)]


@pytest.mark.django_db
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE, "PRIVATE"])
def test_import_lookups_split_live_and_trashed_matches_by_visibility(mode: PrivacyMode) -> None:
    names = {}
    for private in (False, True):
        for gone in (False, True):
            name = "Mục CANARY-PRIVATE" if private else "Mục chung"
            entry = make_entry(kind=PUBLIC_KIND, nsfw=private)
            services.add_name(
                entry.pk,
                mode=PRIVATE,
                text=name,
                language=NameLanguage.VI,
                primary=True,
                now=T0,
            )
            if gone:
                services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
            names[(private, gone)] = (entry.pk, name)

    allowed = {
        pk: name for (private, _), (pk, name) in names.items() if mode is PRIVATE or not private
    }
    assert dedup_primary_names({pk for pk, _ in names.values()}, mode=mode) == allowed
    for private in (False, True):
        pk, name = names[(private, False)]
        matches = find_live_entries(name, kind=PUBLIC_KIND, mode=mode)
        assert [entry.pk for entry in matches] == ([pk] if pk in allowed else [])


# --- property: the two scopes split exactly what the mode may see ---------------------

entry_specs = st.lists(
    st.tuples(  # kind, rating, override, nsfw, trashed
        st.sampled_from([PUBLIC_KIND, PRIVATE_KIND, CONDITIONAL_KIND, JOINED_KIND, UNKNOWN_KIND]),
        st.none() | st.integers(1, 10),
        st.none() | st.sampled_from(list(Sensitivity)),
        st.booleans(),
        st.booleans(),
    ),
    max_size=10,
)


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs)
def test_live_and_trash_scopes_split_the_mode(
    specs: list[tuple[str, int | None, Sensitivity | None, bool, bool]],
) -> None:
    Entry.objects.all().delete()
    for kind, rating, override, nsfw, in_the_trash in specs:
        entry = make_entry(kind=kind, rating=rating, override=override, nsfw=nsfw)
        if in_the_trash:
            services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    everything = Entry.objects.all()
    for mode, allowed in ((PUBLIC, public_entries()), (PRIVATE, everything)):
        live = set(visible(everything, mode=mode).values_list("pk", flat=True))
        gone = set(in_trash(everything, mode=mode).values_list("pk", flat=True))
        assert live & gone == set()
        assert live | gone == set(allowed.values_list("pk", flat=True))
        assert all(e.deleted_at is None for e in Entry.objects.filter(pk__in=live))
