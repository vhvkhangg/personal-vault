"""Hides read ahead of a gap, damaged identity file, or read-only folder (pre9-7)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import DatabaseError, connection, transaction

from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.media import errors as media_errors
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.tests.factories import private_picture, upload
from apps.people import selectors as people_selectors
from apps.people import services as people_services
from apps.people.models import CreditRole, PersonRole
from apps.people.tests.factories import make_account, make_person
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import (
    Conflict,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SeenBundle,
    SyncProblem,
)
from apps.sync.services.lost import last_received_sequence
from apps.sync.services.transfer import OtherMachinePassphrase
from apps.sync.tests.fakes import FakeCipher, FakeKeys, files_under, make_unreadable
from apps.sync.tests.laptop import (
    LAPTOP_ID,
    NOW,
    PRIVATE,
    SECRET,
    deliver,
    forget,
    item,
    record_now,
    with_rev,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client

PUBLIC = PrivacyMode.PUBLIC
MEDIA_ENTITY = "media.media"


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _peer_file(
    drive: Path,
    sequence: int,
    *items: dict[str, Any],
    gives_up: int | None = None,
    secret: str = SECRET,
) -> Path:
    drive.mkdir(parents=True, exist_ok=True)
    machine_file = drive / "laptop.machine.age"
    if not machine_file.exists():
        machine_file.write_bytes(
            bundle.make_machine_file(machine="laptop", machine_id=LAPTOP_ID, secret=secret)
        )
    path = drive / bundle.bundle_file_name("laptop", sequence)
    path.write_bytes(
        bundle.make_bundle(
            items, machine="laptop", sequence=sequence, now=NOW, secret=secret, gives_up=gives_up
        )
    )
    return path


def _edit(
    entry_id: UUID,
    base: UUID | None,
    *,
    earlier: tuple[UUID, ...] = (),
    **fields: Any,
) -> dict[str, Any]:
    record = record_now(ENTRY_ENTITY, entry_id)
    assert record is not None
    record["entry"].update(fields)
    rev = new_id()
    return item(
        ENTRY_ENTITY,
        entry_id,
        base=base,
        rev=rev,
        record=with_rev(record, rev),
        earlier=earlier,
    )


def _media_hide(media_id: UUID, *, base: UUID | None = None) -> dict[str, Any]:
    record = record_now(MEDIA_ENTITY, media_id)
    assert record is not None
    actual_base = record["row"]["rev"] if base is None else base
    record["row"]["is_private"] = True
    record["row"]["is_primary"] = False
    rev = new_id()
    return item(MEDIA_ENTITY, media_id, base=actual_base, rev=rev, record=with_rev(record, rev))


class CountingCipher(FakeCipher):
    """Counts bundle decryptions separately from machine identity files."""

    def __init__(self) -> None:
        self.bundle_attempts = 0

    def decrypt(self, data: bytes, secret: str) -> bytes:
        try:
            plain = super().decrypt(data, secret)
        except adapters.CannotOpen:
            # Inspect the unverified body only to tell a bundle attempt from an identity file.
            start = len(self.HEADER) + 32
            if len(data) > start:
                try:
                    payload = json.loads(gzip.decompress(data[start:]).decode("utf-8"))
                    if isinstance(payload, dict) and payload.get("format") == bundle.FORMAT:
                        self.bundle_attempts += 1
                except OSError, ValueError:
                    pass
            raise
        payload = json.loads(gzip.decompress(plain).decode("utf-8"))
        if isinstance(payload, dict) and payload.get("format") == bundle.FORMAT:
            self.bundle_attempts += 1
        return plain


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["private", "nsfw", "delete", "image"])
def test_gap_hides_record_at_pull_and_keeps_receipt_at_one(desktop: Path, kind: str) -> None:
    story = make_fiction("Truyện sau khoảng trống CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    deliver(desktop, [])  # bundle 1 received; bundle 2 missing
    assert last_received_sequence("laptop") == 1

    if kind == "private":
        change = _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE)
    elif kind == "nsfw":
        change = _edit(story.pk, story.rev, nsfw=True)
    elif kind == "delete":
        change = item(
            ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
            operation="tombstone",
        )  # fmt: skip
    else:
        change = _media_hide(photo.pk)

    _peer_file(desktop, 3, change)
    assert services.pull(now=NOW) == 0

    assert last_received_sequence("laptop") == 1
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.GAP, 2)
    [status_problem] = selectors.machine_status(mode=PRIVATE).problems
    assert "gói số 2" in status_problem.message

    if kind == "image":
        photo.refresh_from_db()
        assert (photo.is_private, photo.is_primary) == (True, False)
        assert photo.pk not in [m.pk for m in media_selectors.list_media(story.pk, mode=PUBLIC)]
    else:
        assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
        if kind == "nsfw":
            assert Entry.objects.get(pk=story.pk).nsfw is True
    assert SeenBundle.objects.filter(machine="laptop", sequence=3).exists()


@pytest.mark.django_db
def test_gap_hide_removes_images_links_and_search_result_in_public_mode(desktop: Path) -> None:
    public_client = make_owner_client()
    person = make_person("Nghệ sĩ Biến Mất CANARY-PRIVATE", role=PersonRole.CREATOR)
    friend = make_person("Bạn Công Khai", role=PersonRole.CREATOR)
    movie = make_film("Phim Công Khai")
    [photo] = media_services.add_media(
        person.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    people_services.add_relationship(person.pk, mode=PRIVATE, other_id=friend.pk, kind="friend")
    people_services.add_credit(movie.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR)

    # Positive control: all four surfaces show the entry in PUBLIC mode before the pull.
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=person.pk).exists()
    assert public_client.get(f"/api/media/{photo.pk}/file").status_code == 200
    assert public_client.get(f"/api/media/{photo.pk}/small").status_code == 200
    assert len(people_selectors.list_relationships(friend.pk, mode=PUBLIC)) == 1
    assert len(people_selectors.list_credits(movie.pk, mode=PUBLIC)) == 1
    before_search = vault_selectors.search_global("Nghệ sĩ Biến Mất", mode=PUBLIC, tag_ids=())
    assert person.pk in [e.pk for g in before_search.groups for e in g.items]

    deliver(desktop, [])  # bundle 1 received; 2 missing
    _peer_file(desktop, 3, _edit(person.pk, person.rev, sensitivity_override=Sensitivity.PRIVATE))
    assert services.pull(now=NOW) == 0

    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=person.pk).exists()
    assert public_client.get(f"/api/media/{photo.pk}/file").status_code == 404
    assert public_client.get(f"/api/media/{photo.pk}/small").status_code == 404
    assert public_client.get(f"/api/media?entry={person.pk}").status_code == 404
    with pytest.raises(vault_selectors.EntryNotFound):
        media_selectors.list_media(person.pk, mode=PUBLIC)
    assert list(people_selectors.list_relationships(friend.pk, mode=PUBLIC)) == []
    assert list(people_selectors.list_credits(movie.pk, mode=PUBLIC)) == []
    after_search = vault_selectors.search_global("Nghệ sĩ Biến Mất", mode=PUBLIC, tag_ids=())
    assert person.pk not in [e.pk for g in after_search.groups for e in g.items]


@pytest.mark.django_db
def test_gap_filled_applies_both_and_clears_seen_bundle(desktop: Path) -> None:
    story = make_fiction("Truyện đến bù gói hai CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    edit_two = _edit(story.pk, story.rev, rating=7)
    hide_three = _edit(
        story.pk, edit_two["rev"], rating=7, sensitivity_override=Sensitivity.PRIVATE
    )
    deliver(desktop, [])  # bundle 1
    _peer_file(desktop, 3, hide_three)
    assert services.pull(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()

    _peer_file(desktop, 2, edit_two)
    assert services.pull(now=NOW) == 2
    assert services.apply_received(now=NOW) == 3

    assert not Conflict.objects.exists()
    assert not SeenBundle.objects.exists()
    assert not SyncProblem.objects.exists()
    updated = Entry.objects.get(pk=story.pk)
    assert (updated.rating, updated.rev, updated.sensitivity_override) == (
        7,
        hide_three["rev"],
        Sensitivity.PRIVATE,
    )


@pytest.mark.django_db
def test_vanished_seen_bundle_keeps_hide_and_reports_gap_until_resend(desktop: Path) -> None:
    story = make_fiction("Truyện gói ba biến mất CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    other = make_fiction("Truyện gói hai")
    deliver(desktop, [])  # bundle 1
    hide_three = _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE)
    file_three = _peer_file(desktop, 3, hide_three)
    assert services.pull(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()

    # Bundle 3 vanishes: next pull still hides the entry and keeps the gap at 2.
    file_three.unlink()
    assert services.pull(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert (
        SyncProblem.objects.get(machine="laptop").kind,
        SyncProblem.objects.get(machine="laptop").sequence,
    ) == (
        ProblemKind.GAP,
        2,
    )

    # Bundle 2 arrives: now the gap moves to 3 with an ask button, and entry stays hidden.
    _peer_file(desktop, 2, _edit(other.pk, other.rev, rating=6))
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 2
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.GAP, 3)
    [status_problem] = selectors.machine_status(mode=PRIVATE).problems
    assert "gói số 3" in status_problem.message
    assert status_problem.ask_sequence == 3
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()

    # Ask and receive resend in bundle 4 (gives_up=3): problem and SeenBundle end.
    services.ask_resend(machine="laptop", sequence=3, now=NOW)
    resent = _edit(
        story.pk,
        None,
        earlier=(story.rev, hide_three["rev"]),
        sensitivity_override=Sensitivity.PRIVATE,
        rating=9,
    )
    _peer_file(desktop, 4, resent, gives_up=3)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    assert not SeenBundle.objects.exists()
    assert not SyncProblem.objects.exists()
    assert Entry.objects.get(pk=story.pk).rating == 9
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_all_peer_files_vanishing_after_read_ahead_keeps_gap_problem(desktop: Path) -> None:
    story = make_fiction(
        "Truyện mọi file máy kia biến mất CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    deliver(desktop, [])  # bundle 1
    _peer_file(desktop, 3, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))
    assert services.pull(now=NOW) == 0
    assert SeenBundle.objects.filter(machine="laptop", sequence=3).exists()

    # Remove every file of `laptop` from PV-Sync, including its machine identity file.
    for path in list(desktop.iterdir()):
        if path.name.startswith("laptop"):
            path.unlink()
    SyncProblem.objects.filter(machine="laptop").delete()

    assert services.pull(now=NOW) == 0
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.GAP, 2)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_given_up_gap_stays_hidden_until_resend_applies_then_sender_version_counts(
    desktop: Path,
) -> None:
    story = make_fiction("Truyện bỏ hẳn gửi lại CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1
    deliver(desktop, [])  # bundle 1
    hide_three = _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE)
    _peer_file(desktop, 3, hide_three)
    assert services.pull(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()

    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    resent = _edit(
        story.pk,
        None,
        earlier=(story.rev, hide_three["rev"]),
        rating=8,
        sensitivity_override=Sensitivity.PRIVATE,
    )
    _peer_file(desktop, 4, resent, gives_up=2)
    assert services.pull(now=NOW) == 1
    assert not SeenBundle.objects.exists()
    receipt_four = ReceivedBundle.objects.get(machine="laptop", sequence=4)
    assert receipt_four.taken_hides == {str(story.pk): False}
    assert receipt_four.pending_hides == {str(story.pk): False}
    # Still hidden and guarded while bundle 4 waits to apply.
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
        )

    assert services.apply_received(now=NOW) == 2  # bundles 1 and 4
    assert not Conflict.objects.exists()
    updated = Entry.objects.get(pk=story.pk)
    assert (updated.rating, updated.rev, updated.sensitivity_override) == (
        8,
        resent["rev"],
        Sensitivity.PRIVATE,
    )
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()
    # After apply, the owner can unhide normally.
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW)
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_record_arriving_in_two_after_hide_seen_in_three_is_never_visible_in_public(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện đến sau lệnh ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    created_record = record_now(ENTRY_ENTITY, story.pk)
    assert created_record is not None
    create_item = item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=created_record)
    hide_item = _edit(story.pk, story.rev, nsfw=True)
    forget(story.pk)

    deliver(desktop, [])  # bundle 1
    file_three = _peer_file(desktop, 3, hide_item)
    assert services.pull(now=NOW) == 0
    assert not Entry.objects.filter(pk=story.pk).exists()

    # Bundle 3 vanishes before bundle 2 arrives; 2 creates the entry as PUBLIC.
    file_three.unlink()
    _peer_file(desktop, 2, create_item)
    visible_on_commit: list[bool] = []

    class ObserveCommit(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            if name == "laptop-000002.age" and connection.in_atomic_block:
                transaction.on_commit(
                    lambda: visible_on_commit.append(
                        vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
                    )
                )
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: ObserveCommit(desktop))
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 2

    assert visible_on_commit == [False]
    assert Entry.objects.filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).nsfw is True
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_replaced_bundle_three_merges_hides_and_keeps_nsfw(desktop: Path) -> None:
    first = make_fiction("Truyện A CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    second = make_fiction("Truyện B CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    deliver(desktop, [])  # bundle 1; 2 missing

    _peer_file(desktop, 3, _edit(first.pk, first.rev, nsfw=True))
    assert services.pull(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=first.pk).exists()
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=second.pk).exists()

    # Replace bundle 3 with another valid bundle 3 that hides only B (not A): both stay hidden.
    _peer_file(
        desktop,
        3,
        _edit(second.pk, second.rev, sensitivity_override=Sensitivity.PRIVATE),
    )
    assert services.pull(now=NOW) == 0

    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=first.pk).exists()
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=second.pk).exists()
    seen = SeenBundle.objects.get(machine="laptop", sequence=3)
    assert seen.hides == {str(first.pk): True, str(second.pk): False}
    assert Entry.objects.get(pk=first.pk).nsfw is True

    # A further replacement with a plain PRIVATE hide on A never downgrades A from NSFW.
    _peer_file(
        desktop,
        3,
        _edit(first.pk, first.rev, nsfw=False, sensitivity_override=Sensitivity.PRIVATE),
    )
    assert services.pull(now=NOW) == 0
    seen.refresh_from_db()
    assert seen.hides == {str(first.pk): True, str(second.pk): False}
    assert Entry.objects.get(pk=first.pk).nsfw is True


@pytest.mark.django_db
@pytest.mark.parametrize("v2_case", ["shows_a", "omits_a", "downgrades_nsfw", "absent_until_2"])
def test_replaced_bundle_three_keeps_v1_hide_after_two_and_three_apply(
    desktop: Path, v2_case: str
) -> None:
    first = make_fiction("Truyện A bị thay gói ba CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    second = make_fiction("Truyện B ở gói ba thay thế CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    first_public = record_now(ENTRY_ENTITY, first.pk)
    assert first_public is not None
    assert services.push(now=NOW) == 1
    original_rev = first.rev
    deliver(desktop, [])  # bundle 1; 2 missing

    # Build bundle 2 and bundle 3 v1/v2 records from the original PUBLIC snapshot.
    v1_nsfw = v2_case == "downgrades_nsfw"
    v1_hide = _edit(
        first.pk,
        original_rev,
        nsfw=v1_nsfw,
        sensitivity_override=Sensitivity.PUBLIC if v1_nsfw else Sensitivity.PRIVATE,
    )
    create_in_two = item(ENTRY_ENTITY, first.pk, base=None, rev=original_rev, record=first_public)
    if v2_case == "absent_until_2":
        forget(first.pk)

    _peer_file(desktop, 3, v1_hide)
    assert services.pull(now=NOW) == 0
    assert SeenBundle.objects.get(machine="laptop", sequence=3).hides == {str(first.pk): v1_nsfw}

    # Replace bundle 3 with v2 before bundle 2 arrives.
    if v2_case == "shows_a":
        v2_rev = new_id()
        shown_record = with_rev(json.loads(json.dumps(first_public, default=bundle.encode)), v2_rev)
        shown_record["entry"]["rating"] = 5
        shown_record["entry"]["nsfw"] = False
        shown_record["entry"]["sensitivity_override"] = Sensitivity.PUBLIC
        v2_items = [
            item(ENTRY_ENTITY, first.pk, base=original_rev, rev=v2_rev, record=shown_record)
        ]
        expected_base = v2_rev
    elif v2_case == "downgrades_nsfw":
        v2_rev = new_id()
        plain_record = with_rev(json.loads(json.dumps(first_public, default=bundle.encode)), v2_rev)
        plain_record["entry"]["nsfw"] = False
        plain_record["entry"]["sensitivity_override"] = Sensitivity.PRIVATE
        v2_items = [
            item(ENTRY_ENTITY, first.pk, base=original_rev, rev=v2_rev, record=plain_record)
        ]
        expected_base = v2_rev
    else:
        v2_items = [_edit(second.pk, second.rev, sensitivity_override=Sensitivity.PRIVATE)]
        expected_base = original_rev

    _peer_file(desktop, 3, *v2_items)
    _peer_file(desktop, 2, *([create_in_two] if v2_case == "absent_until_2" else []))
    assert services.pull(now=NOW) == 2
    assert not SeenBundle.objects.exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=3).taken_hides == {
        str(first.pk): v1_nsfw
    }

    assert services.apply_received(now=NOW) == 3

    assert not Conflict.objects.exists()
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=first.pk).exists()
    here = Entry.objects.get(pk=first.pk)
    assert here.nsfw is v1_nsfw
    if not v1_nsfw:
        assert here.sensitivity_override == Sensitivity.PRIVATE
    [change] = SyncChange.objects.filter(entity_id=first.pk, sent_at__isnull=True)
    assert (change.base_rev, change.rev) == (expected_base, here.rev)
    sent_seq = services.push(now=NOW)
    assert sent_seq is not None
    sent = bundle.read_bundle(
        (desktop / bundle.bundle_file_name("desktop", sent_seq)).read_bytes(), secret=SECRET
    )
    [sent_item] = [row for row in sent.changes if row["id"] == str(first.pk)]
    assert (sent_item["base_rev"], sent_item["rev"]) == (str(expected_base), str(here.rev))


@pytest.mark.django_db
def test_normal_gap_filled_clears_provisional_clash_hide_without_false_conflict(
    desktop: Path,
) -> None:
    holder = make_account(
        "Kênh giữ ID", handle="kenh_giu", external_id="acc-x", override=Sensitivity.PUBLIC
    )
    assert services.push(now=NOW) == 1
    holder_rev = holder.rev

    # Build bundle 1 (frees external_id="acc-x") and bundle 3 (creates account A PUBLIC with it).
    free_record = record_now(ENTRY_ENTITY, holder.pk)
    assert free_record is not None
    free_record["module"]["row"]["external_id"] = None
    free_rev = new_id()
    free_item = item(
        ENTRY_ENTITY,
        holder.pk,
        base=holder_rev,
        rev=free_rev,
        record=with_rev(free_record, free_rev),
    )

    account_a = make_account(
        "Kênh A công khai", handle="kenh_a", external_id="acc-temp", override=Sensitivity.PUBLIC
    )
    a_record = record_now(ENTRY_ENTITY, account_a.pk)
    assert a_record is not None
    a_record["module"]["row"]["external_id"] = "acc-x"
    a_rev = account_a.rev
    create_a = item(ENTRY_ENTITY, account_a.pk, base=None, rev=a_rev, record=a_record)
    edit_a_rev = new_id()
    edit_a_record = with_rev(json.loads(json.dumps(a_record, default=bundle.encode)), edit_a_rev)
    edit_a_record["entry"]["rating"] = 8
    edit_a = item(ENTRY_ENTITY, account_a.pk, base=a_rev, rev=edit_a_rev, record=edit_a_record)
    forget(account_a.pk)

    # Pull while bundle 1 is not applied yet and bundle 2 is missing: bundle 3 clashes on trial
    # write and is remembered as a provisional hide in SeenBundle.
    _peer_file(desktop, 1, free_item)
    _peer_file(desktop, 3, create_a)
    assert services.pull(now=NOW) == 1
    seen = SeenBundle.objects.get(machine="laptop", sequence=3)
    assert seen.hides == {str(account_a.pk): False}

    # Bundle 1 applies (freeing external_id="acc-x"), then bundle 2 arrives and bundle 3 is
    # received with the exact same bytes.
    assert services.apply_received(now=NOW) == 1
    _peer_file(desktop, 2)
    assert services.pull(now=NOW) == 2
    assert not SeenBundle.objects.exists()
    receipt_three = ReceivedBundle.objects.get(machine="laptop", sequence=3)
    assert receipt_three.pending_hides == {}
    assert receipt_three.taken_hides == {}

    assert services.apply_received(now=NOW) == 2
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=account_a.pk).exists()
    assert not SyncChange.objects.filter(entity_id=account_a.pk, sent_at__isnull=True).exists()
    assert not Conflict.objects.exists()

    # Bundle 4 edits A based on bundle 3's rev: applies cleanly without a false conflict.
    _peer_file(desktop, 4, edit_a)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=account_a.pk).exists()
    assert (Entry.objects.get(pk=account_a.pk).rev, Entry.objects.get(pk=account_a.pk).rating) == (
        edit_a_rev,
        8,
    )
    assert not SyncChange.objects.filter(entity_id=account_a.pk, sent_at__isnull=True).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("v2_case", ["shows_a", "omits_a"])
def test_replaced_bundle_three_read_ahead_then_received_with_same_bytes_keeps_v1_hide(
    desktop: Path, v2_case: str
) -> None:
    first = make_fiction("Truyện A đọc trước hai lần CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    second = make_fiction("Truyện B đọc trước hai lần CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    first_public = record_now(ENTRY_ENTITY, first.pk)
    assert first_public is not None
    assert services.push(now=NOW) == 1
    original_rev = first.rev
    deliver(desktop, [])  # bundle 1; 2 missing

    # Pull 1 sees v1 (hides A).
    _peer_file(desktop, 3, _edit(first.pk, original_rev, sensitivity_override=Sensitivity.PRIVATE))
    assert services.pull(now=NOW) == 0
    assert SeenBundle.objects.get(machine="laptop", sequence=3).replaced is False

    # Replace 3 with v2 while 2 is still missing, then pull again so SeenBundle caches v2.
    if v2_case == "shows_a":
        v2_rev = new_id()
        shown = with_rev(json.loads(json.dumps(first_public, default=bundle.encode)), v2_rev)
        shown["entry"]["rating"] = 5
        shown["entry"]["nsfw"] = False
        shown["entry"]["sensitivity_override"] = Sensitivity.PUBLIC
        v2_items = [item(ENTRY_ENTITY, first.pk, base=original_rev, rev=v2_rev, record=shown)]
        expected_base = v2_rev
    else:
        v2_items = [_edit(second.pk, second.rev, sensitivity_override=Sensitivity.PRIVATE)]
        expected_base = original_rev
    _peer_file(desktop, 3, *v2_items)
    assert services.pull(now=NOW) == 0
    assert SeenBundle.objects.get(machine="laptop", sequence=3).replaced is True

    # Now bundle 2 arrives and v2 is received with the EXACT SAME bytes that SeenBundle cached.
    _peer_file(desktop, 2)
    assert services.pull(now=NOW) == 2
    assert not SeenBundle.objects.exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=3).taken_hides == {
        str(first.pk): False
    }

    assert services.apply_received(now=NOW) == 3
    assert not Conflict.objects.exists()
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=first.pk).exists()
    here = Entry.objects.get(pk=first.pk)
    assert here.sensitivity_override == Sensitivity.PRIVATE
    [change] = SyncChange.objects.filter(entity_id=first.pk, sent_at__isnull=True)
    assert (change.base_rev, change.rev) == (expected_base, here.rev)


@pytest.mark.django_db
def test_replaced_bundle_three_with_refused_item_keeps_seen_hide_across_public_edit_in_two(
    desktop: Path,
) -> None:
    first = make_fiction("Truyện A gói ba bị từ chối CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    second = make_fiction("Truyện B gói ba bị từ chối CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    first_public = record_now(ENTRY_ENTITY, first.pk)
    assert first_public is not None
    original_rev = first.rev
    deliver(desktop, [])  # bundle 1; 2 missing

    _peer_file(desktop, 3, _edit(first.pk, original_rev, nsfw=True))
    assert services.pull(now=NOW) == 0

    # Replace 3 with v2 holding a hide for B and a refused item; bundle 2 has a PUBLIC edit of A.
    _peer_file(
        desktop,
        3,
        _edit(second.pk, second.rev, sensitivity_override=Sensitivity.PRIVATE),
        {},
    )
    edit_two_rev = new_id()
    edit_two_record = with_rev(
        json.loads(json.dumps(first_public, default=bundle.encode)), edit_two_rev
    )
    edit_two_record["entry"]["rating"] = 6
    edit_two_record["entry"]["nsfw"] = False
    edit_two_record["entry"]["sensitivity_override"] = Sensitivity.PUBLIC
    _peer_file(
        desktop,
        2,
        item(ENTRY_ENTITY, first.pk, base=original_rev, rev=edit_two_rev, record=edit_two_record),
    )

    assert services.pull(now=NOW) == 2
    assert not SeenBundle.objects.exists()
    receipt_three = ReceivedBundle.objects.get(machine="laptop", sequence=3)
    assert receipt_three.pending_hides == {str(first.pk): True, str(second.pk): False}
    assert receipt_three.taken_hides == {str(first.pk): True}

    assert services.apply_received(now=NOW) == 2  # bundles 1 and 2 apply; bundle 3 refused
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=first.pk).exists()
    assert Entry.objects.get(pk=first.pk).nsfw is True
    assert Entry.objects.get(pk=first.pk).rating == 6


@pytest.mark.django_db
@pytest.mark.parametrize("malformed", ["bad_field_type", "wrong_case_entity"])
def test_malformed_item_beside_delete_after_gap_still_hides_and_bundle_is_refused(
    desktop: Path, malformed: str
) -> None:
    story = make_fiction(
        "Truyện cạnh mục sai định dạng CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    other = make_fiction("Truyện khác sai định dạng", override=Sensitivity.PUBLIC)
    [photo] = media_services.add_media(
        other.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    deliver(desktop, [])  # bundle 1; 2 missing

    valid_delete = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None, operation="tombstone"
    )
    if malformed == "bad_field_type":
        bad_item = _edit(other.pk, other.rev)
        bad_item["record"]["entry"]["created_at"] = []
    else:
        bad_item = item(
            "media.Media", photo.pk, base=photo.rev, rev=new_id(), record=None,
            operation="tombstone",
        )  # fmt: skip

    _peer_file(desktop, 3, bad_item, valid_delete)
    assert services.pull(now=NOW) == 0

    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    seen = SeenBundle.objects.get(machine="laptop", sequence=3)
    assert seen.hides == {str(story.pk): False}

    # Once bundle 2 arrives, bundle 3 is received but refused at apply; the delete hide stays.
    _peer_file(desktop, 2)
    assert services.pull(now=NOW) == 2
    assert services.apply_received(now=NOW) == 2  # bundles 1 and 2 apply; bundle 3 refused
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.CANNOT_APPLY, 3)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_damaged_two_reads_ahead_and_bad_three_is_skipped(desktop: Path) -> None:
    first = make_fiction("Truyện sau gói hai hỏng CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    second = make_fiction("Truyện sau gói ba hỏng CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    deliver(desktop, [])  # bundle 1

    (desktop / bundle.bundle_file_name("laptop", 2)).write_bytes(b"damaged bundle two")
    _peer_file(desktop, 3, _edit(first.pk, first.rev, sensitivity_override=Sensitivity.PRIVATE))
    assert services.pull(now=NOW) == 0
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.UNREADABLE, 2)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=first.pk).exists()

    # Now bundle 3 is replaced by a bad file, while bundle 4 is valid and hides `second`.
    (desktop / bundle.bundle_file_name("laptop", 3)).write_bytes(b"corrupt bundle three")
    _peer_file(desktop, 4, _edit(second.pk, second.rev, sensitivity_override=Sensitivity.PRIVATE))
    assert services.pull(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=second.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=4).exists()
    # A fresh bad bundle 5 is skipped without saving a SeenBundle row.
    (desktop / bundle.bundle_file_name("laptop", 5)).write_bytes(b"corrupt bundle five")
    assert services.pull(now=NOW) == 0
    assert not SeenBundle.objects.filter(machine="laptop", sequence=5).exists()


@pytest.mark.django_db
def test_second_pull_opens_no_file_again_and_finds_closing_bundle_four(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện kiểm số lần mở CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    deliver(desktop, [])  # bundle 1; 2 missing
    _peer_file(desktop, 3, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))

    counter = CountingCipher()
    monkeypatch.setattr(adapters, "cipher", counter)

    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 1
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()

    counter.bundle_attempts = 0
    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 0

    _peer_file(desktop, 4, gives_up=2)
    counter.bundle_attempts = 0
    assert services.pull(now=NOW) == 1
    assert counter.bundle_attempts == 1  # only bundle 4 was opened; bundle 3 was skipped
    assert not SeenBundle.objects.exists()
    assert last_received_sequence("laptop") == 4


@pytest.mark.django_db
def test_cached_gives_up_reopens_once_gap_reaches_its_range(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deliver(desktop, [])  # bundle 1; 2 and 3 missing
    _peer_file(desktop, 4, gives_up=3)  # does not close gap at 2

    counter = CountingCipher()
    monkeypatch.setattr(adapters, "cipher", counter)

    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 1
    assert SeenBundle.objects.get(machine="laptop", sequence=4).gives_up == 3

    counter.bundle_attempts = 0
    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 0

    # Bundle 2 arrives: now the gap is at 3, which bundle 4's saved gives_up closes.
    _peer_file(desktop, 2)
    counter.bundle_attempts = 0
    assert services.pull(now=NOW) == 2
    assert counter.bundle_attempts == 2  # bundle 2 and bundle 4
    assert not SeenBundle.objects.exists()
    assert last_received_sequence("laptop") == 4


@pytest.mark.django_db
def test_damaged_identity_file_still_reads_ahead_bundle_two(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction(
        "Truyện khi file định danh hỏng CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    deliver(desktop, [])  # bundle 1 received; desktop.machine.age is now in the folder
    (desktop / "laptop.machine.age").write_bytes(b"damaged identity file")
    _peer_file(desktop, 2, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))

    counter = CountingCipher()
    monkeypatch.setattr(adapters, "cipher", counter)

    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 1

    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.OTHER_PASSPHRASE, None)
    assert last_received_sequence("laptop") == 1
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=2).exists()

    # A second pull with the damaged identity file does not re-open bundle 2.
    counter.bundle_attempts = 0
    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_another_passphrase_tries_only_one_bundle(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim desktop's own name first so pull reaches _pull_machine for laptop.
    make_fiction("Truyện máy này")
    assert services.push(now=NOW) == 1

    other_secret = "một passphrase hoàn toàn khác ở máy kia"
    for sequence in (1, 2, 3):
        _peer_file(desktop, sequence, secret=other_secret)

    counter = CountingCipher()
    monkeypatch.setattr(adapters, "cipher", counter)

    assert services.pull(now=NOW) == 0
    assert counter.bundle_attempts == 1
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.OTHER_PASSPHRASE, None)
    assert not SeenBundle.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("stage", ["push", "deliver"])
def test_read_only_folder_still_reads_ahead_and_raises_same_error(
    desktop: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    story = make_fiction("Truyện khi thư mục chỉ đọc CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1  # desktop.machine.age is in the folder
    _peer_file(desktop, 1, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))

    if stage == "push":
        make_fiction("Mục mới chờ gửi")
    else:
        OutgoingBundle.objects.create(sequence=2, data=b"waiting", created_at=NOW)

    class ReadOnlyFolder(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            raise PermissionError("read-only folder")

    monkeypatch.setattr(adapters, "sync_folder", lambda: ReadOnlyFolder(desktop))

    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)

    problem = SyncProblem.objects.get(machine="desktop")
    assert (problem.kind, problem.sequence) == (ProblemKind.FOLDER, None)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=1).exists()


@pytest.mark.django_db
def test_read_ahead_runs_when_own_identity_file_is_damaged(desktop: Path) -> None:
    story = make_fiction(
        "Truyện khi định danh máy này hỏng CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    _peer_file(desktop, 1, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))
    (desktop / "desktop.machine.age").write_bytes(b"damaged own identity")

    with pytest.raises(services.PassphraseChanged):
        services.sync_now(now=NOW)

    problem = SyncProblem.objects.get(machine="desktop")
    assert (problem.kind, problem.sequence) == (ProblemKind.OWN_PASSPHRASE, None)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=1).exists()


@pytest.mark.django_db
def test_read_ahead_runs_when_own_identity_file_missing_on_read_only_folder(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction(
        "Truyện khi chưa có định danh và thư mục chỉ đọc CANARY-PRIVATE",
        override=Sensitivity.PUBLIC,
    )
    _peer_file(desktop, 1, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))
    assert not (desktop / "desktop.machine.age").exists()

    class ReadOnlyFolder(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            raise PermissionError("read-only folder")

    monkeypatch.setattr(adapters, "sync_folder", lambda: ReadOnlyFolder(desktop))

    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)

    problem = SyncProblem.objects.get(machine="desktop")
    assert (problem.kind, problem.sequence) == (ProblemKind.FOLDER, None)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=1).exists()


@pytest.mark.django_db
def test_read_ahead_runs_when_own_identity_missing_and_peer_identity_damaged(
    desktop: Path,
) -> None:
    story = make_fiction(
        "Truyện khi chưa có định danh máy này và định danh máy kia hỏng CANARY-PRIVATE",
        override=Sensitivity.PUBLIC,
    )
    _peer_file(desktop, 1, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))
    (desktop / "laptop.machine.age").write_bytes(b"damaged peer identity")
    assert not (desktop / "desktop.machine.age").exists()

    with pytest.raises(OtherMachinePassphrase):
        services.sync_now(now=NOW)

    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.OTHER_PASSPHRASE, None)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=1).exists()


@pytest.mark.django_db
def test_read_ahead_skips_only_a_peer_file_whose_metadata_cannot_be_read(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The peer's identity file fails stat() for a moment: sync stops with the folder
    # error, but read-ahead still reads the readable bundle and hides the record at once.
    story = make_fiction(
        "Truyện khi định danh máy kia tạm không đọc được CANARY-PRIVATE",
        override=Sensitivity.PUBLIC,
    )
    _peer_file(desktop, 1, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    before = files_under(desktop)
    make_unreadable(monkeypatch, desktop / "laptop.machine.age")

    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)

    assert files_under(desktop) == before
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=1).exists()


@pytest.mark.django_db
def test_read_ahead_error_never_replaces_own_sync_error(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Truyện gốc")
    assert services.push(now=NOW) == 1
    _peer_file(desktop, 1)
    make_fiction("Mục mới")

    attempted = False

    class FailingReadAndWrite(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            raise PermissionError("read-only folder")

        def read(self, name: str) -> bytes:
            nonlocal attempted
            if name == "laptop-000001.age":
                attempted = True
                raise DatabaseError("simulated read-ahead failure")
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: FailingReadAndWrite(desktop))

    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    assert attempted


@pytest.mark.django_db
def test_read_ahead_folder_listing_oserror_never_replaces_own_sync_error(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Truyện gốc")
    assert services.push(now=NOW) == 1
    make_fiction("Mục mới")

    write_failed = False
    listed_after_failure = False

    class FailingListingOnRetry(adapters.SyncFolder):
        def readable_names(self) -> list[str]:
            nonlocal listed_after_failure
            if write_failed:
                listed_after_failure = True
                raise PermissionError("folder disappeared during read-ahead")
            return super().readable_names()

        def write_new(self, name: str, data: bytes) -> None:
            nonlocal write_failed
            write_failed = True
            raise PermissionError("read-only folder")

    monkeypatch.setattr(adapters, "sync_folder", lambda: FailingListingOnRetry(desktop))

    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    assert listed_after_failure


@pytest.mark.django_db
def test_receipt_appearing_between_reading_and_saving_leaves_no_seen_bundle(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện tranh chấp lưu CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    deliver(desktop, [])  # bundle 1; 2 missing
    _peer_file(desktop, 3, _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE))

    class RacingFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            data = super().read(name)
            if name == "laptop-000003.age":
                ReceivedBundle.objects.get_or_create(
                    machine="laptop", sequence=3, defaults={"received_at": NOW}
                )
            return data

    monkeypatch.setattr(adapters, "sync_folder", lambda: RacingFolder(desktop))
    assert services.pull(now=NOW) == 0

    assert not SeenBundle.objects.filter(machine="laptop", sequence=3).exists()


@pytest.mark.django_db
def test_unhide_refused_while_seen_bundle_waits_and_allowed_after_it_ends(desktop: Path) -> None:
    story = make_fiction("Truyện chờ gỡ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    host = make_fiction("Truyện chứa ảnh chờ gỡ ẩn", override=Sensitivity.PUBLIC)
    [photo] = media_services.add_media(
        host.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    deliver(desktop, [])  # bundle 1; 2 missing
    _peer_file(
        desktop,
        3,
        _edit(story.pk, story.rev, sensitivity_override=Sensitivity.PRIVATE),
        _media_hide(photo.pk),
    )
    assert services.pull(now=NOW) == 0

    # PUBLIC selectors never expose waiting hides.
    assert selectors.pending_record_hide(ENTRY_ENTITY, story.pk, mode=PUBLIC) is None
    assert selectors.pending_record_hide(MEDIA_ENTITY, photo.pk, mode=PUBLIC) is None
    assert selectors.waiting_hides(mode=PUBLIC) == {}
    assert selectors.waiting_hides(mode=PRIVATE) == {
        str(story.pk): False,
        f"{MEDIA_ENTITY}:{photo.pk}": False,
    }

    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
        )
    with pytest.raises(media_errors.MediaUnhideWaitsForHide):
        media_services.set_private(photo.pk, mode=PRIVATE, private=False)

    # Bundle 2 arrives and both apply: hides end and unhiding works again.
    _peer_file(desktop, 2)
    assert services.pull(now=NOW) == 2
    assert services.apply_received(now=NOW) == 3
    assert not SeenBundle.objects.exists()

    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW)
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    shown = media_services.set_private(photo.pk, mode=PRIVATE, private=False)
    assert not shown.is_private


@pytest.mark.django_db
def test_absent_taken_hide_still_records_local_change_when_seen_bundle_hides_entry(
    desktop: Path,
) -> None:
    story = make_fiction(
        "Truyện đã đánh dấu ẩn bởi gói đọc trước CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    assert services.push(now=NOW) == 1
    original_rev = story.rev
    deliver(desktop, [])  # bundle 1; 2 missing
    assert services.apply_received(now=NOW) == 1

    # Bundle 3 is read ahead and provisionally stamps the entry PRIVATE without changing its rev.
    _peer_file(desktop, 3, _edit(story.pk, original_rev, sensitivity_override=Sensitivity.PRIVATE))
    assert services.pull(now=NOW) == 0
    assert SeenBundle.objects.filter(machine="laptop", sequence=3).exists()
    stamped = Entry.objects.get(pk=story.pk)
    assert (stamped.sensitivity_override, stamped.rev) == (Sensitivity.PRIVATE, original_rev)
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()

    # Now an applied receipt from another peer carries a taken hide for the same already-stamped
    # entry; applying a bundle triggers `enforce_pending_hides` -> `apply_taken_hides`.
    ReceivedBundle.objects.create(
        machine="other",
        sequence=1,
        received_at=NOW,
        applied_at=NOW,
        pending_hides={str(story.pk): False},
    )
    (desktop / bundle.bundle_file_name("other", 2)).write_bytes(
        bundle.make_bundle([], machine="other", sequence=2, now=NOW, secret=SECRET)
    )
    ReceivedBundle.objects.create(machine="other", sequence=2, received_at=NOW)
    assert services.apply_received(now=NOW) == 1

    here = Entry.objects.get(pk=story.pk)
    assert here.rev != original_rev
    assert here.sensitivity_override == Sensitivity.PRIVATE
    [change] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert (change.base_rev, change.rev) == (original_rev, here.rev)
    assert ReceivedBundle.objects.get(machine="other", sequence=1).pending_hides == {}
