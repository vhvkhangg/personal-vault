import pytest

from apps.vault.models import Entry


@pytest.mark.django_db
def test_entry_gets_a_uuid_v7_primary_key() -> None:
    entry = Entry.objects.create()
    assert entry.pk.version == 7


def test_entry_str_shows_only_the_id() -> None:
    entry = Entry()
    assert str(entry) == str(entry.id)
