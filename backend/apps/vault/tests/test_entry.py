from datetime import UTC, datetime

import pytest

from apps.vault import services
from apps.vault.models import Entry, NameLanguage, SyncChange
from apps.vault.selectors import list_names
from apps.vault.tests.search_helpers import index_rows
from shared.privacy import PrivacyMode, Sensitivity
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


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("nsfw", "override", "error"),
    [
        (False, Sensitivity.PUBLIC, services.PublicModeCanOnlyHide),
        (True, None, services.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PRIVATE, services.PrivateRecordNeedsPrivateMode),
    ],
)
def test_create_named_entry_refuses_private_create_without_writes(
    nsfw: bool, override: Sensitivity | None, error: type[Exception]
) -> None:
    with pytest.raises(error):
        services.create_named_entry(
            CanaryNote,
            mode=PrivacyMode.PUBLIC,
            now=datetime.now(UTC),
            names=[services.NewName("CANARY-PRIVATE", NameLanguage.VI)],
            nsfw=nsfw,
            sensitivity_override=override,
            title="CANARY-PRIVATE",
        )
    assert not Entry.objects.exists()
    assert not SyncChange.objects.exists()


@pytest.mark.django_db
def test_create_named_entry_needs_a_name() -> None:
    with pytest.raises(services.InvalidName):
        services.create_named_entry(
            CanaryNote,
            mode=PrivacyMode.PRIVATE,
            now=datetime.now(UTC),
            names=[],
        )
    assert not Entry.objects.exists()
    assert not SyncChange.objects.exists()


@pytest.mark.django_db
def test_create_named_entry_keeps_names_in_order() -> None:
    names = [services.NewName("Z", NameLanguage.VI), services.NewName("A", NameLanguage.EN)]
    entry_id = services.create_named_entry(
        CanaryNote,
        mode=PrivacyMode.PRIVATE,
        now=datetime.now(UTC),
        names=names,
        title="CANARY-PRIVATE",
    )
    assert [
        (row.text, row.is_primary) for row in list_names(entry_id, mode=PrivacyMode.PRIVATE)
    ] == [
        ("Z", True),
        ("A", False),
    ]
