"""What the child reads out of a backup (docs/modules/sync.md → Looking into a backup (S9a)): every
record, and whether the copy is of a newer app. The child itself: `test_open_backup_process`."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test.utils import CaptureQueriesContext

from apps.fiction.tests.factories import T0, make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.people import services as people
from apps.people.models import CreditRole, FollowDecision, FollowStatus
from apps.people.tests.factories import make_account, make_person
from apps.sync import adapters, records, services
from apps.sync.backup_copy import _was_in_backup
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import PRIVATE, SECRET, populate, record_now
from apps.vault import internal
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, EntryName, NameLanguage
from shared.ids import SEED_REV


def _every_record() -> dict[tuple[str, UUID], dict[str, Any]]:
    found = list(records.every_record())
    by_key = {(entity, entity_id): record for entity, entity_id, record in found}
    assert len(by_key) == len(found)  # each once
    return by_key


def _one_by_one() -> dict[tuple[str, UUID], dict[str, Any] | None]:
    keys = [(ENTRY_ENTITY, pk) for pk in Entry.objects.values_list("pk", flat=True)]
    for model in internal.synced_models():
        if internal.has_rev(model) and not issubclass(model, Entry):
            label = model._meta.label_lower
            keys += [(label, pk) for pk in model._base_manager.values_list("pk", flat=True)]
    return {key: record_now(*key) for key in keys}


@pytest.mark.django_db
def test_every_record_is_the_same_as_each_one_read_alone(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    populate()  # a story with names, a tag and a picture, a film with episodes, a ledger entry…
    story = make_fiction("Mèo CANARY-PRIVATE", nsfw=True)
    for text in ("Tên hai", "Tên ba"):
        vault.add_name(
            story.pk, mode=PRIVATE, text=text, language=NameLanguage.VI, primary=False, now=T0
        )
    people.add_credit(story.pk, mode=PRIVATE, person_id=make_person().pk, role=CreditRole.AUTHOR)
    account = make_account()
    for status in (FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED):
        people.add_decision(account.pk, mode=PRIVATE, now=T0, status=status)
    trashed = make_film("Phim bỏ")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    found = _every_record()

    assert found == _one_by_one()
    assert {label for record in found.values() for label in records.rows_of(record)} == {
        model._meta.label_lower for model in internal.synced_models()
    }
    entry = found[ENTRY_ENTITY, story.pk]
    assert entry["entry"]["nsfw"] is True
    names = [row["id"] for row in entry["children"]["vault.entryname"]]
    assert len(names) == 3
    assert names == list(
        EntryName.objects.filter(entry=story.pk).order_by("pk").values_list("pk", flat=True)
    )
    assert found[ENTRY_ENTITY, trashed.pk]["entry"]["deleted_at"] == T0
    decisions = found[ENTRY_ENTITY, account.pk]["children"]["people.followdecision"]
    assert len(decisions) == FollowDecision.objects.filter(account=account.pk).count() >= 2


def _queries_of_every_record() -> int:
    with CaptureQueriesContext(
        connection,
    ) as queries:
        assert _every_record()
    return len(queries)


@pytest.mark.django_db
def test_the_number_of_queries_does_not_grow_with_the_records() -> None:
    def add(number: int) -> None:
        movie = make_film(f"Phim {number}")
        vault.add_name(
            movie.pk,
            mode=PRIVATE,
            text=f"Film {number}",
            language=NameLanguage.EN,
            primary=False,
            now=T0,
        )
        film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=1, last=3)
        make_fiction(f"Truyện {number}")
        people.add_credit(
            movie.pk,
            mode=PRIVATE,
            person_id=make_person(f"Người {number}").pk,
            role=CreditRole.DIRECTOR,
        )

    add(0)
    before = _queries_of_every_record()
    for number in range(1, 8):
        add(number)
    assert _queries_of_every_record() == before
    assert before == len(internal.synced_models())  # one for each table


@pytest.mark.django_db
def test_a_migration_unknown_here_of_any_app_means_a_newer_app() -> None:
    applied = set(MigrationRecorder(connection).applied_migrations())
    assert not adapters.is_from_newer_app(applied)
    assert not adapters.is_from_newer_app(set(sorted(applied)[:5]))  # an older one
    for unknown in (("vault", "9999_future"), ("an_app_of_tomorrow", "0001_initial")):
        assert adapters.is_from_newer_app(applied | {unknown})


@pytest.mark.parametrize(
    ("before", "rev", "is_in_it"),
    [
        ({UUID(int=1)}, SEED_REV, True),  # a seeded row that was there, never edited
        ({UUID(int=1)}, UUID(int=9), True),
        ({UUID(int=2)}, SEED_REV, False),
        ({UUID(int=2)}, UUID(int=9), False),
        (None, SEED_REV, False),  # a new table: its starting rows…
        (None, UUID(int=9), True),  # …and what a migration moved there of the owner's
    ],
)
def test_what_only_a_migration_added_was_not_in_the_backup(
    before: set[UUID] | None, rev: UUID, is_in_it: bool
) -> None:
    record = {"model": "finance.category", "row": {"id": UUID(int=1), "rev": rev}}
    assert _was_in_backup(record, UUID(int=1), before=before) is is_in_it


@pytest.mark.django_db
def test_the_command_refuses_the_settings_of_the_app() -> None:
    """It would load the backup over the database in use. It does not even wait for one."""
    make_fiction("Còn đây")
    with pytest.raises(CommandError, match="chỉ để app tự dùng"):
        call_command("read_backup_copy")
    assert Entry.objects.count() == 1
