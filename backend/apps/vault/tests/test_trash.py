"""Trash: move, restore, purge, empty (docs/modules/vault.md → Slice 6)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from django.db import connection

from apps.vault import services
from apps.vault.models import Entry, EntryName, EntryTag, NameLanguage, Tag
from apps.vault.selectors import (
    EntryNotFound,
    get_entry,
    list_entries,
    list_names,
    list_trash,
)
from apps.vault.tests.factories import PRIVATE_KIND, make_entry
from shared.privacy import PrivacyMode, Sensitivity
from tests.canary.testapp.models import CanaryLine, CanaryNote

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def named_and_tagged(name: str = "Truyện thử", *, override: Sensitivity | None = None) -> Entry:
    entry = make_entry(override=override)
    services.add_name(
        entry.pk, mode=PRIVATE, text=name, language=NameLanguage.VI, primary=True, now=T0
    )
    services.tag_entry(entry.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)
    return entry


def index_rows() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT (SELECT count(*) FROM vault_name_words) + "
                       "(SELECT count(*) FROM vault_name_trigram) + "
                       "(SELECT count(*) FROM vault_name_document)")  # fmt: skip
        return int(cursor.fetchone()[0])


def trash(entry_id: UUID, *, at: datetime = T0) -> None:
    services.trash_entry(entry_id, mode=PRIVATE, now=at)


@pytest.mark.django_db
def test_trashed_entry_leaves_lists_and_detail() -> None:
    entry = named_and_tagged()
    trash(entry.pk)
    assert list(list_entries(mode=PRIVATE)) == []
    with pytest.raises(EntryNotFound):
        get_entry(entry.pk, mode=PRIVATE)
    with pytest.raises(EntryNotFound):
        list_names(entry.pk, mode=PRIVATE)
    assert [e.pk for e in list_trash(mode=PRIVATE)] == [entry.pk]


@pytest.mark.django_db
def test_trashing_stamps_the_entry() -> None:
    entry = make_entry()
    old_rev = entry.rev
    trash(entry.pk)
    entry.refresh_from_db()
    assert entry.deleted_at == T0
    assert entry.rev != old_rev


@pytest.mark.django_db
def test_restore_brings_back_names_tags_and_sensitivity() -> None:
    entry = named_and_tagged("Truyện thử CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    trash(entry.pk)
    restored = services.restore_entry(entry.pk, mode=PRIVATE, now=T0)
    assert restored.deleted_at is None
    assert restored.sensitivity_override == Sensitivity.PRIVATE
    names = [n.text for n in list_names(entry.pk, mode=PRIVATE)]
    assert names == ["Truyện thử CANARY-PRIVATE"]
    assert EntryTag.objects.filter(entry=entry).count() == 1


@pytest.mark.django_db
def test_trashed_entry_cannot_be_edited() -> None:
    entry = make_entry()
    trash(entry.pk)
    with pytest.raises(EntryNotFound):
        services.set_rating(entry.pk, mode=PRIVATE, rating=5, now=T0)
    with pytest.raises(EntryNotFound):
        services.add_name(
            entry.pk, mode=PRIVATE, text="Tên", language=NameLanguage.VI, primary=False, now=T0
        )
    with pytest.raises(EntryNotFound):
        services.tag_entry(entry.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)


@pytest.mark.django_db
def test_trash_and_restore_need_the_right_state() -> None:
    entry = make_entry()
    with pytest.raises(EntryNotFound):  # live: nothing to restore
        services.restore_entry(entry.pk, mode=PRIVATE, now=T0)
    with pytest.raises(EntryNotFound):  # live: purge only from the trash
        services.purge_entry(entry.pk, mode=PRIVATE)
    trash(entry.pk)
    with pytest.raises(EntryNotFound):  # already in the trash
        trash(entry.pk)


@pytest.mark.django_db
def test_purge_removes_the_entry_its_children_and_its_name_index() -> None:
    entry = named_and_tagged(name="Tên rất riêng")
    trash(entry.pk)
    services.purge_entry(entry.pk, mode=PRIVATE)
    assert not Entry.objects.filter(pk=entry.pk).exists()
    assert not EntryName.objects.filter(entry_id=entry.pk).exists()
    assert not EntryTag.objects.filter(entry_id=entry.pk).exists()
    assert index_rows() == 0  # the database trigger removed the name's search rows


@pytest.mark.django_db
def test_empty_trash_in_public_mode_keeps_private_entries() -> None:
    shown = make_entry()
    hidden = make_entry(kind=PRIVATE_KIND)
    live = make_entry()
    trash(shown.pk)
    trash(hidden.pk)
    services.empty_trash(mode=PUBLIC)
    assert not Entry.objects.filter(pk=shown.pk).exists()
    assert Entry.objects.filter(pk=hidden.pk).exists()
    assert Entry.objects.filter(pk=live.pk).exists()  # never touches live entries
    services.empty_trash(mode=PRIVATE)
    assert not Entry.objects.filter(pk=hidden.pk).exists()
    assert Entry.objects.filter(pk=live.pk).exists()


@pytest.mark.django_db
def test_trash_lists_newest_deletion_first() -> None:
    first, second = make_entry(), make_entry()
    trash(second.pk, at=T0)
    trash(first.pk, at=T0 + timedelta(minutes=1))
    assert [e.pk for e in list_trash(mode=PRIVATE)] == [first.pk, second.pk]


@pytest.mark.django_db
def test_purge_of_a_module_record_removes_its_own_rows_too() -> None:
    # A module's main record is a child table of Entry (ADR-0004); purge must take it
    # and its own child records along, through the database cascade.
    note = CanaryNote.objects.create(title="synthetic note", body="synthetic body")
    CanaryLine.objects.create(entry=note, text="synthetic line")
    trash(note.pk)
    services.purge_entry(note.pk, mode=PRIVATE)
    assert not CanaryNote.objects.filter(pk=note.pk).exists()
    assert not CanaryLine.objects.filter(entry_id=note.pk).exists()
