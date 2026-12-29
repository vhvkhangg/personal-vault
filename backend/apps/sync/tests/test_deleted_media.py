"""`sync.services.deleted_ids` and two-machine / backup-restore deletion of picture files
(docs/modules/media.md → Deleted for good; docs/modules/sync.md → A delete says what it took)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from hypothesis import HealthCheck, example, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from pytest_django.fixtures import Settings

from apps.fiction import services as fiction_services
from apps.fiction.tests.factories import make_fiction
from apps.media import adapters as media_adapters
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import drop_copies, picture_bytes, upload
from apps.sync import adapters as sync_adapters
from apps.sync import bundle, hooks, records, selectors, services
from apps.sync.models import (
    Conflict,
    ConflictKind,
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET, TwoMachines
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange, SyncOperation
from shared.ids import new_id
from tests.helpers import FakeClock

MEDIA_ENTITY = "media.media"
DAY = timedelta(days=1)


def _files(root: Path) -> set[str]:
    if not root.exists():
        return set()
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _paths(*rows: Media) -> set[str]:
    return {
        fn(row) for row in rows for fn in (media_services.original_path, media_services.small_path)
    }


def _seen(conflict: Conflict) -> services.Seen:
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    return services.Seen(
        here=detail.here_rev,
        there=detail.there_rev,
        new_here=detail.new_here_digest,
    )


def _opens(row: Media, *, color: str = "red") -> bool:
    expected = picture_bytes(color=color)
    original = media_services.read_picture(row.pk, mode=PRIVATE, small=False)
    small = media_services.read_picture(row.pk, mode=PRIVATE, small=True)
    return original.data == expected and small.data == media_adapters.small_picture(expected)


class _TwoPictureMachines:
    """Two machines sharing `PV-Sync` / `PV-Media`, each with its own local `DATA_DIR/media`."""

    def __init__(
        self,
        tmp_path: Path,
        settings: Settings,
        keys: FakeKeys,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self.settings = settings
        self.clock = FakeClock(NOW)
        monkeypatch.setattr(vault, "clock", self.clock)
        self.dirs = {"desktop": tmp_path / "desktop", "laptop": tmp_path / "laptop"}
        for path in self.dirs.values():
            path.mkdir()
        settings.DATA_DIR = self.dirs["desktop"]
        keys.set(SECRET)
        self.machines = TwoMachines(self.dirs["desktop"])

    def on(self, name: str) -> None:
        self.settings.DATA_DIR = self.dirs[name]
        self.machines.on(name)

    def local_media(self, name: str) -> Path:
        return self.dirs[name] / "media"

    def set_time(self, at: datetime) -> None:
        self.clock.current = at

    def sync_here(self, *, now: datetime | None = None) -> services.SyncResult:
        at = self.clock.current if now is None else now
        self.clock.current = at
        return services.sync_now(now=at)

    def sync_to(self, receiver: str, *, now: datetime | None = None) -> None:
        at = self.clock.current if now is None else now
        self.clock.current = at
        sender = "laptop" if receiver == "desktop" else "desktop"
        self.on(sender)
        services.sync_now(now=at)
        self.on(receiver)
        services.sync_now(now=at)

    def restore_desktop(self, backup_name: str, *, now: datetime | None = None) -> None:
        at = self.clock.current if now is None else now
        self.clock.current = at
        self.on("desktop")
        self.machines._save(self.machines.live)
        assert services.restore_backup(backup_name, now=at)
        self.machines._load(self.machines.live)


@pytest.fixture
def two_picture_machines(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_TwoPictureMachines, Path]:
    monkeypatch.setattr(media_adapters, "free_bytes", lambda path: 100 * 1024**3)
    return _TwoPictureMachines(tmp_path, settings, keys, monkeypatch), drive.parent / "PV-Media"


# --- `sync.services.deleted_ids` ------------------------------------------------------


@pytest.mark.django_db
def test_deleted_ids_final_rules_received_own_30_days_conflicts_and_present_owner() -> None:
    now = NOW + 35 * DAY
    received_id = new_id()
    replayed_own_id = new_id()
    own_30d_id = new_id()
    own_29d_id = new_id()
    own_unsent_id = new_id()
    own_no_bundle_old_id = new_id()
    own_took_30d_id = new_id()
    own_took_29d_id = new_id()
    received_took_id = new_id()
    replayed_took_id = new_id()
    conflict_direct_id = new_id()
    conflict_owner_took_id = new_id()
    present_owner_took_id = new_id()
    other_entity_same_id = new_id()
    upsert_only_id = new_id()
    unasked_deleted_id = new_id()
    unknown_id = new_id()

    # Received tombstone (not in own outbox): counts at once.
    Tombstone.objects.create(
        entity=MEDIA_ENTITY, entity_id=received_id, rev=new_id(), deleted_at=now, took=[]
    )
    # Replayed own delete: Tombstone shares (entity, id, rev) with own outbox (< 30d) -> NOT final.
    replayed_rev = new_id()
    Tombstone.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=replayed_own_id,
        rev=replayed_rev,
        deleted_at=now,
        took=[],
    )
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=replayed_own_id,
        base_rev=new_id(),
        rev=replayed_rev,
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 5 * DAY,
        bundle=2,
        took=[],
    )
    # Own tombstone carried by a bundle: 30 days ago counts, 29 days ago does not.
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=own_30d_id,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 30 * DAY,
        bundle=1,
        took=[],
    )
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=own_29d_id,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 29 * DAY,
        bundle=1,
        took=[],
    )
    # Unsent own tombstone: never final.
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=own_unsent_id,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=None,
        bundle=None,
        took=[],
    )
    # Marked `sent_at` 31 days ago WITHOUT a bundle (as `record_resolution` does): never final.
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=own_no_bundle_old_id,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 31 * DAY,
        bundle=None,
        took=[],
    )
    # Unasked final tombstone must not be returned.
    Tombstone.objects.create(
        entity=MEDIA_ENTITY, entity_id=unasked_deleted_id, rev=new_id(), deleted_at=now, took=[]
    )
    # Upsert only: never counts.
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=upsert_only_id,
        base_rev=None,
        rev=new_id(),
        operation=SyncOperation.UPSERT,
        sent_at=now - 31 * DAY,
        bundle=1,
    )
    # Own `took`: 30 days ago counts (owner absent), 29 days ago does not.
    SyncChange.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=new_id(),
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 30 * DAY,
        bundle=1,
        took=[
            {"entity": MEDIA_ENTITY, "id": str(own_took_30d_id), "rev": str(new_id())},
            {"entity": "people.credit", "id": str(other_entity_same_id), "rev": str(new_id())},
        ],
    )
    SyncChange.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=new_id(),
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 29 * DAY,
        bundle=1,
        took=[{"entity": MEDIA_ENTITY, "id": str(own_took_29d_id), "rev": str(new_id())}],
    )
    # Received `took`: counts at once (owner absent).
    Tombstone.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=new_id(),
        rev=new_id(),
        deleted_at=now,
        took=[{"entity": MEDIA_ENTITY, "id": str(received_took_id), "revs": [str(new_id())]}],
    )
    # Replayed own `took` (< 30d): NOT final.
    replayed_owner_id, replayed_owner_rev = new_id(), new_id()
    Tombstone.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=replayed_owner_id,
        rev=replayed_owner_rev,
        deleted_at=now,
        took=[{"entity": MEDIA_ENTITY, "id": str(replayed_took_id), "revs": [str(new_id())]}],
    )
    SyncChange.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=replayed_owner_id,
        base_rev=new_id(),
        rev=replayed_owner_rev,
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 5 * DAY,
        bundle=3,
        took=[{"entity": MEDIA_ENTITY, "id": str(replayed_took_id), "rev": str(new_id())}],
    )
    # Open conflict on the id itself blocks even a 31-day own tombstone or received tombstone.
    Tombstone.objects.create(
        entity=MEDIA_ENTITY, entity_id=conflict_direct_id, rev=new_id(), deleted_at=now, took=[]
    )
    Conflict.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=conflict_direct_id,
        kind=ConflictKind.DELETED_HERE,
        machine="laptop",
        sequence=1,
        incoming='{"operation":"upsert"}',
        detected_at=now - 31 * DAY,
    )
    # Open conflict on the owner blocks its `took`, even after 31 days.
    conflicted_owner_id = new_id()
    SyncChange.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=conflicted_owner_id,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 31 * DAY,
        bundle=1,
        took=[{"entity": MEDIA_ENTITY, "id": str(conflict_owner_took_id), "rev": str(new_id())}],
    )
    Conflict.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=conflicted_owner_id,
        kind=ConflictKind.DELETED_HERE,
        machine="laptop",
        sequence=1,
        incoming='{"operation":"upsert"}',
        detected_at=now - 31 * DAY,
    )
    # Present owner record (brought back!) blocks its `took`, even on a 31-day or received delete.
    present_story = make_fiction("Truyện đang có lại")
    SyncChange.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=present_story.pk,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=now - 31 * DAY,
        bundle=1,
        took=[{"entity": MEDIA_ENTITY, "id": str(present_owner_took_id), "rev": str(new_id())}],
    )
    Tombstone.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=present_story.pk,
        rev=new_id(),
        deleted_at=now,
        took=[{"entity": MEDIA_ENTITY, "id": str(present_owner_took_id), "revs": [str(new_id())]}],
    )
    # Another kind of record with the same id does not count for `media.media`.
    Tombstone.objects.create(
        entity="people.credit",
        entity_id=other_entity_same_id,
        rev=new_id(),
        deleted_at=now,
        took=[],
    )

    asked = [
        received_id,
        replayed_own_id,
        own_30d_id,
        own_29d_id,
        own_unsent_id,
        own_no_bundle_old_id,
        own_took_30d_id,
        own_took_29d_id,
        received_took_id,
        replayed_took_id,
        conflict_direct_id,
        conflict_owner_took_id,
        present_owner_took_id,
        other_entity_same_id,
        upsert_only_id,
        unknown_id,
    ]
    assert services.deleted_ids(MEDIA_ENTITY, asked, now=now) == {
        received_id,
        own_30d_id,
        own_took_30d_id,
        received_took_id,
    }


@pytest.mark.django_db
def test_deleted_ids_empty_question_asks_no_query(django_assert_num_queries: Any) -> None:
    with django_assert_num_queries(0):
        assert services.deleted_ids(MEDIA_ENTITY, [], now=NOW) == set()


# --- Review cases a-d: files never vanish while a delete can still be undone ----------


@pytest.mark.django_db(transaction=True)
def test_case_a_deleted_here_take_there_keeps_files_and_opens_on_both(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện ca a")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Laptop edits the story offline and pushes.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Sửa mới"})
    pair.sync_here()

    # Desktop purges the story, pushes, pulls laptop's edit -> DELETED_HERE conflict opens.
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here()
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_HERE,
        closed_at__isnull=True,
    )
    # Cleanup in the same tick must keep X's files everywhere.
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Owner chooses "Lấy bản máy kia" on desktop: story comes back, cleanup still keeps X's files
    # even before laptop resends X's row (and even 31 days later, because story S is here again).
    services.take_there(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    pair.set_time(NOW + 31 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Sync desktop -> laptop (closes DELETED_THERE and resends X) -> desktop.
    pair.sync_to("laptop", now=NOW + 31 * DAY)
    hooks.run_after_sync()
    pair.sync_to("desktop", now=NOW + 31 * DAY)
    hooks.run_after_sync()

    assert _opens(pic, color="red")
    pair.on("laptop")
    assert _opens(pic, color="red")


@pytest.mark.django_db(transaction=True)
def test_case_a_keep_here_on_desktop_clears_files_once_laptop_carries_it_out(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện giữ xóa")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Laptop edits the story offline and pushes.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Sửa"})
    pair.sync_here()

    # Desktop purges the story, syncs -> DELETED_HERE opens; desktop chooses "Giữ bản máy này".
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here()
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_HERE,
        closed_at__isnull=True,
    )
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    pair.sync_here()
    hooks.run_after_sync()
    # Desktop's own delete still waits 30 days.
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Laptop syncs and carries out desktop's resolution delete -> Drive & laptop clear at once.
    pair.on("laptop")
    pair.sync_here()
    assert not Media.objects.filter(pk=pic.pk).exists()
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("laptop")) == set()

    # Desktop's own copies stay on day 29 and go on day 30.
    pair.on("desktop")
    pair.set_time(NOW + 29 * DAY)
    hooks.run_after_sync()
    assert _files(pair.local_media("desktop")) == _paths(pic)
    pair.set_time(NOW + 30 * DAY)
    hooks.run_after_sync()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
def test_case_b_unsent_purge_keeps_files_so_backup_restore_opens_picture_on_both(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện chưa gửi")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    pair.on("desktop")
    backup = services.backup_now(now=NOW)
    # Purge without pushing, then run cleanup even 31 days later: unsent delete is never final.
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.set_time(NOW + 31 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Restore backup: nothing replays the unsent delete, so S and X live again and open on both.
    pair.restore_desktop(backup, now=NOW + 31 * DAY)
    assert Media.objects.filter(pk=pic.pk).exists()
    assert _opens(pic, color="red")
    pair.sync_to("laptop", now=NOW + 31 * DAY)
    assert _opens(pic, color="red")


@pytest.mark.django_db(transaction=True)
def test_case_c_laptop_without_local_copy_keeps_story_and_picture_opens_on_both(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện laptop chưa tải")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=NOW
    )
    pair.sync_to("laptop")
    # Laptop has no local copy of X yet!
    pair.on("laptop")
    drop_copies()
    assert _files(pair.local_media("laptop")) == set()
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Giữ lại"})

    # Desktop purges S, pushes, and runs cleanup immediately.
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here()
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)

    # Laptop pulls -> DELETED_THERE conflict opens -> laptop chooses "Giữ bản máy này".
    pair.on("laptop")
    pair.sync_here()
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_THERE,
        closed_at__isnull=True,
    )
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    # Picture opens on laptop from Drive (and gets kept), then syncs back to desktop.
    assert _opens(pic, color="blue")
    pair.sync_to("desktop")
    hooks.run_after_sync()
    assert _opens(pic, color="blue")
    pair.on("laptop")
    assert _opens(pic, color="blue")


@pytest.mark.django_db(transaction=True)
def test_case_d_laptop_kept_before_desktop_pulls_cleanup_keeps_files_and_both_open(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện chưa về desktop")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Laptop edits offline; desktop purges and pushes.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Bản giữ"})
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here()

    # Laptop pulls desktop's delete, gets DELETED_THERE, chooses "Giữ bản máy này".
    pair.on("laptop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_THERE,
        closed_at__isnull=True,
    )
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)

    # Desktop's cleanup runs FIRST before laptop's "keep" bundle arrives: Drive & desktop stay!
    pair.on("desktop")
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Laptop pushes its "keep" bundle; desktop pulls and applies -> picture opens on both machines.
    pair.sync_to("desktop")
    hooks.run_after_sync()
    assert _opens(pic, color="green")
    pair.on("laptop")
    assert _opens(pic, color="green")


# --- Plain delete, no other machine, both deleted, held delete, restore, 31d conflict -


@pytest.mark.django_db(transaction=True)
def test_plain_delete_laptop_clears_drive_and_own_desktop_clears_at_30_days(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story_a = make_fiction("Truyện xóa đồng bộ")
    story_b = make_fiction("Truyện giữ lại")
    [pic1, pic2] = media_services.add_media(
        story_a.pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color="red")), upload(data=picture_bytes(color="blue"))],
        now=NOW,
    )
    [kept, solo_gone] = media_services.add_media(
        story_b.pk,
        mode=PRIVATE,
        files=[
            upload(data=picture_bytes(color="green")),
            upload(data=picture_bytes(color="yellow")),
        ],
        now=NOW,
    )

    pair.sync_to("laptop")
    hooks.run_after_sync()
    all_files = _paths(pic1, pic2, kept, solo_gone)
    assert _files(pv_media) == all_files
    assert _files(pair.local_media("desktop")) == all_files
    assert _files(pair.local_media("laptop")) == all_files

    # Desktop purges story A and solo_gone, pushes at NOW, runs cleanup -> waits 30 days.
    pair.on("desktop")
    vault.trash_entry(story_a.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story_a.pk, mode=PRIVATE)
    media_services.trash_media(solo_gone.pk, mode=PRIVATE, now=NOW)
    media_services.purge_media(solo_gone.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)
    hooks.run_after_sync()
    assert _files(pv_media) == all_files
    assert _files(pair.local_media("desktop")) == all_files

    # Laptop carries out both deletes -> Drive's files and laptop's copies go at that clean-up.
    pair.on("laptop")
    pair.sync_here(now=NOW)
    assert not Media.objects.filter(pk__in=[pic1.pk, pic2.pk, solo_gone.pk]).exists()
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(kept)
    assert _files(pair.local_media("laptop")) == _paths(kept)

    # Desktop's own copies stay on day 29 and go 30 days after sending.
    pair.on("desktop")
    pair.set_time(NOW + 29 * DAY)
    hooks.run_after_sync()
    assert _files(pair.local_media("desktop")) == all_files
    pair.set_time(NOW + 30 * DAY)
    hooks.run_after_sync()
    assert _files(pair.local_media("desktop")) == _paths(kept)
    assert _files(pv_media) == _paths(kept)


@pytest.mark.django_db(transaction=True)
def test_no_other_machine_clears_drive_and_local_at_30_days_not_day_29(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện một máy")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)

    for at in (NOW, NOW + 29 * DAY, NOW + 30 * DAY - timedelta(seconds=1)):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == _paths(pic)
        assert _files(pair.local_media("desktop")) == _paths(pic)

    pair.set_time(NOW + 30 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
def test_deleted_on_both_machines_clears_files_on_both_at_once(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện hai máy cùng xóa")
    media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Both machines purge the story offline before syncing.
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.on("laptop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)

    # Desktop pushes, laptop syncs -> receives desktop's tombstone -> Drive & laptop clear at once.
    pair.sync_to("laptop", now=NOW)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("laptop")) == set()

    # Desktop pulls laptop's tombstone -> desktop's copies clear at once too.
    pair.on("desktop")
    pair.sync_here(now=NOW)
    hooks.run_after_sync()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
def test_delete_held_there_because_something_was_added_keeps_every_copy_there(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện xung đột ảnh")
    [pic1] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Laptop adds a second picture while offline.
    pair.on("laptop")
    [pic2] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=NOW
    )

    # Desktop purges the story, pushes, and runs cleanup (waits 30d: pic1 and pic2 both stay).
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic1, pic2)
    assert _files(pair.local_media("desktop")) == _paths(pic1)

    # Laptop syncs: delete is held as DELETED_WITH_NEW, so laptop keeps BOTH pic1 and pic2 copies.
    pair.on("laptop")
    pair.sync_here(now=NOW)
    assert Conflict.objects.filter(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_WITH_NEW,
        closed_at__isnull=True,
    ).exists()
    hooks.run_after_sync()
    assert _files(pair.local_media("laptop")) == _paths(pic1, pic2)
    assert _files(pv_media) == _paths(pic1, pic2)


@pytest.mark.django_db(transaction=True)
def test_restore_from_backup_before_delete_replays_own_delete_and_waits_again(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story_deleted = make_fiction("Truyện sẽ xóa")
    story_kept = make_fiction("Truyện còn mãi")
    [deleted_pic] = media_services.add_media(
        story_deleted.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    [kept_pic] = media_services.add_media(
        story_kept.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=NOW
    )
    pair.sync_here(now=NOW)
    backup_before = services.backup_now(now=NOW)

    # Desktop deletes story_deleted for good and pushes that bundle.
    vault.trash_entry(story_deleted.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story_deleted.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)

    # Desktop also adds a picture not pushed yet (files exist; row vanishes on restore).
    story_unpushed = make_fiction("Truyện chưa đẩy")
    [unpushed_pic] = media_services.add_media(
        story_unpushed.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))], now=NOW
    )

    # Restore 40 days later from the backup made before the delete: own bundle replays the delete.
    restored_at = NOW + 40 * DAY
    pair.restore_desktop(backup_before, now=restored_at)
    assert not Media.objects.filter(pk=deleted_pic.pk).exists()
    assert Media.objects.filter(pk=kept_pic.pk).exists()
    assert not Media.objects.filter(pk=unpushed_pic.pk).exists()

    # The replayed delete is still own, NOT received -> it waits 30 days again from `restored_at`!
    all_three = _paths(deleted_pic, kept_pic, unpushed_pic)
    for at in (restored_at, restored_at + 29 * DAY):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == all_three
        assert _files(pair.local_media("desktop")) == all_three

    # After 30 days from replay, ONLY `deleted_pic`'s files go; `kept_pic` and `unpushed_pic` stay.
    pair.set_time(restored_at + 30 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(kept_pic, unpushed_pic)
    assert _files(pair.local_media("desktop")) == _paths(kept_pic, unpushed_pic)


@pytest.mark.django_db(transaction=True)
def test_conflict_open_for_31_days_keeps_files(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện xung đột lâu")
    other = make_fiction("Truyện ảnh riêng xung đột lâu")
    [story_pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    [solo_pic] = media_services.add_media(
        other.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Laptop edits both the story and the standalone picture, and pushes.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Đổi"})
    media_services.set_primary(solo_pic.pk, mode=PRIVATE, primary=False)
    pair.sync_here(now=NOW)

    # Desktop purges both, syncs -> DELETED_HERE opens on both the story and the solo picture.
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    media_services.trash_media(solo_pic.pk, mode=PRIVATE, now=NOW)
    media_services.purge_media(solo_pic.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)
    assert Conflict.objects.filter(closed_at__isnull=True).count() == 2

    # Even 31 days later, while the conflicts stay open, every file stays in both homes.
    pair.set_time(NOW + 31 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(story_pic, solo_pic)
    assert _files(pair.local_media("desktop")) == _paths(story_pic, solo_pic)


# --- Round 2: newest own delete counts, delivery time and resends restart 30 days -----


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("after", ["no_laptop", "laptop_applies"])
def test_1a_conflict_confirmed_on_day_31_waits_30_days_from_new_answer(
    two_picture_machines: tuple[_TwoPictureMachines, Path], after: str
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện 1A ngày 31")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Day 0: laptop edits S offline and pushes; desktop purges S, pushes, pulls -> DELETED_HERE.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Sửa"})
    pair.sync_here(now=NOW)
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_HERE,
        closed_at__isnull=True,
    )

    # Day 31: owner confirms "Giữ bản máy này" (not sent yet) -> cleanup must NOT take day-0 row.
    day_31 = NOW + 31 * DAY
    pair.set_time(day_31)
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=day_31)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Day 31: desktop pushes the resolution bundle -> still waits on days 31 and 60!
    pair.sync_here(now=day_31)
    for at in (day_31, NOW + 60 * DAY):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == _paths(pic)
        assert _files(pair.local_media("desktop")) == _paths(pic)

    if after == "laptop_applies":
        # Laptop carries the resolution delete out on day 31 -> Drive and laptop clear at once.
        pair.on("laptop")
        pair.sync_here(now=day_31)
        assert not Media.objects.filter(pk=pic.pk).exists()
        hooks.run_after_sync()
        assert _files(pv_media) == set()
        assert _files(pair.local_media("laptop")) == set()
        # Desktop's own copies still wait until day 61.
        pair.on("desktop")
        pair.set_time(NOW + 60 * DAY)
        hooks.run_after_sync()
        assert _files(pair.local_media("desktop")) == _paths(pic)

    # Day 61 (30 days after day 31): desktop clears remaining files.
    pair.on("desktop")
    pair.set_time(NOW + 61 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
def test_1a_restore_before_second_answer_sent_then_take_there_opens_picture_on_both(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện 1A khôi phục")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Day 0: laptop edits S and pushes; desktop purges S, syncs -> DELETED_HERE opens.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Sửa"})
    pair.sync_here(now=NOW)
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)

    # Day 31: backup before answering; answer "Giữ bản máy này" (unsent); cleanup keeps files.
    day_31 = NOW + 31 * DAY
    backup_before_answer = services.backup_now(now=day_31)
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_HERE,
        closed_at__isnull=True,
    )
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=day_31)
    pair.set_time(day_31)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Restore backup made before the second answer was sent, then choose "Lấy bản máy kia".
    pair.restore_desktop(backup_before_answer, now=day_31)
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_HERE,
        closed_at__isnull=True,
    )
    services.take_there(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=day_31)
    pair.sync_to("laptop", now=day_31)
    hooks.run_after_sync()
    pair.sync_to("desktop", now=day_31)
    hooks.run_after_sync()

    assert _opens(pic, color="red")
    pair.on("laptop")
    assert _opens(pic, color="red")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("first_target", "second_target"),
    [("S", "S"), ("X", "X"), ("X", "S"), ("S", "X")],
)
def test_1b_second_purge_after_return_starts_30_days_anew(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
    first_target: str,
    second_target: str,
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện 1B xóa hai lần")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Day 0: laptop edits the first target offline; desktop purges it and pushes.
    pair.on("laptop")
    if first_target == "S":
        fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Giữ"})
    else:
        media_services.set_primary(pic.pk, mode=PRIVATE, primary=False)

    pair.on("desktop")
    if first_target == "S":
        vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
        vault.purge_entry(story.pk, mode=PRIVATE)
    else:
        media_services.trash_media(pic.pk, mode=PRIVATE, now=NOW)
        media_services.purge_media(pic.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)

    # Day 5: laptop pulls, keeps its version, and syncs it back to desktop.
    day_5 = NOW + 5 * DAY
    pair.on("laptop")
    services.pull(now=day_5)
    services.apply_received(now=day_5)
    conflict_entity = ENTRY_ENTITY if first_target == "S" else MEDIA_ENTITY
    conflict_id = story.pk if first_target == "S" else pic.pk
    conflict = Conflict.objects.get(
        entity=conflict_entity,
        entity_id=conflict_id,
        kind=ConflictKind.DELETED_THERE,
        closed_at__isnull=True,
    )
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=day_5)
    pair.sync_to("desktop", now=day_5)
    assert Media.objects.filter(pk=pic.pk).exists()

    # Day 40: desktop purges the second target (unsent, then pushed) -> nothing goes on day 40!
    day_40 = NOW + 40 * DAY
    pair.on("desktop")
    pair.set_time(day_40)
    if second_target == "S":
        vault.trash_entry(story.pk, mode=PRIVATE, now=day_40)
        vault.purge_entry(story.pk, mode=PRIVATE)
    else:
        media_services.trash_media(pic.pk, mode=PRIVATE, now=day_40)
        media_services.purge_media(pic.pk, mode=PRIVATE)
    # Unsent second purge: files stay on day 40.
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Sent on day 40: files still stay on day 40 and day 69, go on day 70.
    pair.sync_here(now=day_40)
    for at in (day_40, NOW + 69 * DAY):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == _paths(pic)
        assert _files(pair.local_media("desktop")) == _paths(pic)

    pair.set_time(NOW + 70 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("failure", ["write_refused", "crash_after_write"])
def test_2a_delayed_delivery_and_crash_after_write_count_30_days_from_delivery(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện 2A giao trễ")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_here(now=NOW)  # delivers bundle 1 cleanly

    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)

    # Day 0: write_new fails (either before writing, or after writing the file before commit).
    real_write_new = sync_adapters.SyncFolder.write_new

    def failing_write(self: sync_adapters.SyncFolder, name: str, data: bytes) -> None:
        if failure == "crash_after_write":
            real_write_new(self, name, data)
        raise OSError("synthetic Drive failure")

    monkeypatch.setattr(sync_adapters.SyncFolder, "write_new", failing_write)
    with pytest.raises(services.SyncFolderFailed):
        pair.sync_here(now=NOW)
    assert OutgoingBundle.objects.exists()

    # Day 31 BEFORE delivery succeeds: bundle still waits in OutgoingBundle -> files stay!
    day_31 = NOW + 31 * DAY
    pair.set_time(day_31)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Day 31: Drive works again -> waiting bundle finishes delivery -> sent_at becomes day 31!
    monkeypatch.setattr(sync_adapters.SyncFolder, "write_new", real_write_new)
    pair.sync_here(now=day_31)
    assert not OutgoingBundle.objects.exists()

    # Files stay on day 31 and day 60, and go on day 61 (30 days after delivery!).
    for at in (day_31, NOW + 60 * DAY):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == _paths(pic)
        assert _files(pair.local_media("desktop")) == _paths(pic)

    pair.set_time(NOW + 61 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("file_in_sync", [True, False])
def test_2b_restore_backup_holding_waiting_bundle_restarts_30_days(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
    drive: Path,
    file_in_sync: bool,
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện 2B khôi phục gói chờ")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_here(now=NOW)  # bundle 1

    # Purge and push bundle 2; `_deliver` backs up before write_new, holding OutgoingBundle(2).
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    seq = pair.sync_here(now=NOW).sent
    assert seq == 2
    backup_with_waiting = services.list_backups()[0].name

    if not file_in_sync:
        (drive / bundle.bundle_file_name("desktop", 2)).unlink()

    # Day 31: restore the backup holding OutgoingBundle(2).
    day_31 = NOW + 31 * DAY
    pair.restore_desktop(backup_with_waiting, now=day_31)

    # Immediately after restore (before next sync_now), files MUST stay!
    pair.set_time(day_31)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Next sync_now finishes delivery (or resends into a new bundle) at day 31 -> waits 30 days.
    pair.sync_here(now=day_31)
    for at in (day_31, NOW + 60 * DAY):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == _paths(pic)
        assert _files(pair.local_media("desktop")) == _paths(pic)

    pair.set_time(NOW + 61 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("desktop")) == set()


@pytest.mark.django_db(transaction=True)
def test_2b_laptop_asks_resend_on_day_20_restarts_30_days_from_day_20(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
    drive: Path,
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện 2B hỏi gửi lại")
    other = make_fiction("Truyện khác tạo khe")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Day 0: desktop purges story (bundle 2) and edits other (bundle 3); bundle 2 is lost!
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert pair.sync_here(now=NOW).sent == 2
    fiction_services.update_fiction(other.pk, mode=PRIVATE, now=NOW, changes={"review": "Sửa"})
    assert pair.sync_here(now=NOW).sent == 3
    (drive / bundle.bundle_file_name("desktop", 2)).unlink()

    # Day 20: laptop hits the gap at bundle 2, asks desktop to resend, and pushes its ask.
    day_20 = NOW + 20 * DAY
    pair.on("laptop")
    pair.sync_here(now=day_20)
    services.ask_resend(machine="desktop", sequence=2, now=day_20)
    pair.sync_here(now=day_20)

    # Day 20: desktop pulls laptop's ask, then pushes the replacement bundle (move_sent_changes).
    pair.on("desktop")
    pair.sync_here(now=day_20)  # receives ask (GiveUp open)
    pair.sync_here(now=day_20)  # sends replacement bundle with moved changes at day 20

    # Day 30 (30d after original day 0) and day 49 (29d after day 20): files MUST stay!
    for at in (NOW + 30 * DAY, NOW + 49 * DAY):
        pair.set_time(at)
        hooks.run_after_sync()
        assert _files(pv_media) == _paths(pic)
        assert _files(pair.local_media("desktop")) == _paths(pic)

    # Day 50 (30d after day 20 resend): files go!
    pair.set_time(NOW + 50 * DAY)
    hooks.run_after_sync()
    assert _files(pv_media) == set()
    assert _files(pair.local_media("desktop")) == set()


# --- Round 3: same-owner waiting delete, sync problem / unapplied bundle, atomicity ---


@pytest.mark.django_db(transaction=True)
def test_r3_1_second_purge_without_x_in_took_waits_and_laptop_keeps_both(
    two_picture_machines: tuple[_TwoPictureMachines, Path],
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện R3-1")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Day 0: laptop edits S offline and pushes; desktop purges S (took X), pushes, pulls edit.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Sửa"})
    pair.sync_here(now=NOW)
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_HERE,
        closed_at__isnull=True,
    )

    # Day 1: desktop answers "Lấy bản máy kia" bringing S back; laptop stays off so X is not here.
    day_1 = NOW + 1 * DAY
    services.take_there(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=day_1)
    pair.sync_here(now=day_1)
    assert not Media.objects.filter(pk=pic.pk).exists()

    # Day 32: desktop purges S again (its took has no X; unsent): day-0 delete must NOT clear X.
    day_32 = NOW + 32 * DAY
    pair.set_time(day_32)
    vault.trash_entry(story.pk, mode=PRIVATE, now=day_32)
    vault.purge_entry(story.pk, mode=PRIVATE)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Desktop pushes the day-32 purge; files still stay on day 32.
    pair.sync_here(now=day_32)
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Laptop syncs: X is new to the day-32 delete -> DELETED_WITH_NEW opens; laptop keeps both.
    pair.on("laptop")
    pair.sync_here(now=day_32)
    held = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_WITH_NEW,
        closed_at__isnull=True,
    )
    services.keep_here(held.pk, mode=PRIVATE, seen=_seen(held), now=day_32)
    pair.sync_to("desktop", now=day_32)
    hooks.run_after_sync()
    assert _opens(pic, color="red")
    pair.on("laptop")
    assert _opens(pic, color="red")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("blocker", ["sync_problem", "unapplied_bundle"])
def test_r3_2_sync_problem_or_unapplied_bundle_waits_on_day_35_until_applied(
    two_picture_machines: tuple[_TwoPictureMachines, Path], blocker: str
) -> None:
    pair, pv_media = two_picture_machines

    pair.on("desktop")
    story = make_fiction("Truyện R3-2")
    [pic] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=NOW
    )
    pair.sync_to("laptop")
    hooks.run_after_sync()

    # Day 0: laptop edits S offline; desktop purges S and pushes.
    pair.on("laptop")
    fiction_services.update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "Giữ"})
    pair.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pair.sync_here(now=NOW)

    # Day 5: laptop pulls, gets DELETED_THERE, answers "Giữ bản máy này" and pushes.
    day_5 = NOW + 5 * DAY
    pair.on("laptop")
    services.pull(now=day_5)
    services.apply_received(now=day_5)
    conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY,
        entity_id=story.pk,
        kind=ConflictKind.DELETED_THERE,
        closed_at__isnull=True,
    )
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=day_5)
    pair.sync_here(now=day_5)

    # Desktop returns on day 35 with either a sync problem or an unapplied received bundle.
    day_35 = NOW + 35 * DAY
    pair.on("desktop")
    pair.set_time(day_35)
    if blocker == "sync_problem":
        SyncProblem.objects.create(
            machine="desktop", kind=ProblemKind.FOLDER, sequence=None, seen_at=day_35
        )
    else:
        assert services.pull(now=day_35) >= 1
        assert ReceivedBundle.objects.filter(applied_at__isnull=True).exists()

    # Cleanup runs on day 35: own delete MUST NOT be final while blocked -> files stay!
    hooks.run_after_sync()
    assert _files(pv_media) == _paths(pic)
    assert _files(pair.local_media("desktop")) == _paths(pic)

    # Once the problem is gone and laptop's bundle is applied, the picture opens on both.
    if blocker == "sync_problem":
        SyncProblem.objects.all().delete()
    pair.sync_here(now=day_35)
    hooks.run_after_sync()
    assert _opens(pic, color="blue")
    pair.on("laptop")
    assert _opens(pic, color="blue")


@pytest.mark.django_db(transaction=True)
def test_r3_3_deleted_ids_reads_and_decides_inside_one_atomic_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seed a final own delete with `took` so every read, including `is_present`, runs.
    story_id, pic_id = new_id(), new_id()
    SyncChange.objects.create(
        entity=ENTRY_ENTITY,
        entity_id=story_id,
        base_rev=new_id(),
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        took=[{"entity": MEDIA_ENTITY, "id": str(pic_id), "rev": str(new_id())}],
        sent_at=NOW,
        bundle=1,
    )
    Machine.objects.create(name="desktop", sequence=1)
    day_30 = NOW + timedelta(days=30)

    # Empty question executes no query and opens no transaction.
    seen_empty: list[str] = []

    def watch_empty(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        seen_empty.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(watch_empty):
        assert services.deleted_ids(MEDIA_ENTITY, [], now=day_30) == set()
    assert seen_empty == []

    # Non-empty question runs every read and the decision inside one atomic transaction.
    begins = 0
    reads_in_atomic: list[bool] = []
    decision_in_atomic: list[bool] = []
    real_select = records._select_deleted_ids

    def spy_select(*args: Any, **kwargs: Any) -> set[UUID]:
        decision_in_atomic.append(connection.in_atomic_block)
        return real_select(*args, **kwargs)

    def watch(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        nonlocal begins
        head = sql.lstrip().upper()
        if head.startswith("BEGIN"):
            begins += 1
        else:
            reads_in_atomic.append(connection.in_atomic_block)
        return execute(sql, params, many, context)

    monkeypatch.setattr(records, "_select_deleted_ids", spy_select)
    with connection.execute_wrapper(watch):
        assert services.deleted_ids(MEDIA_ENTITY, [pic_id], now=day_30) == {pic_id}
    assert begins == 1
    assert reads_in_atomic
    assert all(reads_in_atomic)
    assert decision_in_atomic == [True]


# --- Property test on `deleted_ids` with multiple deletes per id ----------------------


@pytest.mark.django_db
@hypothesis_settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@example(
    has_sync_problem=False,
    has_unapplied_bundle=False,
    cases=[
        (
            False,
            [
                ("own_delivered", 60, False, False, False, False, True),
                ("own_unsent", 0, False, False, False, False, True),
            ],
        ),
        (
            False,
            [
                ("own_delivered", 60, True, False, False, False, True),
                ("own_waiting_bundle", 60, True, False, False, False, True),
            ],
        ),
        (
            False,
            [
                ("own_delivered", 60, False, False, False, False, True),
                ("own_replaced", 1, False, False, False, False, True),
            ],
        ),
        (
            False,
            [
                ("own_unsent", 0, False, False, False, False, True),
                ("received", 0, False, False, False, False, True),
            ],
        ),
        # Round 3 finding 1: same owner purged on day 0 (took X) and day 32 (took empty, waiting).
        (
            False,
            [
                ("own_delivered", 60, True, False, False, True, True),
                ("own_unsent", 0, True, False, False, True, False),
            ],
        ),
    ],
)
@example(
    # Round 3 finding 2: sync problem blocks own final delete, but received still counts.
    has_sync_problem=True,
    has_unapplied_bundle=False,
    cases=[
        (False, [("own_delivered", 60, False, False, False, False, True)]),
        (False, [("received", 0, False, False, False, False, True)]),
    ],
)
@example(
    # Round 3 finding 2: unapplied bundle blocks own final delete, but received still counts.
    has_sync_problem=False,
    has_unapplied_bundle=True,
    cases=[
        (False, [("own_delivered", 60, False, False, False, False, True)]),
        (False, [("received", 0, False, False, False, False, True)]),
    ],
)
@given(
    has_sync_problem=st.booleans(),
    has_unapplied_bundle=st.booleans(),
    cases=st.lists(
        st.tuples(
            st.booleans(),  # direct open conflict on id
            st.lists(
                st.tuples(
                    st.sampled_from(
                        [
                            "own_unsent",
                            "own_waiting_bundle",
                            "own_delivered",
                            "own_replaced",
                            "received",
                            "replayed_own",
                        ]
                    ),
                    st.sampled_from([0, 1, 29, 30, 31, 60]),  # age_days
                    st.booleans(),  # via_took
                    st.booleans(),  # owner_conflict (for via_took)
                    st.booleans(),  # owner_present (for via_took)
                    st.booleans(),  # same_owner (share one owner across deletes of this id)
                    st.booleans(),  # include_target_in_took (False = empty took on same owner)
                ),
                min_size=0,
                max_size=4,
            ),
        ),
        min_size=1,
        max_size=6,
    ),
)
def test_property_deleted_ids_multiple_deletes_matches_spec_oracle(
    has_sync_problem: bool,
    has_unapplied_bundle: bool,
    cases: list[tuple[bool, list[tuple[str, int, bool, bool, bool, bool, bool]]]],
) -> None:
    now = NOW + 100 * DAY
    SyncChange.objects.all().delete()
    Tombstone.objects.all().delete()
    Conflict.objects.all().delete()
    OutgoingBundle.objects.all().delete()
    SyncProblem.objects.all().delete()
    ReceivedBundle.objects.all().delete()
    Machine.objects.all().delete()
    services.set_machine_name("desktop")

    if has_sync_problem:
        SyncProblem.objects.create(
            machine="desktop", kind=ProblemKind.FOLDER, sequence=None, seen_at=now
        )
    if has_unapplied_bundle:
        ReceivedBundle.objects.create(
            machine="laptop", sequence=1, received_at=now, applied_at=None
        )
    own_blocked = has_sync_problem or has_unapplied_bundle

    asked: list[UUID] = []
    expected: set[UUID] = set()
    next_bundle = 1

    for idx, (direct_conflict, deletes) in enumerate(cases):
        target_id = new_id()
        asked.append(target_id)
        shared_absent_owner = new_id()
        if direct_conflict:
            Conflict.objects.create(
                entity=MEDIA_ENTITY,
                entity_id=target_id,
                kind=ConflictKind.DELETED_HERE,
                machine="laptop",
                sequence=1,
                incoming='{"operation":"upsert"}',
                detected_at=now - 40 * DAY,
            )

        has_received_final = False
        has_own_waiting_direct = False
        waiting_owners: set[tuple[str, UUID]] = set()
        final_own_direct = False
        final_own_took_owners: list[tuple[str, UUID]] = []
        conflicted_owners: set[tuple[str, UUID]] = set()
        present_owners: set[tuple[str, UUID]] = set()

        for (
            d_idx,
            (kind, age_days, via_took, owner_conflict, owner_present, same_owner, in_took),
        ) in enumerate(deletes):
            rec_entity = ENTRY_ENTITY if via_took else MEDIA_ENTITY
            if via_took and same_owner:
                rec_id = shared_absent_owner
                # Keep shared owner absent so same-owner tests exercise the waiting-owner rule.
                owner_present = False
            elif via_took and owner_present:
                rec_id = make_fiction(f"Truyện prop {idx}-{d_idx}").pk
                present_owners.add((ENTRY_ENTITY, rec_id))
            elif via_took:
                rec_id = new_id()
            else:
                rec_id = target_id

            if via_took and owner_conflict:
                conflicted_owners.add((ENTRY_ENTITY, rec_id))
                if not Conflict.objects.filter(
                    entity=ENTRY_ENTITY, entity_id=rec_id, closed_at__isnull=True
                ).exists():
                    Conflict.objects.create(
                        entity=ENTRY_ENTITY,
                        entity_id=rec_id,
                        kind=ConflictKind.DELETED_HERE,
                        machine="laptop",
                        sequence=1,
                        incoming='{"operation":"upsert"}',
                        detected_at=now - 40 * DAY,
                    )

            rev = new_id()
            carries_target = (not via_took) or in_took
            outbox_took_val = (
                [{"entity": MEDIA_ENTITY, "id": str(target_id), "rev": str(new_id())}]
                if (via_took and in_took)
                else []
            )
            tomb_took_val = (
                [{"entity": MEDIA_ENTITY, "id": str(target_id), "revs": [str(new_id())]}]
                if (via_took and in_took)
                else []
            )
            sent_time = now - age_days * DAY

            if kind == "own_unsent":
                SyncChange.objects.create(
                    entity=rec_entity,
                    entity_id=rec_id,
                    base_rev=new_id(),
                    rev=rev,
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=None,
                    bundle=None,
                    took=outbox_took_val,
                )
                waiting_owners.add((rec_entity, rec_id))
                if carries_target:
                    has_own_waiting_direct = True
            elif kind == "own_waiting_bundle":
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=rec_entity,
                    entity_id=rec_id,
                    base_rev=new_id(),
                    rev=rev,
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=sent_time,
                    bundle=seq,
                    took=outbox_took_val,
                )
                OutgoingBundle.objects.create(sequence=seq, data=b"x", created_at=sent_time)
                waiting_owners.add((rec_entity, rec_id))
                if carries_target:
                    has_own_waiting_direct = True
            elif kind == "own_delivered":
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=rec_entity,
                    entity_id=rec_id,
                    base_rev=new_id(),
                    rev=rev,
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=sent_time,
                    bundle=seq,
                    took=outbox_took_val,
                )
                if age_days < 30:
                    waiting_owners.add((rec_entity, rec_id))
                    if carries_target:
                        has_own_waiting_direct = True
                elif carries_target:
                    if via_took:
                        final_own_took_owners.append((rec_entity, rec_id))
                    else:
                        final_own_direct = True
            elif kind == "own_replaced":
                SyncChange.objects.create(
                    entity=rec_entity,
                    entity_id=rec_id,
                    base_rev=new_id(),
                    rev=rev,
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=sent_time,
                    bundle=None,
                    took=outbox_took_val,
                )
            elif kind == "received":
                if not Tombstone.objects.filter(entity=rec_entity, entity_id=rec_id).exists():
                    Tombstone.objects.create(
                        entity=rec_entity,
                        entity_id=rec_id,
                        rev=rev,
                        deleted_at=sent_time,
                        took=tomb_took_val,
                    )
                    if carries_target and (
                        not via_took
                        or (
                            (rec_entity, rec_id) not in conflicted_owners
                            and (rec_entity, rec_id) not in present_owners
                        )
                    ):
                        has_received_final = True
            elif kind == "replayed_own":
                seq = next_bundle
                next_bundle += 1
                if not Tombstone.objects.filter(entity=rec_entity, entity_id=rec_id).exists():
                    Tombstone.objects.create(
                        entity=rec_entity,
                        entity_id=rec_id,
                        rev=rev,
                        deleted_at=sent_time,
                        took=tomb_took_val,
                    )
                    SyncChange.objects.create(
                        entity=rec_entity,
                        entity_id=rec_id,
                        base_rev=new_id(),
                        rev=rev,
                        operation=SyncOperation.TOMBSTONE,
                        sent_at=sent_time,
                        bundle=seq,
                        took=outbox_took_val,
                    )
                    if age_days < 30:
                        waiting_owners.add((rec_entity, rec_id))
                        if carries_target:
                            has_own_waiting_direct = True
                    elif carries_target:
                        if via_took:
                            final_own_took_owners.append((rec_entity, rec_id))
                        else:
                            final_own_direct = True

        # Re-evaluate received_final against final conflicted_owners (shared owner may get a
        # conflict on a later delete in the loop):
        # Note: if a received delete ran on shared_absent_owner and a later delete added a conflict
        # on shared_absent_owner, account for it cleanly by checking all received rows after loop.
        has_own_final = final_own_direct or any(
            owner not in conflicted_owners
            and owner not in present_owners
            and owner not in waiting_owners
            for owner in final_own_took_owners
        )
        # Recompute received final cleanly after all conflicts on shared_absent_owner are placed.
        has_received_final = False
        for owner_entity, owner_id, rev, took in Tombstone.objects.values_list(
            "entity", "entity_id", "rev", "took"
        ):
            if SyncChange.objects.filter(
                operation=SyncOperation.TOMBSTONE,
                entity=owner_entity,
                entity_id=owner_id,
                rev=rev,
            ).exists():
                continue
            direct_match = owner_entity == MEDIA_ENTITY and owner_id == target_id
            took_match = (
                (owner_entity, owner_id) not in conflicted_owners
                and (owner_entity, owner_id) not in present_owners
                and any(
                    e["entity"] == MEDIA_ENTITY and e["id"] == str(target_id) for e in (took or [])
                )
            )
            if direct_match or took_match:
                has_received_final = True

        if not direct_conflict and (
            has_received_final or (not own_blocked and has_own_final and not has_own_waiting_direct)
        ):
            expected.add(target_id)

    assert services.deleted_ids(MEDIA_ENTITY, asked, now=now) == expected
