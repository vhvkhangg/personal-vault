from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.extra.django import TestCase

from apps.collection import selectors, services
from apps.collection.models import CollectionItem
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, leftover_item, make_collection
from apps.fiction.tests.factories import make_fiction
from apps.knowledge.tests.factories import make_note
from apps.vault import services as vault
from apps.vault.models import SyncChange
from apps.vault.selectors import EntryNotFound, get_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode


@pytest.mark.parametrize("value", [0, 32_768, True, "1", None])
def test_invalid_item_rank(value: object) -> None:
    with pytest.raises(services.InvalidItemPosition) as err:
        services.check_rank(value)
    assert err.value.public_message == "Thứ tự từ 1 đến 32 767."


def test_item_note_is_normalized_and_limited() -> None:
    assert services.clean_item_note("  Ga\u0302\r\nB\rC  ") == "Gâ\nB\nC"
    assert services.clean_item_note("") == ""
    assert services.clean_item_note("a" * 1_000) == "a" * 1_000
    with pytest.raises(services.InvalidItemNote) as err:
        services.clean_item_note("a" * 1_001)
    assert err.value.public_message == "Ghi chú của mục dài quá 1 000 ký tự."


def item_ids(collection_id: UUID, *, mode: PrivacyMode = PRIVATE) -> list[UUID]:
    return [item.id for item in selectors.list_items(collection_id, mode=mode)]


@pytest.mark.django_db
def test_add_appends_or_inserts_at_private_rank_without_stamping_either_end() -> None:
    row = make_collection()
    entries = [make_note(f"Mục {index}") for index in range(3)]
    first, second, last = [
        services.add_item(row.pk, mode=PRIVATE, entry_id=entry.pk, position=position)
        for entry, position in zip(entries, [None, None, 1], strict=True)
    ]
    assert item_ids(row.pk) == [last.pk, first.pk, second.pk]
    items = selectors.list_items(row.pk, mode=PRIVATE)
    assert [item.rank for item in items] == [1, 2, 3]
    assert [selectors.get_item(item.id, mode=PRIVATE).position for item in items] == [1, 2, 3]
    for entry in [row, *entries]:
        assert get_entry(entry.pk, mode=PRIVATE).rev == entry.rev
    assert SyncChange.objects.filter(entity="collection.collectionitem", entity_id=last.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_add_takes_any_rank_in_both_modes_beside_a_leftover_mixed_row(mode: PrivacyMode) -> None:
    row = make_collection()
    shared, first, extra, past = [make_fiction(f"Truyện {index}") for index in range(4)]
    services.add_item(row.pk, mode=mode, entry_id=shared.pk)
    mixed = leftover_item(row, make_fiction("Mục CANARY-PRIVATE", nsfw=True), position=2)
    services.add_item(row.pk, mode=mode, entry_id=extra.pk, position=2)
    services.add_item(row.pk, mode=mode, entry_id=past.pk, position=32_767)
    services.add_item(row.pk, mode=mode, entry_id=first.pk, position=1)
    assert [item.entry.id for item in selectors.list_items(row.pk, mode=mode)] == [
        first.pk, shared.pk, extra.pk, past.pk,
    ]  # fmt: skip
    stored = type(mixed).objects.get(pk=mixed.pk)
    assert (stored.position, stored.rev) == (mixed.position, mixed.rev)


@pytest.mark.django_db
def test_public_append_accepts_a_stored_position_beyond_the_input_rank_limit() -> None:
    row = make_collection()
    visible = make_note("Mục thường")
    extra = make_note("Mục mới")
    item = services.add_item(row.pk, mode=PRIVATE, entry_id=visible.pk)
    # Simulate the stored order after many appends and removals.
    item.position = 32_767
    vault.save_record(item, fields=["position"])
    inserted = services.add_item(row.pk, mode=PUBLIC, entry_id=extra.pk, position=2)
    assert inserted.position == 32_768
    assert item_ids(row.pk, mode=PUBLIC) == [item.pk, inserted.pk]
    assert selectors.get_item(item.pk, mode=PUBLIC).rev == item.rev


@pytest.mark.django_db
def test_duplicate_and_nested_items_are_refused_without_writes() -> None:
    row, nested, note = make_collection(), make_collection("Bộ khác"), make_note()
    item = services.add_item(row.pk, mode=PUBLIC, entry_id=note.pk)
    before = SyncChange.objects.count()
    with pytest.raises(services.DuplicateCollectionItem) as duplicate:
        services.add_item(row.pk, mode=PUBLIC, entry_id=note.pk)
    assert duplicate.value.public_message == "Mục này đã có trong bộ sưu tập."
    with pytest.raises(services.NestedCollection) as nesting:
        services.add_item(row.pk, mode=PUBLIC, entry_id=nested.pk)
    assert nesting.value.public_message == "Bộ sưu tập không chứa bộ sưu tập khác."
    assert item_ids(row.pk) == [item.pk]
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
def test_add_uses_visible_live_ends() -> None:
    row, note = make_collection(), make_note()
    hidden_row = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    hidden_entry = make_fiction("Mục CANARY-PRIVATE", nsfw=True)
    trashed_row, trashed_note = make_collection("Bộ cũ"), make_note("Mục cũ")
    for trashed_id in (trashed_row.pk, trashed_note.pk):
        vault.trash_entry(trashed_id, mode=PRIVATE, now=T0)
    for collection, entry_id, mode in (
        (hidden_row, note.pk, PUBLIC),
        (row, hidden_entry.pk, PUBLIC),
        (trashed_row, note.pk, PRIVATE),
        (row, trashed_note.pk, PRIVATE),
    ):
        with pytest.raises(EntryNotFound):
            services.add_item(collection.pk, mode=mode, entry_id=entry_id)


@pytest.mark.django_db
def test_update_checks_shown_rank_and_stamps_only_changed_positions() -> None:
    row = make_collection()
    a, b, c = [
        services.add_item(row.pk, mode=PUBLIC, entry_id=make_fiction(title).pk) for title in "ABC"
    ]
    before = SyncChange.objects.count()
    assert services.update_item(b.pk, mode=PUBLIC, changes={"note": "", "position": 2}).rev == b.rev
    with pytest.raises(services.InvalidCollectionItem):
        services.update_item(b.pk, mode=PRIVATE, changes={"entry": a.entry_id})
    assert SyncChange.objects.count() == before
    services.update_item(b.pk, mode=PUBLIC, changes={"note": "  Ví dụ\r\nThêm  "})
    assert selectors.get_item(b.pk, mode=PUBLIC).note == "Ví dụ\nThêm"
    services.update_item(c.pk, mode=PUBLIC, changes={"position": 2})  # needs no PIN
    assert item_ids(row.pk) == [a.pk, c.pk, b.pk]
    assert selectors.get_item(a.pk, mode=PRIVATE).rev == a.rev
    assert SyncChange.objects.count() == before + 3


@pytest.mark.django_db
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_remove_unlinks_the_item_and_hides_inaccessible_ids(mode: PrivacyMode) -> None:
    row, note = make_collection(), make_note()
    item = services.add_item(row.pk, mode=mode, entry_id=note.pk)
    hidden_entry = make_fiction("Mục CANARY-PRIVATE", nsfw=True)
    hidden_row = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    hidden = services.add_item(hidden_row.pk, mode=PRIVATE, entry_id=hidden_entry.pk)
    with pytest.raises(selectors.CollectionItemNotFound):
        services.remove_item(hidden.pk, mode=PUBLIC)
    services.remove_item(item.pk, mode=mode)
    assert item_ids(row.pk) == []
    assert item_ids(hidden_row.pk) == [hidden.pk]
    assert get_entry(note.pk, mode=mode).rev == note.rev


@pytest.mark.django_db
def test_reorder_requires_exact_set_and_writes_only_changed_items() -> None:
    row, other = make_collection(), make_collection("Bộ khác")
    a, b, c = [services.add_item(row.pk, mode=PRIVATE, entry_id=make_note(t).pk) for t in "ABC"]
    foreign = services.add_item(other.pk, mode=PRIVATE, entry_id=a.entry_id)
    before = SyncChange.objects.count()
    for invalid in [
        [a.pk, b.pk],
        [a.pk, b.pk, c.pk, new_id()],
        [a.pk, b.pk, foreign.pk],
        [a.pk] * 3,
    ]:
        with pytest.raises(services.ItemsChanged):
            services.reorder_items(row.pk, mode=PRIVATE, item_ids=invalid)
    assert SyncChange.objects.count() == before
    services.reorder_items(row.pk, mode=PUBLIC, item_ids=[a.pk, c.pk, b.pk])  # needs no PIN
    assert item_ids(row.pk) == [a.pk, c.pk, b.pk]
    assert selectors.get_item(a.pk, mode=PRIVATE).rev == a.rev
    assert SyncChange.objects.count() == before + 2


@pytest.mark.django_db
def test_trashed_ends_disappear_restore_keeps_order_and_purge_removes_links() -> None:
    row, a, b = make_collection(), make_note("Mục A"), make_note("Mục B")
    first, second = [services.add_item(row.pk, mode=PRIVATE, entry_id=entry.pk) for entry in (a, b)]
    vault.trash_entry(a.pk, mode=PRIVATE, now=T0)
    assert item_ids(row.pk) == [second.pk]
    assert selectors.get_collection(row.pk, mode=PRIVATE).item_count == 1
    vault.restore_entry(a.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(row.pk, mode=PRIVATE, now=T0)
    with pytest.raises(EntryNotFound):
        selectors.list_items(row.pk, mode=PRIVATE)
    vault.restore_entry(row.pk, mode=PRIVATE, now=T0)
    assert item_ids(row.pk) == [first.pk, second.pk]
    for entry, item in ((a, first), (row, second)):
        vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
        vault.purge_entry(entry.pk, mode=PRIVATE)
        with pytest.raises(selectors.CollectionItemNotFound):
            selectors.get_item(item.pk, mode=PRIVATE)
        assert not type(item).objects.filter(pk=item.pk).exists()


class ItemVisibilityTest(TestCase):
    @settings(deadline=None)
    @given(
        mixed=st.lists(st.booleans(), max_size=6),
        mode=st.sampled_from([PUBLIC, PRIVATE]),
        data=st.data(),
    )
    def test_any_order_holds_with_dense_ranks_and_leaves_mixed_rows_alone(
        self, mixed: list[bool], mode: PrivacyMode, data: st.DataObject
    ) -> None:
        row = make_collection()
        shown: list[UUID] = []
        left: list[CollectionItem] = []
        for index, nsfw in enumerate(mixed):
            entry = make_fiction(f"Mục {index}" + (" CANARY-PRIVATE" if nsfw else ""), nsfw=nsfw)
            item = leftover_item(row, entry, position=index + 1)
            if nsfw:
                left.append(item)
            else:
                shown.append(item.pk)
        assert item_ids(row.pk, mode=mode) == shown

        wanted = data.draw(st.permutations(shown))
        services.reorder_items(row.pk, mode=mode, item_ids=wanted)

        for reader in (PUBLIC, PRIVATE):
            items = selectors.list_items(row.pk, mode=reader)
            assert [item.id for item in items] == wanted
            assert [item.rank for item in items] == list(range(1, len(wanted) + 1))
            assert selectors.get_collection(row.pk, mode=reader).item_count == len(wanted)
        for item in left:
            stored = CollectionItem.objects.get(pk=item.pk)
            assert (stored.position, stored.rev) == (item.position, item.rev)
