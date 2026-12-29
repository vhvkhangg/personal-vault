"""Delete lists (pre9-9, S3 of sync-safety.md, C1): a delete names what it took so a
record added or edited only on the other machine never vanishes in silence."""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django.fixtures import Settings

from apps.fiction import services as fiction_services
from apps.fiction.models import Chapter, Fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.tests.factories import make_film
from apps.location.models import Ward
from apps.location.tests.factories import make_place
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.models import ContentType, Media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.people import services as people
from apps.people.models import Account, Credit, CreditRole, PersonRole
from apps.people.tests.factories import make_person
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import (
    AppliedChange,
    Conflict,
    ConflictClosed,
    ConflictKind,
    Machine,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import (
    LAPTOP_ID,
    NOW,
    PRIVATE,
    SECRET,
    TwoMachines,
    deliver,
    item,
    record_now,
    snapshot,
    with_rev,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, EntryTag, NameLanguage, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PUBLIC = PrivacyMode.PUBLIC
MEDIA_ENTITY = "media.media"
CREDIT_ENTITY = "people.credit"


def _save_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as out:
        connection.ensure_connection()
        assert connection.connection is not None
        connection.connection.backup(out)


def _load_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as src:
        connection.ensure_connection()
        assert connection.connection is not None
        src.backup(connection.connection)


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


@pytest.fixture
def two_machines(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> tuple[Path, Path, Path]:
    """Two isolated SQLite snapshots sharing `drive`: (drive, desktop_db, laptop_db)."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    keys.set(SECRET)
    desktop_db = data_dir / "vault.sqlite3"
    laptop_db = tmp_path / "laptop.sqlite3"
    services.set_machine_name("laptop")
    Machine.objects.update(machine_id=LAPTOP_ID)
    _save_db(laptop_db)
    Machine.objects.all().delete()
    services.set_machine_name("desktop")
    _save_db(desktop_db)
    return drive, desktop_db, laptop_db


def _switch(from_db: Path, to_db: Path) -> None:
    _save_db(from_db)
    _load_db(to_db)


def _open_conflict(entity_id: UUID) -> Conflict:
    return Conflict.objects.get(entity_id=entity_id, closed_at__isnull=True)


def _seen(conflict: Conflict) -> services.Seen:
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    return services.Seen(
        here=detail.here_rev,
        there=detail.there_rev,
        new_here=detail.new_here_digest,
    )


def _private_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _form(conflict: Conflict, **extra: str) -> dict[str, str]:
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    return {
        "here_rev": "" if detail.here_rev is None else str(detail.here_rev),
        "there_rev": str(detail.there_rev),
        "new_here": detail.new_here_digest,
        **extra,
    }


def _sent_bundle(drive: Path, machine: str, sequence: int) -> bundle.Bundle:
    path = drive / bundle.bundle_file_name(machine, sequence)
    return bundle.read_bundle(path.read_bytes(), secret=SECRET)


# --- 1. Delete held when this machine has new/edited attached records ----------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("case", ["unsent", "sent_not_received", "edited_both_knew"])
@pytest.mark.parametrize("resolution", ["keep", "take", "delete_by_hand"])
def test_peer_story_delete_with_new_or_edited_image_is_held_and_resolves(
    two_machines: tuple[Path, Path, Path], case: str, resolution: str
) -> None:
    _, desktop_db, laptop_db = two_machines

    # Shared starting state: a public story (and an image for edited_both_knew).
    story = make_fiction("Truyện có ảnh mới CANARY-PRIVATE")
    if case == "edited_both_knew":
        [photo] = media_services.add_media(
            story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
        )
    else:
        photo = None
    assert services.sync_now(now=NOW).sent == 1

    # Laptop syncs to match desktop, then deletes the story offline.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop offline: adds a new image (unsent or sent) or edits the shared image.
    _switch(laptop_db, desktop_db)
    if case == "edited_both_knew":
        assert photo is not None
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
        assert services.push(now=NOW) == 2
    else:
        [photo] = media_services.add_media(
            story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
        )
        if case == "sent_not_received":
            assert services.push(now=NOW) == 2

    # For sent cases, laptop receives desktop's image before desktop resolves.
    if case in {"sent_not_received", "edited_both_knew"}:
        _switch(desktop_db, laptop_db)
        assert services.sync_now(now=NOW).applied == 1
        expected_laptop_kind = (
            ConflictKind.MISSING_LINK if case == "sent_not_received" else ConflictKind.NEVER_HERE
        )
        assert _open_conflict(photo.pk).kind == expected_laptop_kind
        _switch(laptop_db, desktop_db)

    # Desktop pulls and applies laptop's delete: held, and both records stay as they are.
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    conflict = _open_conflict(story.pk)
    assert conflict.kind == ConflictKind.DELETED_WITH_NEW
    assert Entry.objects.filter(pk=story.pk).exists()
    assert Media.objects.filter(pk=photo.pk).exists()
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    shown = [shown.pk for shown in media_selectors.list_media(story.pk, mode=PUBLIC)]
    assert shown == [photo.pk]

    if resolution == "keep":
        services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
        assert services.sync_now(now=NOW).sent is not None
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()

        _switch(desktop_db, laptop_db)
        services.sync_now(now=NOW)
        assert Entry.objects.filter(pk=story.pk).exists()
        assert Media.objects.filter(pk=photo.pk).exists()
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()

        _switch(laptop_db, desktop_db)
        services.sync_now(now=NOW)
        assert Entry.objects.filter(pk=story.pk).exists()
        assert Media.objects.filter(pk=photo.pk).exists()
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()

    elif resolution == "take":
        services.take_there(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
        assert not Entry.objects.filter(pk=story.pk).exists()
        assert not Media.objects.filter(pk=photo.pk).exists()
        assert services.sync_now(now=NOW).sent is not None
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()

        _switch(desktop_db, laptop_db)
        services.sync_now(now=NOW)
        assert not Entry.objects.filter(pk=story.pk).exists()
        assert not Media.objects.filter(pk=photo.pk).exists()
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        if case in {"sent_not_received", "edited_both_knew"}:
            closed = Conflict.objects.get(entity_id=photo.pk)
            assert closed.closed_how == ConflictClosed.RESOLVED_THERE

    else:  # delete_by_hand
        media_services.trash_media(photo.pk, mode=PRIVATE, now=NOW)
        media_services.purge_media(photo.pk, mode=PRIVATE)
        services.sync_now(now=NOW)
        assert not Entry.objects.filter(pk=story.pk).exists()
        assert not Media.objects.filter(pk=photo.pk).exists()
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        _switch(desktop_db, laptop_db)
        services.sync_now(now=NOW)
        assert not Entry.objects.filter(pk=story.pk).exists()
        assert not Media.objects.filter(pk=photo.pk).exists()
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db
def test_peer_resolution_closing_deleted_with_new_resends_dependents(desktop: Path) -> None:
    story = make_fiction("Truyện gửi lại ảnh khi máy kia giải quyết CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    gone = item(
        ENTRY_ENTITY,
        story.pk,
        base=story.rev,
        rev=new_id(),
        record=None,
        operation="tombstone",
        took=[],
    )
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_WITH_NEW
    SyncChange.objects.update(sent_at=NOW)

    # Laptop brings the story back based on this machine's rev.
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    back_rev = new_id()
    saved["entry"]["rating"] = 8
    deliver(
        desktop,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story.rev,
                rev=back_rev,
                record=with_rev(saved, back_rev),
            )
        ],
    )
    services.apply_received(now=NOW)

    conflict = Conflict.objects.get(entity_id=story.pk)
    assert conflict.closed_how == ConflictClosed.RESOLVED_THERE
    [resent] = SyncChange.objects.filter(entity_id=photo.pk, sent_at__isnull=True)
    assert (resent.entity, resent.base_rev, resent.rev) == (MEDIA_ENTITY, None, photo.rev)


# --- 2. Shared images and edits on laptop before delete apply cleanly ----------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("edited_on_laptop", [False, True])
def test_delete_of_story_with_image_both_know_or_edited_on_laptop_applies(
    two_machines: tuple[Path, Path, Path], edited_on_laptop: bool
) -> None:
    _, desktop_db, laptop_db = two_machines

    story = make_fiction("Truyện hai máy đều biết ảnh")
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    assert services.sync_now(now=NOW).sent == 1

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    if edited_on_laptop:
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)  # never pushed
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1

    _switch(laptop_db, desktop_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.exists()


# --- 3. Same-bundle ordering applies without a hold ----------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("story_first", [False, True])
def test_image_and_story_deleted_in_one_bundle_apply_without_a_hold(
    desktop: Path, story_first: bool
) -> None:
    story = make_fiction("Truyện và ảnh xóa cùng gói")
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    photo_del = item(
        MEDIA_ENTITY, photo.pk, base=photo.rev, rev=new_id(), record=None,
        operation="tombstone", took=[],
    )  # fmt: skip
    story_del = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
        operation="tombstone", took=[],
    )  # fmt: skip
    items = [story_del, photo_del] if story_first else [photo_del, story_del]
    deliver(desktop, items)
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("story_first", [False, True])
def test_image_moved_to_another_entry_and_old_story_deleted_in_one_bundle(
    desktop: Path, story_first: bool
) -> None:
    old_story = make_fiction("Truyện cũ")
    new_story = make_fiction("Truyện mới")
    [photo] = media_services.add_media(
        old_story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())]
    )
    moved_record = record_now(MEDIA_ENTITY, photo.pk)
    assert moved_record is not None
    moved_rev = new_id()
    moved_record["row"]["entry_id"] = new_story.pk
    photo_move = item(
        MEDIA_ENTITY, photo.pk, base=photo.rev, rev=moved_rev,
        record=with_rev(moved_record, moved_rev),
    )  # fmt: skip
    story_del = item(
        ENTRY_ENTITY, old_story.pk, base=old_story.rev, rev=new_id(), record=None,
        operation="tombstone", took=[],
    )  # fmt: skip
    items = [story_del, photo_move] if story_first else [photo_move, story_del]
    deliver(desktop, items)
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=old_story.pk).exists()
    assert Media.objects.get(pk=photo.pk).entry_id == new_story.pk
    assert not Conflict.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("reverse_order", [False, True])
def test_both_ends_of_a_credit_deleted_in_one_bundle_in_either_order(
    desktop: Path, reverse_order: bool
) -> None:
    story = make_fiction("Truyện hai đầu")
    author = make_person("Tác giả")
    credit = people.add_credit(story.pk, mode=PRIVATE, person_id=author.pk, role=CreditRole.AUTHOR)
    del_story = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None, operation="tombstone",
        took=[{"entity": CREDIT_ENTITY, "id": str(credit.pk), "revs": [str(credit.rev)]}],
    )  # fmt: skip
    del_author = item(
        ENTRY_ENTITY, author.pk, base=author.rev, rev=new_id(), record=None,
        operation="tombstone", took=[],
    )  # fmt: skip
    items = [del_author, del_story] if reverse_order else [del_story, del_author]
    deliver(desktop, items)
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk__in=[story.pk, author.pk]).exists()
    assert not Credit.objects.filter(pk=credit.pk).exists()
    assert not Conflict.objects.exists()


# --- 4. Links only emptied: tag deleted / account holder deleted ---------------------


@pytest.mark.django_db(transaction=True)
def test_tag_deleted_on_laptop_while_entries_edited_and_tagged_here_has_no_conflict(
    two_machines: tuple[Path, Path, Path],
) -> None:
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm thử xóa tag")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag Sẽ Xóa")
    edited = make_fiction("Truyện sửa đồng thời")
    tagged_only_here = make_fiction("Truyện gắn tag ở đây")
    vault.tag_entry(edited.pk, tag.pk, mode=PRIVATE, now=T0)
    assert services.sync_now(now=NOW).sent == 1

    # Laptop syncs, then deletes the tag offline.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.delete_tag(tag.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop offline: edits the tagged entry AND tags the second entry.
    _switch(laptop_db, desktop_db)
    vault.set_rating(edited.pk, mode=PRIVATE, rating=9, now=NOW)
    vault.tag_entry(tagged_only_here.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    assert not Conflict.objects.exists()
    assert not Tag.objects.filter(pk=tag.pk).exists()
    assert Entry.objects.get(pk=edited.pk).rating == 9
    assert not EntryTag.objects.filter(entry_id__in=[edited.pk, tagged_only_here.pk]).exists()

    # Laptop syncs desktop's bundle: no conflict, keeps edit, loses tag.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Conflict.objects.exists()
    assert not Tag.objects.filter(pk=tag.pk).exists()
    assert Entry.objects.get(pk=edited.pk).rating == 9
    assert not EntryTag.objects.filter(entry_id__in=[edited.pk, tagged_only_here.pk]).exists()


@pytest.mark.django_db(transaction=True)
def test_account_given_a_holder_deleted_on_laptop_has_no_conflict_on_either_machine(
    two_machines: tuple[Path, Path, Path],
) -> None:
    _, desktop_db, laptop_db = two_machines

    platform = people.create_platform(name="Nền tảng thử")
    person = make_person("Chủ tài khoản sẽ xóa")
    account = people.create_account(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Kênh thử", NameLanguage.VI)],
        platform_id=platform.pk,
        identity=people.AccountIdentity(handle="kenh_thu"),
    )
    assert services.sync_now(now=NOW).sent == 1

    # Laptop deletes the person offline.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.trash_entry(person.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(person.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop assigns that person as the account's holder and changes a note.
    _switch(laptop_db, desktop_db)
    people.update_account(
        account.pk, mode=PRIVATE, now=NOW, changes={"person": person.pk, "note": "Ghi chú mới"}
    )
    assert services.sync_now(now=NOW).sent == 2
    assert not Conflict.objects.exists()
    here_account = Account.objects.get(pk=account.pk)
    assert (here_account.holder_id, here_account.note) == (None, "Ghi chú mới")

    # Laptop applies desktop's account update without conflict.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Conflict.objects.exists()
    there_account = Account.objects.get(pk=account.pk)
    assert (there_account.holder_id, there_account.note) == (None, "Ghi chú mới")
    assert there_account.rev == here_account.rev


# --- 5. Restore after tag/holder delete when peer kept it ----------------------------


@pytest.mark.django_db(transaction=True)
def test_restore_after_tag_delete_when_peer_kept_tag_preserves_tag_on_both_machines(
    two_machines: tuple[Path, Path, Path],
) -> None:
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm khôi phục")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag Giữ Lại")
    story = make_fiction("Truyện gắn lại tag")
    assert services.sync_now(now=NOW).sent == 1

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag Đổi Tên")  # offline edit on laptop

    # Desktop deletes tag, pushes, and backs up while tag is deleted here.
    _switch(laptop_db, desktop_db)
    vault.delete_tag(tag.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    backup_name = services.backup_now(now=NOW)

    # Laptop receives delete -> conflict -> keeps the tag and pushes it back.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    tag_conflict = _open_conflict(tag.pk)
    services.keep_here(tag_conflict.pk, mode=PRIVATE, seen=_seen(tag_conflict), now=NOW)
    assert services.sync_now(now=NOW).sent is not None

    # Desktop pulls the restored tag, tags the story, and pushes.
    _switch(laptop_db, desktop_db)
    assert services.sync_now(now=NOW).applied >= 1
    assert Tag.objects.filter(pk=tag.pk).exists()
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert services.sync_now(now=NOW).sent == 3
    _save_db(desktop_db)

    # Desktop restores the backup taken right after the tag delete.
    assert services.restore_backup(backup_name, now=NOW)
    _load_db(desktop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()

    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_restore_after_holder_delete_when_peer_kept_holder_preserves_holder_on_both(
    two_machines: tuple[Path, Path, Path],
) -> None:
    _, desktop_db, laptop_db = two_machines

    platform = people.create_platform(name="Nền tảng khôi phục")
    person = make_person("Người giữ lại")
    account = people.create_account(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Tài khoản khôi phục", NameLanguage.VI)],
        platform_id=platform.pk,
        identity=people.AccountIdentity(handle="kh_holder"),
    )
    assert services.sync_now(now=NOW).sent == 1

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.set_rating(person.pk, mode=PRIVATE, rating=6, now=NOW)

    _switch(laptop_db, desktop_db)
    vault.trash_entry(person.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(person.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    backup_name = services.backup_now(now=NOW)

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    person_conflict = _open_conflict(person.pk)
    services.keep_here(person_conflict.pk, mode=PRIVATE, seen=_seen(person_conflict), now=NOW)
    assert services.sync_now(now=NOW).sent is not None

    _switch(laptop_db, desktop_db)
    assert services.sync_now(now=NOW).applied >= 1
    people.update_account(account.pk, mode=PRIVATE, now=NOW, changes={"person": person.pk})
    assert services.sync_now(now=NOW).sent == 3
    _save_db(desktop_db)

    assert services.restore_backup(backup_name, now=NOW)
    _load_db(desktop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Account.objects.get(pk=account.pk).holder_id == person.pk

    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Account.objects.get(pk=account.pk).holder_id == person.pk


# --- 6. Two deletes of one record with different lists -------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_deletes_with_different_lists_resend_and_send_back_carry_current_list(
    two_machines: tuple[Path, Path, Path],
) -> None:
    drive, desktop_db, laptop_db = two_machines

    # Delete 1 on desktop: takes photo_a.
    story = make_fiction("Truyện xóa hai lần")
    [photo_a] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))]
    )
    assert services.sync_now(now=NOW).sent == 1

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)  # so laptop can bring it back

    _switch(laptop_db, desktop_db)
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2  # delete 1: took [photo_a]

    # Laptop brings story back, removes photo_a, adds photo_b.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    conflict = _open_conflict(story.pk)
    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    media_services.trash_media(photo_a.pk, mode=PRIVATE, now=NOW)
    media_services.purge_media(photo_a.pk, mode=PRIVATE)
    [photo_b] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))]
    )
    assert services.sync_now(now=NOW).sent is not None

    # Desktop gets story + photo_b, deletes story again (delete 2: took [photo_b]).
    _switch(laptop_db, desktop_db)
    assert services.sync_now(now=NOW).applied >= 1
    assert not Media.objects.filter(pk=photo_a.pk).exists()
    assert Media.objects.filter(pk=photo_b.pk).exists()
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    delete2_seq = services.sync_now(now=NOW).sent
    assert delete2_seq == 3

    # Resend from bundle 2 on desktop: must carry photo_b, NEVER photo_a.
    deliver(drive, [], asks={"desktop": 2})
    resend_seq = services.sync_now(now=NOW).sent
    assert resend_seq == 4
    resent_story = next(
        c for c in _sent_bundle(drive, "desktop", resend_seq).changes if c["id"] == str(story.pk)
    )
    assert resent_story["operation"] == "tombstone"
    assert [entry["id"] for entry in resent_story["took"]] == [str(photo_b.pk)]


@pytest.mark.django_db
def test_send_back_uses_sync_tombstone_before_older_outbox_and_keeps_received_revs(
    desktop: Path,
) -> None:
    # Local delete 1 in outbox took photo_a.
    story = make_fiction("Truyện send-back")
    [photo_a] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))]
    )
    story_saved = record_now(ENTRY_ENTITY, story.pk)
    assert story_saved is not None
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.push(now=NOW) == 1
    old_tombstone_rev = (
        SyncChange.objects.filter(entity_id=story.pk, operation="tombstone").latest("id").rev
    )

    # Laptop restores story, adds photo_b, then deletes story (carrying an extra unseen rev).
    restored_rev = new_id()
    extra_rev = new_id()
    photo_b_id = new_id()
    photo_b_rev = new_id()
    delete2_rev = new_id()
    deliver(
        desktop,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=old_tombstone_rev,
                rev=restored_rev,
                record=with_rev(story_saved, restored_rev),
            )
        ],
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=restored_rev,
                rev=delete2_rev,
                record=None,
                operation="tombstone",
                took=[
                    {
                        "entity": MEDIA_ENTITY,
                        "id": str(photo_b_id),
                        "revs": sorted([str(extra_rev), str(photo_b_rev)]),
                    }
                ],
            )
        ],
    )
    assert services.apply_received(now=NOW) == 2
    assert Tombstone.objects.get(entity_id=story.pk).rev == delete2_rev

    # Laptop declares gives_up=2 -> desktop sends back what it applied from laptop bundle 2.
    deliver(desktop, [], gives_up=2)
    assert services.apply_received(now=NOW) == 1
    sent_seq = services.push(now=NOW)
    assert sent_seq == 2
    [sent_story] = [
        c for c in _sent_bundle(desktop, "desktop", sent_seq).changes if c["id"] == str(story.pk)
    ]
    assert sent_story["rev"] == str(delete2_rev)
    assert sent_story["took"] == [
        {
            "entity": MEDIA_ENTITY,
            "id": str(photo_b_id),
            "revs": sorted([str(extra_rev), str(photo_b_rev)]),
        }
    ]
    assert str(photo_a.pk) not in json.dumps(sent_story["took"])


@pytest.mark.django_db
def test_keep_here_of_absent_record_reuses_current_tombstone_list(desktop: Path) -> None:
    story = make_fiction("Truyện giữ xóa vắng mặt")
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    base_rev = story.rev
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.push(now=NOW) == 1

    edit_rev = new_id()
    saved["entry"]["rating"] = 7
    deliver(
        desktop,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=base_rev,
                rev=edit_rev,
                record=with_rev(saved, edit_rev),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    conflict = _open_conflict(story.pk)
    assert conflict.kind == ConflictKind.DELETED_HERE

    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    sent_seq = services.push(now=NOW)
    assert sent_seq == 2
    [sent] = [
        c for c in _sent_bundle(desktop, "desktop", sent_seq).changes if c["id"] == str(story.pk)
    ]
    assert sent["operation"] == "tombstone"
    assert [entry["id"] for entry in sent["took"]] == [str(photo.pk)]
    assert str(photo.rev) in sent["took"][0]["revs"]


@pytest.mark.django_db
def test_keep_here_of_absent_record_reuses_sync_tombstone_over_older_outbox(
    desktop: Path,
) -> None:
    # Outbox has older T1 (took photo_a); sync.Tombstone has current T2 (took photo_b).
    story = make_fiction("Truyện giữ xóa từ Tombstone")
    [photo_a] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="red"))]
    )
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.push(now=NOW) == 1
    t1_rev = SyncChange.objects.filter(entity_id=story.pk, operation="tombstone").latest("id").rev

    restored_rev, delete2_rev, edit_rev = new_id(), new_id(), new_id()
    photo_b_id, photo_b_rev, photo_b_old = new_id(), new_id(), new_id()
    deliver(
        desktop,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=t1_rev,
                rev=restored_rev,
                record=with_rev(saved, restored_rev),
            )
        ],
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=restored_rev,
                rev=delete2_rev,
                record=None,
                operation="tombstone",
                took=[
                    {
                        "entity": MEDIA_ENTITY,
                        "id": str(photo_b_id),
                        "revs": sorted([str(photo_b_old), str(photo_b_rev)]),
                    }
                ],
            )
        ],
    )
    assert services.apply_received(now=NOW) == 2

    # Peer sends an edit based on restored_rev -> DELETED_HERE conflict against T2.
    saved["entry"]["rating"] = 6
    deliver(
        desktop,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=restored_rev,
                rev=edit_rev,
                record=with_rev(saved, edit_rev),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    conflict = _open_conflict(story.pk)
    assert conflict.kind == ConflictKind.DELETED_HERE

    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    sent_seq = services.push(now=NOW)
    assert sent_seq == 2
    [sent] = [
        c for c in _sent_bundle(desktop, "desktop", sent_seq).changes if c["id"] == str(story.pk)
    ]
    assert sent["operation"] == "tombstone"
    assert sent["took"] == [
        {
            "entity": MEDIA_ENTITY,
            "id": str(photo_b_id),
            "revs": sorted([str(photo_b_old), str(photo_b_rev)]),
        }
    ]
    assert str(photo_a.pk) not in json.dumps(sent["took"])


@pytest.mark.django_db
def test_keep_here_of_never_here_record_writes_empty_took_list(desktop: Path) -> None:
    story = make_fiction("Truyện chưa từng có")
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    rev = new_id()
    Entry.objects.filter(pk=story.pk).delete()
    SyncChange.objects.filter(entity_id=story.pk).delete()
    deliver(
        desktop,
        [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=rev, record=with_rev(saved, rev))],
    )
    assert services.apply_received(now=NOW) == 1
    conflict = _open_conflict(story.pk)
    assert conflict.kind == ConflictKind.NEVER_HERE

    services.keep_here(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    change = SyncChange.objects.get(entity_id=story.pk, operation="tombstone")
    assert change.took == []


# --- 7. Restore scenarios ------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_restore_goes_through_when_laptop_deleted_image_and_we_deleted_story(
    two_machines: tuple[Path, Path, Path],
) -> None:
    drive, desktop_db, laptop_db = two_machines

    story = make_fiction("Truyện khôi phục sau xóa ảnh bên kia")
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    assert services.sync_now(now=NOW).sent == 1
    backup_name = services.backup_now(now=NOW)

    # Laptop deletes the image.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    media_services.trash_media(photo.pk, mode=PRIVATE, now=NOW)
    media_services.purge_media(photo.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop pulls laptop's image delete, then deletes the story (its took list is empty).
    _switch(laptop_db, desktop_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Media.objects.filter(pk=photo.pk).exists()
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    _save_db(desktop_db)

    # Restore backup without laptop-1 in folder: photo's outbox row is in bundle 1 <= 2,
    # so desktop-2 goes through on its own via the own-bundle rule.
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()
    assert services.restore_backup(backup_name, now=NOW)
    _load_db(desktop_db)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_restore_between_unsent_image_and_story_delete_goes_through_and_sends_nothing(
    two_machines: tuple[Path, Path, Path],
) -> None:
    _, desktop_db, _ = two_machines

    story = make_fiction("Truyện có ảnh chưa gửi trước khi xóa")
    assert services.sync_now(now=NOW).sent == 1
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    # Backup taken while image is unsent.
    backup_name = services.backup_now(now=NOW)

    # Delete story (takes the unsent image) and push.
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    _save_db(desktop_db)

    # Restore backup: must replay story delete cleanly and send only the empty fresh bundle.
    assert services.restore_backup(backup_name, now=NOW)
    _load_db(desktop_db)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    fresh = services.sync_now(now=NOW).sent
    assert fresh is not None
    assert fresh > 2
    sent_fresh = bundle.read_bundle(
        (two_machines[0] / bundle.bundle_file_name("desktop", fresh)).read_bytes(), secret=SECRET
    )
    assert (sent_fresh.gives_up, sent_fresh.changes) == (3, [])
    assert services.sync_now(now=NOW).sent is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("send_new_image", [False, True], ids=["unsent", "already_sent"])
def test_restore_holds_waiting_own_delete_when_image_added_after_restore(
    two_machines: tuple[Path, Path, Path], send_new_image: bool
) -> None:
    drive, desktop_db, _ = two_machines

    story = make_fiction("Truyện xóa chờ sau khôi phục CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    backup_name = services.backup_now(now=NOW)

    # Laptop edits story; desktop receives it, then deletes story and pushes desktop-2.
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    laptop_rev = new_id()
    saved["entry"]["rating"] = 5
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story.rev,
                rev=laptop_rev,
                record=with_rev(saved, laptop_rev),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    _save_db(desktop_db)

    # Laptop bundle 1 has not arrived when desktop restores -> desktop-2 waits as own conflict.
    laptop_bundle_path = drive / bundle.bundle_file_name("laptop", 1)
    laptop_bundle_bytes = laptop_bundle_path.read_bytes()
    laptop_bundle_path.unlink()

    assert services.restore_backup(backup_name, now=NOW)
    _load_db(desktop_db)
    assert _open_conflict(story.pk).machine == "desktop"

    # After restore, owner adds a new image to the story (unsent or already pushed in desktop-3).
    [new_photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    if send_new_image:
        pushed = services.push(now=NOW)
        assert pushed is not None
        assert pushed > 2

    # Now laptop-1 arrives and brings story to laptop_rev, unlocking desktop-2's retry: must hold!
    laptop_bundle_path.write_bytes(laptop_bundle_bytes)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1

    assert Entry.objects.filter(pk=story.pk).exists()
    assert Media.objects.filter(pk=new_photo.pk).exists()
    held = _open_conflict(story.pk)
    assert held.kind == ConflictKind.DELETED_WITH_NEW
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert [shown.pk for shown in media_selectors.list_media(story.pk, mode=PUBLIC)] == [
        new_photo.pk
    ]


# --- 8. Conflict page & confirmation page + stale digest -----------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("mutation", ["added", "edited", "swapped"])
def test_confirmation_page_shows_counts_and_is_stale_when_new_here_changes(
    desktop: Path, mutation: str
) -> None:
    person = make_person("Người có ảnh và tác phẩm CANARY-PRIVATE", role=PersonRole.CREATOR)
    movie = make_film("Phim CANARY-PRIVATE")
    [photo] = media_services.add_media(
        person.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    people.add_credit(movie.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR)
    gone = item(
        ENTRY_ENTITY,
        person.pk,
        base=person.rev,
        rev=new_id(),
        record=None,
        operation="tombstone",
        took=[],
    )
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    conflict = _open_conflict(person.pk)
    assert conflict.kind == ConflictKind.DELETED_WITH_NEW

    # Nothing here is NSFW: the same without the PIN. An NSFW movie hides all of it.
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert selectors.conflict_detail(conflict.pk, mode=PUBLIC) == detail
    Entry.objects.filter(pk=movie.pk).update(nsfw=True)
    assert selectors.conflict_detail(conflict.pk, mode=PUBLIC) is None
    deleted = vault_selectors.deleted_dependents(ENTRY_ENTITY, person.pk, mode=PUBLIC)
    assert [dep.entity for dep in deleted] == [MEDIA_ENTITY]
    Entry.objects.filter(pk=movie.pk).update(nsfw=False)

    client = _private_client()
    change_url = f"/admin/sync/conflict/{conflict.pk}/change/"
    take_url = f"/admin/sync/conflict/{conflict.pk}/take/"

    change_html = client.get(change_url).content.decode()
    expected_line = "Xóa mục này sẽ xóa cả những thứ chỉ máy này có: Ảnh: 1 · Người tham gia: 1."
    assert expected_line in change_html

    form = _form(conflict)
    stale_seen = _seen(conflict)
    confirm = client.post(take_url, form)
    assert confirm.status_code == 200
    confirm_html = confirm.content.decode()
    assert expected_line in confirm_html
    assert f'name="new_here" value="{form["new_here"]}"' in confirm_html
    assert "CANARY-PRIVATE" not in confirm_html

    # Mutate the new-here set before clicking final confirmation.
    if mutation == "added":
        media_services.add_media(
            person.pk,
            mode=PRIVATE,
            files=[upload(data=picture_bytes(color="green"))],
        )
    elif mutation == "edited":
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    else:  # swapped: same count (1 image), different image
        media_services.trash_media(photo.pk, mode=PRIVATE, now=NOW)
        media_services.purge_media(photo.pk, mode=PRIVATE)
        media_services.add_media(
            person.pk,
            mode=PRIVATE,
            files=[upload(data=picture_bytes(color="yellow"))],
        )

    with pytest.raises(services.ConflictStale):
        services.take_there(conflict.pk, mode=PRIVATE, seen=stale_seen, now=NOW)
    reply = client.post(take_url, {**form, "confirmed": "1"}, follow=True)
    assert services.ConflictStale.public_message in reply.content.decode()
    assert Entry.objects.filter(pk=person.pk).exists()
    assert _open_conflict(person.pk).closed_at is None


@pytest.mark.django_db
def test_legacy_conflict_without_took_key_is_retried_and_resolved(desktop: Path) -> None:
    story = make_fiction("Truyện xung đột cũ")
    gone = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
        operation="tombstone", took=[],
    )  # fmt: skip
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    conflict = _open_conflict(story.pk)
    legacy = conflict.incoming_item()
    legacy.pop("took")
    Conflict.objects.filter(pk=conflict.pk).update(incoming=json.dumps(legacy))

    media_services.trash_media(photo.pk, mode=PRIVATE, now=NOW)
    media_services.purge_media(photo.pk, mode=PRIVATE)
    services.apply_received(now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert Conflict.objects.get(pk=conflict.pk).closed_at is not None


# --- 9. Version 2 refused, malformed lists refused, no list in logs ------------------


@pytest.mark.django_db
def test_version_2_bundle_is_refused_as_unknown_format(desktop: Path) -> None:
    desktop.mkdir(parents=True, exist_ok=True)
    v2_payload = {
        "format": bundle.FORMAT,
        "version": 2,
        "machine": "laptop",
        "sequence": 1,
        "created_at": NOW.isoformat(),
        "schema": bundle.local_schema(),
        "changes": [],
        "gives_up": None,
        "asks": {},
    }
    sealed = adapters.seal(gzip.compress(json.dumps(v2_payload).encode("utf-8")), SECRET)
    (desktop / bundle.bundle_file_name("laptop", 1)).write_bytes(sealed)

    assert services.pull(now=NOW) == 0
    problem = SyncProblem.objects.get(machine="laptop")
    assert problem.kind == ProblemKind.UNKNOWN_FORMAT
    assert ProblemKind(problem.kind).label == "gói lạ"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("is_tombstone", "spoil"),
    [
        (False, lambda i: i.pop("took")),
        (False, lambda i: i.update(took=[])),
        (
            False,
            lambda i: i.update(
                took=[{"entity": MEDIA_ENTITY, "id": str(uuid4()), "revs": [str(uuid4())]}]
            ),
        ),
        (True, lambda i: i.pop("took")),
        (True, lambda i: i.update(took=None)),
        (True, lambda i: i.update(took={})),
        (True, lambda i: i.update(took=["bad"])),
        (True, lambda i: i.update(took=[{"entity": MEDIA_ENTITY, "id": str(uuid4())}])),
        (
            True,
            lambda i: i.update(
                took=[
                    {"entity": MEDIA_ENTITY, "id": str(uuid4()), "revs": [str(uuid4())], "extra": 1}
                ]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[{"entity": "Media.Media", "id": str(uuid4()), "revs": [str(uuid4())]}]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[{"entity": "fiction.fiction", "id": str(uuid4()), "revs": [str(uuid4())]}]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[{"entity": "vault.entryname", "id": str(uuid4()), "revs": [str(uuid4())]}]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[{"entity": "sync.machine", "id": str(uuid4()), "revs": [str(uuid4())]}]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[{"entity": MEDIA_ENTITY, "id": "not-a-uuid", "revs": [str(uuid4())]}]
            ),
        ),
        (True, lambda i: i.update(took=[{"entity": MEDIA_ENTITY, "id": str(uuid4()), "revs": []}])),
        (
            True,
            lambda i: i.update(
                took=[{"entity": MEDIA_ENTITY, "id": str(uuid4()), "revs": ["not-a-rev"]}]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[{"entity": MEDIA_ENTITY, "id": str(uuid4()), "revs": str(uuid4())}]
            ),
        ),
        (
            True,
            lambda i: i.update(
                took=[
                    {
                        "entity": MEDIA_ENTITY,
                        "id": "00000000-0000-0000-0000-000000000001",
                        "revs": [str(uuid4())],
                    },
                    {
                        "entity": MEDIA_ENTITY,
                        "id": "00000000-0000-0000-0000-000000000001",
                        "revs": [str(uuid4())],
                    },
                ]
            ),
        ),
    ],
)
def test_malformed_took_lists_refuse_the_bundle(
    desktop: Path, is_tombstone: bool, spoil: Any
) -> None:
    story = make_fiction("Truyện thử gói hỏng")
    other = make_fiction("Truyện khác không áp dụng nửa vời")
    other_rec = record_now(ENTRY_ENTITY, other.pk)
    assert other_rec is not None
    other_rev = new_id()
    other_rec["entry"]["rating"] = 5
    good = item(
        ENTRY_ENTITY, other.pk, base=other.rev, rev=other_rev, record=with_rev(other_rec, other_rev)
    )
    if is_tombstone:
        bad = item(
            ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
            operation="tombstone", took=[],
        )  # fmt: skip
    else:
        story_rec = record_now(ENTRY_ENTITY, story.pk)
        assert story_rec is not None
        rev = new_id()
        bad = item(ENTRY_ENTITY, story.pk, base=story.rev, rev=rev, record=with_rev(story_rec, rev))
    spoil(bad)

    deliver(desktop, [good, bad])
    assert services.apply_received(now=NOW) == 0
    assert Entry.objects.get(pk=other.pk).rating is None
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY


@pytest.mark.django_db
def test_took_list_never_appears_in_logs(desktop: Path, caplog: pytest.LogCaptureFixture) -> None:
    story = make_fiction("Truyện kiểm tra log CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    photo_id, photo_rev = str(photo.pk), str(photo.rev)
    gone = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
        operation="tombstone", took=[],
    )  # fmt: skip
    with caplog.at_level(logging.DEBUG):
        deliver(desktop, [gone])
        services.apply_received(now=NOW)
        conflict = _open_conflict(story.pk)
        services.take_there(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
        services.push(now=NOW)
        # Also trigger a refused bundle carrying a malformed took list.
        bad = item(
            ENTRY_ENTITY, uuid4(), base=None, rev=new_id(), record=None, operation="tombstone",
            took=[{"entity": MEDIA_ENTITY, "id": photo_id, "revs": ["bad-rev"]}],
        )  # fmt: skip
        deliver(desktop, [bad])
        services.apply_received(now=NOW)

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert photo_id not in logged
    assert photo_rev not in logged
    assert "CANARY-PRIVATE" not in logged


# --- 10. Bounded queries for 300 dependents at delete and push -----------------------


@pytest.mark.django_db
def test_deleting_a_record_that_took_300_others_uses_bounded_queries(desktop: Path) -> None:
    def run_for(count: int) -> tuple[int, int]:
        story = make_fiction(f"Truyện {count} ảnh")
        photos = [
            Media(
                entry_id=story.pk,
                is_primary=False,
                content_type=ContentType.PNG,
                size=100,
                width=24,
                height=18,
                sha256=f"{count:04x}{idx:060x}",
                created_at=NOW,
                rev=new_id(),
            )
            for idx in range(count)
        ]
        Media.objects.bulk_create(photos)
        SyncChange.objects.bulk_create(
            [
                SyncChange(
                    entity=MEDIA_ENTITY,
                    entity_id=photo.pk,
                    base_rev=None,
                    rev=photo.rev,
                    operation="upsert",
                    sent_at=NOW,
                    bundle=1,
                )
                for photo in photos
            ]
        )
        applied_only = {str(photo.pk): str(new_id()) for photo in photos}
        AppliedChange.objects.bulk_create(
            [
                AppliedChange(
                    machine="laptop",
                    sequence=1,
                    entity=MEDIA_ENTITY,
                    entity_id=photo.pk,
                    revs=[applied_only[str(photo.pk)], str(photo.rev)],
                )
                for photo in photos
            ]
        )
        SyncChange.objects.filter(entity_id=story.pk).update(sent_at=NOW, bundle=1)
        vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
        SyncChange.objects.filter(entity_id=story.pk).update(sent_at=NOW, bundle=1)

        with CaptureQueriesContext(connection) as delete_queries:
            vault.purge_entry(story.pk, mode=PRIVATE)
        with CaptureQueriesContext(connection) as push_queries:
            seq = services.push(now=NOW)
        assert seq is not None
        [sent_story] = [
            c for c in _sent_bundle(desktop, "desktop", seq).changes if c["id"] == str(story.pk)
        ]
        assert len(sent_story["took"]) == count
        for entry in sent_story["took"]:
            assert applied_only[entry["id"]] in entry["revs"]
        return len(delete_queries), len(push_queries)

    small_del, small_push = run_for(5)
    large_del, large_push = run_for(300)
    assert large_del <= small_del + 5
    assert large_push <= small_push + 5


@pytest.mark.django_db
def test_deleting_a_tag_never_queries_emptied_entry_links() -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm kiểm tra query")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag Nhiều Mục")
    for idx in range(20):
        story = make_fiction(f"Truyện tag {idx}")
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    with CaptureQueriesContext(connection) as ctx:
        assert vault_selectors.deleted_dependents("vault.tag", tag.pk, mode=PRIVATE) == []
    assert len(ctx) == 0


# --- Round 1 review findings: tests first --------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_link_to_deleted_tag_waits_while_tag_clashes_then_applies_whole(
    two_machines: tuple[Path, Path, Path],
) -> None:
    """Finding 1: desktop deletes T and creates T2 with T's new name; laptop renames T,
    keeps it, and sends T and its tagged story -> T held (CLASH), story held (MISSING_LINK,
    NOT cut); once T2 is renamed to clear the clash, both machines have the story with T."""
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm kiểm tra cắt link")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tên Cũ")
    story = make_fiction("Truyện mang tag bị đổi tên")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    assert services.sync_now(now=NOW).sent == 1

    # Laptop syncs, then renames T offline.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tên Mới")

    # Desktop deletes T and creates a new tag with "Tên Mới", pushes desktop-2.
    _switch(laptop_db, desktop_db)
    vault.delete_tag(tag.pk, mode=PRIVATE)
    blocker = vault.create_tag(group.pk, mode=PRIVATE, name="Tên Mới")
    assert services.sync_now(now=NOW).sent == 2

    # Laptop receives desktop-2 -> T conflicts (DELETED_THERE) -> laptop keeps T (new rev),
    # resending T and its tagged story together in laptop-1.
    _switch(desktop_db, laptop_db)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    tag_conflict = _open_conflict(tag.pk)
    services.keep_here(tag_conflict.pk, mode=PRIVATE, seen=_seen(tag_conflict), now=NOW)
    assert services.push(now=NOW) == 1

    # Desktop pulls laptop-1: T clashes with blocker (CLASH); story MUST wait (MISSING_LINK),
    # never cut without T.
    _switch(laptop_db, desktop_db)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(tag.pk).kind == ConflictKind.CLASH
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK

    # Clearing the clash lets T and the story apply whole; both machines agree with nothing open.
    vault.rename_tag(blocker.pk, mode=PRIVATE, name="Tên Khác")
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Tag.objects.filter(pk=tag.pk).exists()
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()

    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("choice", ["take", "keep"])
def test_link_to_deleted_tag_waits_on_deleted_here_then_resolves(
    two_machines: tuple[Path, Path, Path], choice: str
) -> None:
    """Finding 1: T is DELETED_HERE on desktop while laptop renamed T and tagged a story ->
    story waits as MISSING_LINK; take applies with T, keep applies without T on both."""
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm xóa ở đây")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag Gốc")
    story = make_fiction("Truyện chờ quyết định tag")
    assert services.sync_now(now=NOW).sent == 1

    # Laptop syncs, then renames T and tags story offline, pushing laptop-1.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag Đổi")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop offline deletes T (pushes desktop-2), then pulls and applies laptop-1.
    _switch(laptop_db, desktop_db)
    vault.delete_tag(tag.pk, mode=PRIVATE)
    assert services.push(now=NOW) == 2
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    tag_conflict = _open_conflict(tag.pk)
    assert tag_conflict.kind == ConflictKind.DELETED_HERE
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK

    if choice == "take":
        services.take_there(tag_conflict.pk, mode=PRIVATE, seen=_seen(tag_conflict), now=NOW)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()
        services.sync_now(now=NOW)
        _switch(desktop_db, laptop_db)
        services.sync_now(now=NOW)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()
    else:
        services.keep_here(tag_conflict.pk, mode=PRIVATE, seen=_seen(tag_conflict), now=NOW)
        services.sync_now(now=NOW)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not Tag.objects.filter(pk=tag.pk).exists()
        assert not EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()
        _switch(desktop_db, laptop_db)
        services.sync_now(now=NOW)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not Tag.objects.filter(pk=tag.pk).exists()
        assert not EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("kind", [ConflictKind.MISSING_LINK, ConflictKind.NEVER_HERE])
def test_held_image_whose_rev_is_not_in_delete_list_stays_open(
    desktop: Path, kind: ConflictKind
) -> None:
    """Finding 3(b): a tombstone's took list only closes conflicts whose held rev is listed."""
    story = make_fiction("Truyện giữ xung đột ảnh khác rev")
    [photo] = media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    photo_record = record_now(MEDIA_ENTITY, photo.pk)
    assert photo_record is not None
    listed_rev = photo.rev
    unlisted_rev = new_id()
    story_base = story.rev
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.push(now=NOW) == 1

    # Hold the image at unlisted_rev (as MISSING_LINK or NEVER_HERE).
    held_item = item(
        MEDIA_ENTITY,
        photo.pk,
        base=None if kind == ConflictKind.MISSING_LINK else listed_rev,
        rev=unlisted_rev,
        record=with_rev(photo_record, unlisted_rev),
    )
    deliver(desktop, [held_item])
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(photo.pk).kind == kind

    # Peer tombstone for the story lists only listed_rev, NOT unlisted_rev.
    gone = item(
        ENTRY_ENTITY,
        story.pk,
        base=story_base,
        rev=new_id(),
        record=None,
        operation="tombstone",
        took=[{"entity": MEDIA_ENTITY, "id": str(photo.pk), "revs": [str(listed_rev)]}],
    )
    deliver(desktop, [gone])
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(photo.pk).kind == kind


@pytest.mark.django_db
def test_place_with_missing_non_synced_ward_is_held_and_take_refuses_cleanly(
    desktop: Path,
) -> None:
    """Finding 7: a missing link to a non-synced model (`location.ward`) must not crash
    apply or conflict take; the place is held as MISSING_LINK and sibling items apply."""
    ward = Ward.objects.get(name="Phường Bến Thành")
    place = make_place("Địa điểm thiếu phường", now=NOW, ward=ward.pk)
    place_rec = record_now(ENTRY_ENTITY, place.pk)
    assert place_rec is not None
    place_rec["module"]["row"]["ward_id"] = new_id()  # missing ward
    Entry.objects.filter(pk=place.pk).delete()
    SyncChange.objects.filter(entity_id=place.pk).delete()

    other = make_fiction("Truyện đi cùng địa điểm")
    other_rec = record_now(ENTRY_ENTITY, other.pk)
    assert other_rec is not None
    other_rev = new_id()
    other_rec["entry"]["rating"] = 8

    deliver(
        desktop,
        [
            item(ENTRY_ENTITY, place.pk, base=None, rev=place.rev, record=place_rec),
            item(
                ENTRY_ENTITY,
                other.pk,
                base=other.rev,
                rev=other_rev,
                record=with_rev(other_rec, other_rev),
            ),
        ],
    )
    assert services.apply_received(now=NOW) == 1
    assert Entry.objects.get(pk=other.pk).rating == 8
    conflict = _open_conflict(place.pk)
    assert conflict.kind == ConflictKind.MISSING_LINK

    with pytest.raises(services.TakeMissingLink):
        services.take_there(conflict.pk, mode=PRIVATE, seen=_seen(conflict), now=NOW)
    client = _private_client()
    reply = client.post(f"/admin/sync/conflict/{conflict.pk}/take/", _form(conflict), follow=True)
    assert services.TakeMissingLink.public_message in reply.content.decode()
    assert _open_conflict(place.pk).closed_at is None


@pytest.mark.django_db(transaction=True)
def test_skipped_delete_of_clashing_tag_unblocks_held_story_without_tag(
    two_machines: tuple[Path, Path, Path],
) -> None:
    """Finding 8: laptop creates a tag that clashes with desktop's and tags a story (both
    held), then laptop deletes its tag -> desktop records Tombstone on skip and retry writes
    the story without the tag; both machines agree with nothing open."""
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm trùng tag")
    assert services.sync_now(now=NOW).sent == 1

    # Sync group to laptop.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1

    # Desktop creates its own tag "Trùng" offline.
    _switch(laptop_db, desktop_db)
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Trùng")

    # Laptop creates a separate tag "Trùng" and tags a new story, pushes laptop-1.
    _switch(desktop_db, laptop_db)
    theirs = vault.create_tag(group.pk, mode=PRIVATE, name="Trùng")
    story = make_fiction("Truyện gắn tag trùng")
    vault.tag_entry(story.pk, theirs.pk, mode=PRIVATE, now=NOW)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop pulls laptop-1: theirs -> CLASH, story -> MISSING_LINK.
    _switch(laptop_db, desktop_db)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(theirs.pk).kind == ConflictKind.CLASH
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK

    # Laptop deletes its tag (story is not stamped!) and pushes laptop-2.
    _switch(desktop_db, laptop_db)
    vault.delete_tag(theirs.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2

    # Desktop syncs: skipped delete records Tombstone, closes tag clash, retry writes story
    # without the deleted tag.
    _switch(laptop_db, desktop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Tag.objects.filter(pk=mine.pk).exists()
    assert not Tag.objects.filter(pk=theirs.pk).exists()
    assert Entry.objects.filter(pk=story.pk).exists()
    assert not EntryTag.objects.filter(entry_id=story.pk).exists()

    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Tag.objects.filter(pk=mine.pk).exists()
    assert not Tag.objects.filter(pk=theirs.pk).exists()
    assert Entry.objects.filter(pk=story.pk).exists()
    assert not EntryTag.objects.filter(entry_id=story.pk).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", [ConflictKind.DELETED_THERE, ConflictKind.DELETED_WITH_NEW])
def test_held_peer_delete_closes_after_owner_purges_story_here(
    two_machines: tuple[Path, Path, Path], kind: ConflictKind
) -> None:
    """Finding 9: a held peer delete (DELETED_THERE or DELETED_WITH_NEW) whose story the
    owner purges here by hand closes on the next sync, absent on both machines."""
    _, desktop_db, laptop_db = two_machines

    story = make_fiction("Truyện xóa tay ở đây")
    assert services.sync_now(now=NOW).sent == 1

    # Laptop syncs, then deletes story offline.
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1

    # Desktop either edits story (DELETED_THERE) or adds an image (DELETED_WITH_NEW).
    _switch(laptop_db, desktop_db)
    if kind == ConflictKind.DELETED_THERE:
        vault.set_rating(story.pk, mode=PRIVATE, rating=6, now=NOW)
    else:
        media_services.add_media(story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())])
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(story.pk).kind == kind

    # Owner purges the story here by hand, then syncs both machines.
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not Entry.objects.filter(pk=story.pk).exists()

    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not Entry.objects.filter(pk=story.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_taking_story_delete_closes_both_edited_image_conflict(
    two_machines: tuple[Path, Path, Path],
) -> None:
    """Finding 10: both machines edited an image (BOTH_EDITED), laptop then deletes the
    story, desktop takes the delete -> no conflict left on either machine."""
    _, desktop_db, laptop_db = two_machines

    story = make_fiction("Truyện có ảnh cả hai sửa CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    assert services.sync_now(now=NOW).sent == 1

    # Laptop edits photo (pushes laptop-1), then deletes story (pushes laptop-2).
    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    assert services.sync_now(now=NOW).sent == 1
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2

    # Desktop edits photo offline, then pulls & applies laptop-1 (BOTH_EDITED) and laptop-2
    # (DELETED_WITH_NEW on story).
    _switch(laptop_db, desktop_db)
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    assert services.pull(now=NOW) == 2
    assert services.apply_received(now=NOW) == 2
    assert _open_conflict(photo.pk).kind == ConflictKind.BOTH_EDITED
    story_conflict = _open_conflict(story.pk)
    assert story_conflict.kind == ConflictKind.DELETED_WITH_NEW

    # Owner takes the story delete: both story and photo are gone, photo's BOTH_EDITED closes.
    services.take_there(story_conflict.pk, mode=PRIVATE, seen=_seen(story_conflict), now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Conflict.objects.get(entity_id=photo.pk).closed_how == ConflictClosed.RESOLVED_THERE

    services.sync_now(now=NOW)
    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db
def test_delete_list_does_not_close_conflict_of_record_still_present_here(
    desktop: Path,
) -> None:
    """Finding 10: a record still present here keeps its conflict even when named in a delete."""
    old_story = make_fiction("Truyện cũ sẽ xóa")
    new_story = make_fiction("Truyện giữ ảnh")
    [photo] = media_services.add_media(
        old_story.pk, mode=PRIVATE, files=[upload(data=picture_bytes())]
    )
    base_photo_rev = photo.rev
    peer_photo_rec = record_now(MEDIA_ENTITY, photo.pk)
    assert peer_photo_rec is not None
    peer_photo_rev = new_id()
    peer_photo_rec["row"]["is_primary"] = False

    # Move photo to new_story here (and edit rev) so it is NOT deleted with old_story.
    Media.objects.filter(pk=photo.pk).update(entry_id=new_story.pk, rev=new_id())
    deliver(
        desktop,
        [
            item(
                MEDIA_ENTITY,
                photo.pk,
                base=base_photo_rev,
                rev=peer_photo_rev,
                record=with_rev(peer_photo_rec, peer_photo_rev),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(photo.pk).kind == ConflictKind.BOTH_EDITED

    # Laptop deletes old_story listing photo at peer_photo_rev; photo is still present on new_story.
    gone = item(
        ENTRY_ENTITY,
        old_story.pk,
        base=old_story.rev,
        rev=new_id(),
        record=None,
        operation="tombstone",
        took=[
            {
                "entity": MEDIA_ENTITY,
                "id": str(photo.pk),
                "revs": sorted([str(base_photo_rev), str(peer_photo_rev)]),
            }
        ],
    )
    deliver(desktop, [gone])
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=old_story.pk).exists()
    assert Media.objects.filter(pk=photo.pk, entry_id=new_story.pk).exists()
    assert _open_conflict(photo.pk).kind == ConflictKind.BOTH_EDITED


# --- Round 2 review findings: tests first --------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_taking_story_whose_deleted_tag_clashes_is_refused_until_clash_clears(
    two_machines: tuple[Path, Path, Path],
) -> None:
    """Round 2 Finding 1 & 2: while T waits as CLASH and the story waits as MISSING_LINK,
    taking the story first is refused with TakeMissingLink (nothing written); clearing the
    clash lets both machines end up with the story carrying T and nothing open."""
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm kiểm tra lấy khi tag trùng")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tên Cũ")
    story = make_fiction("Truyện không được cắt tag khi lấy")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    assert services.sync_now(now=NOW).sent == 1

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tên Mới")

    _switch(laptop_db, desktop_db)
    vault.delete_tag(tag.pk, mode=PRIVATE)
    blocker = vault.create_tag(group.pk, mode=PRIVATE, name="Tên Mới")
    assert services.sync_now(now=NOW).sent == 2

    _switch(desktop_db, laptop_db)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    tag_conflict = _open_conflict(tag.pk)
    services.keep_here(tag_conflict.pk, mode=PRIVATE, seen=_seen(tag_conflict), now=NOW)
    assert services.push(now=NOW) == 1

    _switch(laptop_db, desktop_db)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(tag.pk).kind == ConflictKind.CLASH
    story_conflict = _open_conflict(story.pk)
    assert story_conflict.kind == ConflictKind.MISSING_LINK

    rev_before = Entry.objects.get(pk=story.pk).rev
    unsent_before = SyncChange.objects.filter(sent_at__isnull=True).count()
    expected_msg = (
        "Chưa lấy được bản máy kia: thiếu một bản ghi mà nó liên kết tới. "
        "Nếu bản ghi đó cũng đang chờ trong danh sách xung đột, hãy xử lý nó trước; "
        "nếu không, chờ nó đồng bộ về rồi chọn lại."
    )
    with pytest.raises(services.TakeMissingLink) as exc:
        services.take_there(story_conflict.pk, mode=PRIVATE, seen=_seen(story_conflict), now=NOW)
    assert exc.value.public_message == expected_msg

    client = _private_client()
    reply = client.post(
        f"/admin/sync/conflict/{story_conflict.pk}/take/", _form(story_conflict), follow=True
    )
    assert expected_msg in reply.content.decode()
    assert Entry.objects.get(pk=story.pk).rev == rev_before
    assert SyncChange.objects.filter(sent_at__isnull=True).count() == unsent_before
    assert _open_conflict(story.pk).pk == story_conflict.pk

    # Clear the clash: both machines have the story with the tag and nothing open.
    vault.rename_tag(blocker.pk, mode=PRIVATE, name="Tên Khác")
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Tag.objects.filter(pk=tag.pk).exists()
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()

    _switch(desktop_db, laptop_db)
    services.sync_now(now=NOW)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Tag.objects.filter(pk=tag.pk).exists()
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_taking_story_whose_deleted_tag_has_no_waiting_version_drops_the_tag(
    two_machines: tuple[Path, Path, Path],
) -> None:
    """Round 2 Finding 1: when the missing tag was deleted here and no upsert waits for
    it, taking the story still succeeds without the deleted tag."""
    _, desktop_db, laptop_db = two_machines

    group = vault.create_group(mode=PRIVATE, name="Nhóm xóa hẳn tag")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag Sẽ Xóa")
    story = make_fiction("Truyện vẫn lấy được khi tag không chờ")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    assert services.sync_now(now=NOW).sent == 1

    _switch(desktop_db, laptop_db)
    assert services.sync_now(now=NOW).applied == 1
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == 1

    _switch(laptop_db, desktop_db)
    vault.delete_tag(tag.pk, mode=PRIVATE)
    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=NOW)
    assert services.push(now=NOW) == 2
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    story_conflict = _open_conflict(story.pk)
    assert story_conflict.kind == ConflictKind.BOTH_EDITED
    assert not Conflict.objects.filter(entity_id=tag.pk, closed_at__isnull=True).exists()

    services.take_there(story_conflict.pk, mode=PRIVATE, seen=_seen(story_conflict), now=NOW)
    assert Entry.objects.get(pk=story.pk).rating == 5
    assert not Tag.objects.filter(pk=tag.pk).exists()
    assert not EntryTag.objects.filter(entry_id=story.pk, tag_id=tag.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("resolver", ["desktop", "laptop"])
@pytest.mark.parametrize("answer", ["keep_here", "take_there", "by_field"])
def test_held_delete_overwritten_by_peer_restore_resends_story_image_and_chapter(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    resolver: str,
    answer: str,
) -> None:
    """Overwriting a held peer delete on an Entry with BOTH_EDITED still resends its
    image (`Media`) and chapter (`Chapter`, own rev) so nothing vanishes on the peer."""
    del drive
    from apps.sync.services.resolve import Side, resolve_by_field

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir(exist_ok=True)
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)

    machines.on("desktop")
    story = make_fiction("Truyện gửi lại ảnh và chương")
    fiction_services.update_fiction(
        story.pk, mode=PRIVATE, now=NOW, changes={"review": "Nhận xét gốc"}
    )
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    chapter = fiction_services.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="Chương 1",
        summary="Tóm tắt chương 1",
    )
    machines.sync_both()

    # Desktop edits #1 and pushes; laptop trashes & purges the story (cascading photo & chapter).
    machines.on("desktop")
    vault.set_rating(story.pk, mode=PRIVATE, rating=8, now=NOW)
    services.push(now=NOW)
    machines.on("laptop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    services.push(now=NOW)

    # Pull & apply in `first` order -> desktop holds DELETED_THERE, laptop holds DELETED_HERE.
    second = "laptop" if first == "desktop" else "desktop"
    for name in (first, second):
        machines.on(name)
        services.pull(now=NOW)
        services.apply_received(now=NOW)

    machines.on("desktop")
    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_THERE
    # Desktop edits #2 (review) while DELETED_THERE is open.
    fiction_services.update_fiction(
        story.pk, mode=PRIVATE, now=NOW, changes={"review": "Nhận xét desktop"}
    )

    # Laptop chooses "Lấy bản máy kia" and edits rating=9 so both review & rating differ.
    machines.on("laptop")
    lap_del = _open_conflict(story.pk)
    assert lap_del.kind == ConflictKind.DELETED_HERE
    services.take_there(lap_del.pk, mode=PRIVATE, seen=_seen(lap_del), now=NOW)
    vault.set_rating(story.pk, mode=PRIVATE, rating=9, now=NOW)

    # Sync in `first` order: desktop's DELETED_THERE is overwritten by BOTH_EDITED.
    for name in (first, second, first):
        machines.on(name)
        services.sync_now(now=NOW)

    machines.on(resolver)
    both = _open_conflict(story.pk)
    assert both.kind == ConflictKind.BOTH_EDITED
    if answer == "keep_here":
        services.keep_here(both.pk, mode=PRIVATE, seen=_seen(both), now=NOW)
    elif answer == "take_there":
        services.take_there(both.pk, mode=PRIVATE, seen=_seen(both), now=NOW)
    else:
        resolve_by_field(
            both.pk,
            mode=PRIVATE,
            seen=_seen(both),
            picks={"fiction.fiction.review": Side.HERE, "vault.entry.rating": Side.THERE},
            now=NOW,
        )

    machines.sync_both()
    machines.sync_both()

    desk_vals = ("Nhận xét desktop", 8)
    lap_vals = ("Nhận xét gốc", 9)
    here_vals, there_vals = (
        (desk_vals, lap_vals) if resolver == "desktop" else (lap_vals, desk_vals)
    )
    expected = (
        here_vals
        if answer == "keep_here"
        else there_vals
        if answer == "take_there"
        else (here_vals[0], there_vals[1])
    )

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        got_story = Fiction.objects.get(pk=story.pk)
        assert (got_story.review, got_story.rating) == expected
        assert Media.objects.filter(pk=photo.pk, entry_id=story.pk).exists()
        got_chapter = Chapter.objects.get(pk=chapter.pk)
        assert got_chapter.summary == "Tóm tắt chương 1"
        assert snapshot() == desk_snap


@pytest.mark.django_db
def test_own_bundle_replayed_after_restore_replacing_held_delete_sends_nothing_extra(
    desktop: Path,
) -> None:
    """Replaying own bundles after a restore must never trigger `resend_dependents`."""
    story = make_fiction("Truyện khôi phục không gửi thừa")
    r0 = story.rev
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    chapter = fiction_services.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="Chương 1",
        summary="Tóm tắt",
    )
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None

    # Local edit after restore; everything already sent.
    vault.set_rating(story.pk, mode=PRIVATE, rating=7, now=NOW)
    SyncChange.objects.update(sent_at=NOW)
    Machine.objects.update(fresh_from=1)
    own_id = Machine.objects.get().machine_id

    # Own bundle seq 1: an earlier own delete of `story` (base=r0) -> held as DELETED_THERE.
    desktop.mkdir(parents=True, exist_ok=True)
    (desktop / "desktop.machine.age").write_bytes(
        bundle.make_machine_file(machine="desktop", machine_id=own_id, secret=SECRET)
    )
    own_del_rev = new_id()
    (desktop / bundle.bundle_file_name("desktop", 1)).write_bytes(
        bundle.make_bundle(
            [
                item(
                    ENTRY_ENTITY,
                    story.pk,
                    base=r0,
                    rev=own_del_rev,
                    record=None,
                    operation="tombstone",
                    took=[],
                )
            ],
            machine="desktop",
            sequence=1,
            now=NOW,
            secret=SECRET,
        )
    )
    ReceivedBundle.objects.create(machine="desktop", sequence=1, received_at=NOW)
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_THERE

    # Own bundle seq 2: an own upsert continuing that held delete -> overwrites with BOTH_EDITED.
    own_back_rev = new_id()
    saved["entry"]["rating"] = 6
    (desktop / bundle.bundle_file_name("desktop", 2)).write_bytes(
        bundle.make_bundle(
            [
                item(
                    ENTRY_ENTITY,
                    story.pk,
                    base=own_del_rev,
                    rev=own_back_rev,
                    record=with_rev(saved, own_back_rev),
                )
            ],
            machine="desktop",
            sequence=2,
            now=NOW,
            secret=SECRET,
        )
    )
    ReceivedBundle.objects.create(machine="desktop", sequence=2, received_at=NOW)
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
    assert not SyncChange.objects.filter(
        entity_id__in=[photo.pk, chapter.pk], sent_at__isnull=True
    ).exists()
