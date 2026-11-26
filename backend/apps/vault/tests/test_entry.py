from datetime import UTC, datetime

import pytest

from apps.vault import services
from apps.vault.models import Entry
from apps.vault.tests.search_helpers import index_rows
from tests.canary.testapp.models import CanaryNote


@pytest.mark.django_db
def test_entry_gets_a_uuid_v7_primary_key() -> None:
    entry = Entry.objects.create()
    assert entry.pk.version == 7


def test_entry_str_shows_only_the_id() -> None:
    entry = Entry()
    assert str(entry) == str(entry.id)


@pytest.mark.django_db
def test_create_entry_sets_kind_and_times_and_indexes_it() -> None:
    at = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    note = services.create_entry(CanaryNote, now=at, title="synthetic", body="synthetic body")
    assert note.kind == CanaryNote.entry_kind()
    assert (note.created_at, note.updated_at) == (at, at)
    assert index_rows(note.pk) == [("", "synthetic body")]  # the canary app's body source
