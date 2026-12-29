"""A whole database travels: every synced row of a populated database, sealed in a
bundle and applied to a database that does not have them, comes back the same
(docs/modules/sync.md → Slice 4)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps
from django.db import connection
from django.db.models import ProtectedError
from pytest_django.fixtures import Settings

from apps.film.tests.factories import make_film
from apps.media import services as media
from apps.media.selectors import list_media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.sync import records, selectors, services
from apps.sync.models import Conflict, ConflictClosed, ConflictKind, Machine
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, populate, snapshot
from apps.vault import selectors as vault_selectors
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange
from shared.privacy import PrivacyMode


def _empty_of(items: list[dict[str, Any]]) -> None:
    """This database as the other machine's would be before it receives them: new records
    gone, edited seeded rows back at their base rev."""
    for i in [i for i in items if i["base_rev"] is not None]:
        model = django_apps.get_model(i["entity"])
        model._base_manager.filter(pk=i["id"]).update(rev=UUID(i["base_rev"]))
    new = [i for i in items if i["base_rev"] is None]
    while new:  # a row others point at goes after them
        kept = []
        for i in new:
            try:
                django_apps.get_model(i["entity"])._base_manager.filter(pk=i["id"]).delete()
            except ProtectedError:
                kept.append(i)
        assert len(kept) < len(new)
        new = kept


@pytest.mark.django_db
def test_a_populated_database_comes_back_whole(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    picture_id = populate()
    _, items = records.unsent_items()
    items = [dict(i, id=str(i["id"])) for i in items]
    before = snapshot()
    _empty_of(items)
    assert snapshot() != before
    deliver(drive, items)
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()
    assert snapshot() == before
    assert (
        media.read_picture(picture_id, mode=PrivacyMode.PRIVATE, small=False).data
        == private_picture()
    )
    found = vault_selectors.search_global("CANARY-PRIVATE", mode=PrivacyMode.PRIVATE, tag_ids=())
    assert found.groups  # the search index was rebuilt for what arrived
    public = vault_selectors.search_global("CANARY-PRIVATE", mode=PrivacyMode.PUBLIC, tag_ids=())
    nsfw = {entry.pk for group in found.groups for entry in group.items if entry.nsfw}
    shown = {entry.pk for group in public.groups for entry in group.items}
    assert nsfw  # the story arrived with its mark, so PUBLIC finds everything but it
    assert shown == {entry.pk for group in found.groups for entry in group.items} - nsfw
    # The name index too: a similar name finds the applied NSFW story (the match after the
    # PIN, a bare flag before it).
    kind = "fiction.fiction"
    similar = vault_selectors.find_duplicates("Truyện CANARY", mode=PrivacyMode.PRIVATE, kind=kind)
    assert similar.similar
    flagged = vault_selectors.find_duplicates("Truyện CANARY", mode=PrivacyMode.PUBLIC, kind=kind)
    assert not flagged.similar
    assert flagged.nsfw_similar


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("same_picture", [False, True], ids=["two-primary-images", "same-image"])
def test_concurrent_images_converge_after_fixing_the_clash_on_one_machine(
    keys: FakeKeys, drive: Path, same_picture: bool
) -> None:
    mode = PrivacyMode.PRIVATE
    keys.set(SECRET)
    services.set_machine_name("desktop")
    entry = make_film("Synthetic film with competing posters")
    services.sync_now(now=NOW)
    connection.ensure_connection()
    db = connection.connection
    with (
        closing(sqlite3.connect(":memory:")) as desktop,
        closing(sqlite3.connect(":memory:")) as laptop,
    ):
        db.backup(laptop)  # Both machines start with the same film and no pictures.
        [desktop_image] = media.add_media(entry.pk, mode=mode, files=[upload()], now=NOW)
        services.sync_now(now=NOW)
        db.backup(desktop)

        laptop.backup(db)
        Machine.objects.all().delete()
        services.set_machine_name("laptop")
        other = upload() if same_picture else upload(data=picture_bytes(color="blue"))
        [laptop_image] = media.add_media(entry.pk, mode=mode, files=[other], now=NOW)
        assert desktop_image.is_primary == laptop_image.is_primary is True
        services.sync_now(now=NOW)
        clash = Conflict.objects.get(closed_at__isnull=True)
        assert (clash.kind, clash.entity_id) == (ConflictKind.CLASH, desktop_image.pk)
        db.backup(laptop)

        desktop.backup(db)
        services.sync_now(now=NOW)
        clash = Conflict.objects.get(closed_at__isnull=True)
        assert (clash.kind, clash.entity_id) == (ConflictKind.CLASH, laptop_image.pk)
        db.backup(desktop)

        laptop.backup(db)
        if same_picture:
            media.trash_media(laptop_image.pk, mode=mode, now=NOW)
            media.purge_media(laptop_image.pk, mode=mode)
        else:
            media.set_primary(laptop_image.pk, mode=mode, primary=False)
        services.sync_now(now=NOW)
        assert (
            Conflict.objects.get(entity_id=desktop_image.pk).closed_how
            == ConflictClosed.APPLIED_AFTER_CLASH
        )
        expected = [(row.pk, row.is_primary) for row in list_media(entry.pk, mode=mode)]

        desktop.backup(db)
        services.sync_now(now=NOW)
        assert (
            Conflict.objects.get(entity_id=laptop_image.pk).closed_how
            == ConflictClosed.RESOLVED_THERE
        )
        assert [(row.pk, row.is_primary) for row in list_media(entry.pk, mode=mode)] == expected
        assert expected == (
            [(desktop_image.pk, True)]
            if same_picture
            else [(desktop_image.pk, True), (laptop_image.pk, False)]
        )


@pytest.mark.django_db
@pytest.mark.parametrize("reverse", [False, True])
def test_category_parent_and_child_travel_together(
    keys: FakeKeys, drive: Path, reverse: bool
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.tests.factories import make_category

    keys.set(SECRET)
    services.set_machine_name("desktop")
    parent = make_category("Cha")
    child = make_category("Con", parent_id=parent.pk)
    _, items = records.unsent_items()
    assert [(item["entity"], item["id"]) for item in items] == [
        ("finance.category", str(parent.pk)),
        ("finance.category", str(child.pk)),
    ]
    # Simulate the peer before it saw either record. Keep the outbound bundle, erase
    # these two test rows in dependency order, then deliver the original bundle.
    finance.delete_category(child.pk)
    finance.delete_category(parent.pk)
    SyncChange.objects.filter(entity_id__in=[parent.pk, child.pk]).delete()
    if reverse:
        items.reverse()  # a recovered bundle can carry records in a different order
    deliver(drive, items)
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()
    received = finance_selectors.get_category(child.pk)
    assert (received.parent_id, received.rev) == (parent.pk, child.rev)
    assert finance_selectors.get_category(parent.pk).rev == parent.rev


@pytest.mark.django_db
def test_sync_holds_category_move_that_would_make_a_cycle(keys: FakeKeys, drive: Path) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.tests.factories import make_category
    from apps.sync.models import ConflictKind
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    first, second = make_category("Một"), make_category("Hai")
    # The laptop moved the second top-level category under the first. Independently,
    # this machine moved the first under the second, then received that laptop change.
    label = "finance.category"
    peer = record_now(label, second.pk)
    assert peer is not None
    peer["row"]["parent_id"] = first.pk
    rev = new_id()
    incoming = item(label, second.pk, base=second.rev, rev=rev, record=with_rev(peer, rev))
    finance.update_category(first.pk, changes={"parent": second.pk})
    deliver(drive, [incoming])

    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity=label, entity_id=second.pk)
    assert conflict.kind == ConflictKind.CLASH
    assert finance_selectors.get_category(second.pk).parent_id is None
    assert finance_selectors.get_category(first.pk).parent_id == second.pk


@pytest.mark.django_db
def test_sync_holds_a_received_category_flow_change(keys: FakeKeys, drive: Path) -> None:
    from apps.finance.models import CategoryFlow
    from apps.finance.tests.factories import make_category
    from apps.sync.models import ConflictKind
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    category = make_category()
    old_rev = category.rev
    label = "finance.category"
    peer = record_now(label, category.pk)
    assert peer is not None
    peer["row"]["flow"] = CategoryFlow.INCOME
    rev = new_id()
    deliver(
        drive, [item(label, category.pk, base=category.rev, rev=rev, record=with_rev(peer, rev))]
    )

    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity=label, entity_id=category.pk)
    assert conflict.kind == ConflictKind.CLASH
    category.refresh_from_db()
    assert (category.flow, category.rev) == (CategoryFlow.EXPENSE, old_rev)


@pytest.mark.django_db
def test_sync_accepts_a_new_received_wallet(keys: FakeKeys, drive: Path) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance.tests.factories import make_wallet
    from apps.sync.tests.laptop import forget, item, record_now

    keys.set(SECRET)
    services.set_machine_name("desktop")
    wallet = make_wallet("Ví mới")
    incoming = record_now("vault.entry", wallet.pk)
    assert incoming is not None
    wallet_id, wallet_rev, wallet_currency = wallet.pk, wallet.rev, wallet.currency_id
    forget(wallet_id)

    deliver(drive, [item("vault.entry", wallet_id, base=None, rev=wallet_rev, record=incoming)])
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()
    received = finance_selectors.get_wallet(wallet_id, mode=PrivacyMode.PRIVATE)
    assert (received.currency_id, received.rev) == (wallet_currency, wallet_rev)


@pytest.mark.django_db
def test_sync_holds_received_wallet_currency_change_and_keep_here_resolves_it(
    keys: FakeKeys, drive: Path
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance.tests.factories import currency_id, make_wallet
    from apps.sync.models import ConflictClosed, ConflictKind
    from apps.sync.services.resolve import Seen, keep_here
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    wallet = make_wallet("Ví tiền tệ")
    vnd, usd, old_rev = wallet.currency_id, currency_id("USD"), wallet.rev
    peer = record_now("vault.entry", wallet.pk)
    assert peer is not None
    peer["module"]["row"]["currency_id"] = usd
    rev = new_id()
    deliver(
        drive,
        [item("vault.entry", wallet.pk, base=old_rev, rev=rev, record=with_rev(peer, rev))],
    )

    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity="vault.entry", entity_id=wallet.pk)
    assert conflict.kind == ConflictKind.CLASH
    wallet.refresh_from_db()
    assert (wallet.currency_id, wallet.rev) == (vnd, old_rev)

    keep_here(conflict.pk, mode=PrivacyMode.PRIVATE, seen=Seen(here=old_rev, there=rev), now=NOW)
    conflict.refresh_from_db()
    assert conflict.closed_how == ConflictClosed.KEPT_HERE
    current = finance_selectors.get_wallet(wallet.pk, mode=PrivacyMode.PRIVATE)
    assert current.currency_id == vnd
    assert current.rev != old_rev
    change = SyncChange.objects.get(entity="vault.entry", entity_id=wallet.pk, rev=current.rev)
    assert change.base_rev == rev


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["trash", "delete"])
def test_sync_holds_wallet_trash_or_delete_when_local_entry_exists_and_keep_here_restores_it(
    keys: FakeKeys, drive: Path, operation: str
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry, LedgerFlow
    from apps.finance.tests.factories import NOW as FIN_NOW
    from apps.finance.tests.factories import make_wallet
    from apps.sync.models import ConflictClosed, ConflictKind
    from apps.sync.services.resolve import Seen, TakeClash, keep_here, take_there
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    wallet = make_wallet("Ví giữ")
    other = make_wallet("Ví nhận")
    old_rev = wallet.rev
    peer = record_now("vault.entry", wallet.pk)
    assert peer is not None
    # A local transfer only on this machine names `wallet`.
    entry = finance.create_ledger_entry(
        mode=PrivacyMode.PRIVATE,
        now=FIN_NOW,
        flow=LedgerFlow.TRANSFER,
        wallet_id=wallet.pk,
        to_wallet_id=other.pk,
        amount="50000",
        note="Chỉ có ở máy này",
    )
    rev = new_id()
    if operation == "trash":
        peer["entry"]["deleted_at"] = NOW.isoformat()
        incoming = item("vault.entry", wallet.pk, base=old_rev, rev=rev, record=with_rev(peer, rev))
    else:
        incoming = item(
            "vault.entry", wallet.pk, base=old_rev, rev=rev, record=None, operation="tombstone"
        )
    deliver(drive, [incoming])

    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity="vault.entry", entity_id=wallet.pk)
    expected_kind = ConflictKind.DELETED_WITH_NEW if operation == "delete" else ConflictKind.CLASH
    assert conflict.kind == expected_kind
    # Wallet, entry and both balances are untouched.
    assert finance_selectors.get_wallet(wallet.pk, mode=PrivacyMode.PRIVATE).balance == 1450000
    assert finance_selectors.get_wallet(other.pk, mode=PrivacyMode.PRIVATE).balance == 1550000
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()

    detail = selectors.conflict_detail(conflict.pk, mode=PrivacyMode.PRIVATE)
    assert detail is not None
    seen = Seen(here=old_rev, there=rev, new_here=detail.new_here_digest)
    with pytest.raises(TakeClash):
        take_there(conflict.pk, mode=PrivacyMode.PRIVATE, seen=seen, now=NOW)
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()

    # Mark prior outbox rows sent so the assertion below proves keep_here queues a new resend.
    SyncChange.objects.filter(sent_at__isnull=True).update(sent_at=NOW)
    keep_here(conflict.pk, mode=PrivacyMode.PRIVATE, seen=seen, now=NOW)
    conflict.refresh_from_db()
    assert conflict.closed_how == ConflictClosed.KEPT_HERE
    current = finance_selectors.get_wallet(wallet.pk, mode=PrivacyMode.PRIVATE)
    assert current.deleted_at is None
    assert current.rev != old_rev
    wallet_change = SyncChange.objects.get(
        entity="vault.entry", entity_id=wallet.pk, rev=current.rev
    )
    assert (wallet_change.operation, wallet_change.base_rev) == ("upsert", rev)
    if operation == "delete":
        # Keeping a wallet deleted there resends its dependent entries as new.
        entry.refresh_from_db()
        assert SyncChange.objects.filter(
            entity="finance.ledgerentry",
            entity_id=entry.pk,
            rev=entry.rev,
            operation="upsert",
            base_rev__isnull=True,
            sent_at__isnull=True,
        ).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["trash", "delete"])
@pytest.mark.parametrize("wallet_first", [False, True])
def test_sync_applies_wallet_trash_or_delete_when_entries_deleted_in_same_bundle(
    keys: FakeKeys, drive: Path, operation: str, wallet_first: bool
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry, LedgerFlow, Wallet
    from apps.finance.tests.factories import NOW as FIN_NOW
    from apps.finance.tests.factories import make_category, make_wallet
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    wallet = make_wallet("Ví sẽ xóa")
    category = make_category("Chi sẽ xóa")
    entry = finance.create_ledger_entry(
        mode=PrivacyMode.PRIVATE,
        now=FIN_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="25000",
        note="Sẽ xóa cùng gói",
    )
    peer = record_now("vault.entry", wallet.pk)
    assert peer is not None
    wallet_rev, entry_del_rev = new_id(), new_id()
    if operation == "trash":
        peer["entry"]["deleted_at"] = NOW.isoformat()
        wallet_item = item(
            "vault.entry",
            wallet.pk,
            base=wallet.rev,
            rev=wallet_rev,
            record=with_rev(peer, wallet_rev),
        )
    else:
        wallet_item = item(
            "vault.entry",
            wallet.pk,
            base=wallet.rev,
            rev=wallet_rev,
            record=None,
            operation="tombstone",
        )
    entry_item = item(
        "finance.ledgerentry",
        entry.pk,
        base=entry.rev,
        rev=entry_del_rev,
        record=None,
        operation="tombstone",
    )
    bundle_items = [wallet_item, entry_item] if wallet_first else [entry_item, wallet_item]
    deliver(drive, bundle_items)

    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()
    assert not LedgerEntry.objects.filter(pk=entry.pk).exists()
    if operation == "trash":
        assert Wallet.objects.get(pk=wallet.pk).deleted_at is not None
        assert finance_selectors.list_wallets(mode=PrivacyMode.PRIVATE) == []
    else:
        assert not Wallet.objects.filter(pk=wallet.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_place_last_visited_on_arrives_as_it_is(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.location import selectors as location_selectors
    from apps.location import services as location
    from apps.location.tests.factories import make_place
    from apps.sync.tests.laptop import TwoMachines

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)

    place = make_place("Quán đồng bộ ngày", now=NOW, last_visited_on="05/2019")
    machines.sync_both()

    arrived = location_selectors.get_place(place.pk, mode=PrivacyMode.PRIVATE)
    assert arrived.last_visited_on == "2019-05"
    assert not Conflict.objects.exists()

    location.update_place(
        place.pk, mode=PrivacyMode.PRIVATE, now=NOW, changes={"last_visited_on": "2020"}
    )
    machines.sync_both()

    assert location_selectors.get_place(place.pk, mode=PrivacyMode.PRIVATE).last_visited_on == (
        "2020"
    )
    assert not Conflict.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_place_price_travels_and_missing_currency_waits_as_missing_link(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.location import selectors as location_selectors
    from apps.location import services as location
    from apps.location.tests.factories import make_place
    from apps.sync.tests.laptop import TwoMachines, item, record_now
    from apps.vault import services as vault_services
    from apps.vault.models import Currency
    from shared.ids import new_id

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    vault_services.load_reference_data()
    machines = TwoMachines(settings.DATA_DIR)
    vnd = Currency.objects.get(code="VND")
    usd = Currency.objects.get(code="USD")

    place = make_place("Quán đồng bộ giá", now=NOW, price="50k-80k")
    machines.sync_both()

    arrived = location_selectors.get_place(place.pk, mode=PrivacyMode.PRIVATE)
    assert (arrived.price_low, arrived.price_high, arrived.currency_id) == (
        50_000,
        80_000,
        vnd.pk,
    )
    assert not Conflict.objects.exists()

    location.update_place(
        place.pk,
        mode=PrivacyMode.PRIVATE,
        now=NOW,
        changes={"price": "12.50", "currency": usd.pk},
    )
    machines.sync_both()
    updated = location_selectors.get_place(place.pk, mode=PrivacyMode.PRIVATE)
    assert (updated.price_low, updated.price_high, updated.currency_id) == (1_250, None, usd.pk)
    assert not Conflict.objects.exists()

    # A place referencing a currency missing on the receiving machine is held as MISSING_LINK.
    missing_place = make_place("Quán thiếu tiền tệ", now=NOW, price="50.000")
    rec = record_now(ENTRY_ENTITY, missing_place.pk)
    assert rec is not None
    rec["module"]["row"]["currency_id"] = new_id()
    Entry.objects.filter(pk=missing_place.pk).delete()
    SyncChange.objects.filter(entity_id=missing_place.pk).delete()

    deliver(
        drive,
        [item(ENTRY_ENTITY, missing_place.pk, base=None, rev=missing_place.rev, record=rec)],
    )
    services.apply_received(now=NOW)
    held = Conflict.objects.get(entity_id=missing_place.pk, closed_at__isnull=True)
    assert held.kind == ConflictKind.MISSING_LINK


@pytest.mark.django_db(transaction=True)
def test_ledger_not_duplicate_mark_travels_to_the_other_machine(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import duplicates as finance_duplicates
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)
    assert finance_duplicates.count_duplicate_groups(mode=PrivacyMode.PUBLIC) == 1

    finance.mark_not_duplicates([first.pk, second.pk], mode=PrivacyMode.PUBLIC)
    machines.sync_both()

    assert not Conflict.objects.exists()
    assert finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).not_duplicate
    assert finance_selectors.get_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC).not_duplicate
    assert finance_duplicates.count_duplicate_groups(mode=PrivacyMode.PUBLIC) == 0


def _two_machine_pair(keys: FakeKeys, tmp_path: Path, settings: Settings) -> tuple[Any, Any, Any]:
    machines, [first, second] = _two_machine_group(keys, tmp_path, settings, (10, 10))
    return machines, first, second


@pytest.mark.django_db(transaction=True)
def test_marking_same_group_on_both_machines_syncs_without_conflict_or_bounce(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)
    ids = [first.pk, second.pk]

    # Laptop marks, then desktop marks the same two entries before any sync.
    finance.mark_not_duplicates(ids, mode=PrivacyMode.PUBLIC)
    machines.on("desktop")
    finance.mark_not_duplicates(ids, mode=PrivacyMode.PUBLIC)

    # Sync both ways; no conflicts, both marked, and nothing left unsent to bounce back.
    machines.sync_both()
    machines.sync_both()
    assert not Conflict.objects.exists()
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert all(
        finance_selectors.get_ledger_entry(pk, mode=PrivacyMode.PUBLIC).not_duplicate for pk in ids
    )
    machines.on("laptop")
    assert not Conflict.objects.exists()
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert all(
        finance_selectors.get_ledger_entry(pk, mode=PrivacyMode.PUBLIC).not_duplicate for pk in ids
    )


@pytest.mark.django_db(transaction=True)
def test_mark_untick_mark_again_produces_distinct_revs_and_syncs(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.tests.factories import NOW as FIN_NOW

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)
    ids = [first.pk, second.pk]
    revs: list[UUID] = [finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).rev]

    finance.mark_not_duplicates(ids, mode=PrivacyMode.PUBLIC)
    revs.append(finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).rev)
    machines.sync_both()  # laptop -> desktop

    machines.on("laptop")
    finance.update_ledger_entry(
        first.pk, mode=PrivacyMode.PUBLIC, now=FIN_NOW, changes={"not_duplicate": False}
    )
    revs.append(finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).rev)
    finance.mark_not_duplicates([first.pk], mode=PrivacyMode.PUBLIC)
    revs.append(finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).rev)

    assert len(set(revs)) == 4
    machines.sync_both()  # laptop -> desktop
    assert not Conflict.objects.exists()
    arrived = finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)
    assert (arrived.not_duplicate, arrived.rev) == (True, revs[-1])


@pytest.mark.django_db(transaction=True)
def test_note_edit_then_mark_against_mark_only_raises_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.tests.factories import NOW as FIN_NOW

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)

    # Laptop edits note then marks; desktop only marks.
    finance.update_ledger_entry(
        first.pk, mode=PrivacyMode.PUBLIC, now=FIN_NOW, changes={"note": "Ghi chú laptop"}
    )
    finance.mark_not_duplicates([first.pk, second.pk], mode=PrivacyMode.PUBLIC)
    laptop_rev = finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).rev

    machines.on("desktop")
    finance.mark_not_duplicates([first.pk, second.pk], mode=PrivacyMode.PUBLIC)
    desktop_rev = finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).rev
    assert laptop_rev != desktop_rev

    machines.sync_both()  # desktop -> laptop
    assert Conflict.objects.filter(
        entity="finance.ledgerentry", entity_id=first.pk, closed_at__isnull=True
    ).exists()
    assert not Conflict.objects.filter(
        entity="finance.ledgerentry", entity_id=second.pk, closed_at__isnull=True
    ).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first_pusher", ["desktop", "laptop"])
def test_mark_on_one_machine_and_mark_then_note_edit_on_other_applies_without_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first_pusher: str
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.tests.factories import NOW as FIN_NOW

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)

    # Laptop marks then edits note; desktop only marks.
    finance.mark_not_duplicates([first.pk, second.pk], mode=PrivacyMode.PUBLIC)
    finance.update_ledger_entry(
        first.pk, mode=PrivacyMode.PUBLIC, now=FIN_NOW, changes={"note": "Ghi chú sau đánh dấu"}
    )
    machines.on("desktop")
    finance.mark_not_duplicates([first.pk, second.pk], mode=PrivacyMode.PUBLIC)

    machines.on(first_pusher)
    machines.sync_both()
    machines.sync_both()
    assert not Conflict.objects.exists()
    arrived = finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)
    assert (arrived.not_duplicate, arrived.note) == (True, "Ghi chú sau đánh dấu")
    other = "laptop" if first_pusher == "desktop" else "desktop"
    machines.on(other)
    assert not Conflict.objects.exists()
    on_other = finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)
    assert (on_other.not_duplicate, on_other.note) == (True, "Ghi chú sau đánh dấu")


@pytest.mark.django_db(transaction=True)
def test_opposite_duplicate_deletes_meet_as_conflicts_and_can_be_restored(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry
    from apps.sync.services.resolve import Seen, take_there

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)

    # Laptop deletes second, desktop deletes first, before syncing.
    finance.delete_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC)
    machines.on("desktop")
    finance.delete_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)

    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)

    # Both conflicts are open on desktop: second stays here, first can be restored via take_there.
    conflicts = {
        c.entity_id: c
        for c in Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True)
    }
    assert set(conflicts) == {first.pk, second.pk}
    assert LedgerEntry.objects.filter(pk=second.pk).exists()
    assert not LedgerEntry.objects.filter(pk=first.pk).exists()

    first_conflict = conflicts[first.pk]
    detail = selectors.conflict_detail(first_conflict.pk, mode=PrivacyMode.PRIVATE)
    assert detail is not None
    take_there(
        first_conflict.pk,
        mode=PrivacyMode.PRIVATE,
        seen=Seen(
            here=detail.here_rev,
            there=detail.there_rev,
            new_here=detail.new_here_digest,
        ),
        now=NOW,
    )
    assert finance_selectors.get_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC).pk == first.pk
    assert finance_selectors.get_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC).pk == second.pk


@pytest.mark.django_db(transaction=True)
def test_same_duplicate_delete_on_both_machines_syncs_without_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)

    # Both machines delete first before syncing.
    finance.delete_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)
    machines.on("desktop")
    finance.delete_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)

    machines.sync_both()
    machines.sync_both()
    assert not Conflict.objects.exists()
    assert not LedgerEntry.objects.filter(pk=first.pk).exists()
    kept_desktop = finance_selectors.get_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC)

    machines.on("laptop")
    assert not Conflict.objects.exists()
    assert not LedgerEntry.objects.filter(pk=first.pk).exists()
    kept_laptop = finance_selectors.get_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC)
    assert kept_laptop.rev == kept_desktop.rev


@pytest.mark.django_db(transaction=True)
def test_single_machine_duplicate_delete_syncs_without_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import selectors as finance_selectors
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry

    machines, first, second = _two_machine_pair(keys, tmp_path, settings)

    # Only laptop deletes first; desktop does nothing.
    finance.delete_ledger_entry(first.pk, mode=PrivacyMode.PUBLIC)
    machines.sync_both()  # laptop -> desktop

    assert not Conflict.objects.exists()
    assert not LedgerEntry.objects.filter(pk=first.pk).exists()
    kept_desktop = finance_selectors.get_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC)

    machines.on("laptop")
    assert not Conflict.objects.exists()
    assert not LedgerEntry.objects.filter(pk=first.pk).exists()
    assert finance_selectors.get_ledger_entry(second.pk, mode=PrivacyMode.PUBLIC).rev == (
        kept_desktop.rev
    )


def _two_machine_group(
    keys: FakeKeys, tmp_path: Path, settings: Settings, days: tuple[int, ...]
) -> tuple[Any, list[Any]]:
    from datetime import date

    from apps.finance.tests.factories import book, make_category, make_wallet
    from apps.sync.tests.laptop import TwoMachines
    from apps.vault.models import Currency

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir(exist_ok=True)
    keys.set(SECRET)
    Currency.objects.get_or_create(
        code="VND",
        defaults={
            "name_vi": "Đồng Việt Nam",
            "name_en": "Vietnamese dong",
            "symbol": "₫",
            "minor_units": 0,
        },
    )
    machines = TwoMachines(settings.DATA_DIR)
    wallet = make_wallet("Ví đồng bộ", opened_on=date(2026, 1, 1))
    category = make_category("Cà phê đồng bộ")
    rows = [book(wallet, category, "45000", occurred_on=date(2026, 12, day)) for day in days]
    machines.sync_both()  # desktop -> laptop
    return machines, rows


@pytest.mark.django_db(transaction=True)
def test_opposite_deletes_of_marked_rows_brought_back_by_new_entry_raise_conflicts(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry

    machines, [a, b, c] = _two_machine_group(keys, tmp_path, settings, (1, 2, 3))
    # Mark A and B, sync both ways so both machines start with A and B marked and C unmarked.
    finance.mark_not_duplicates([a.pk, b.pk], mode=PrivacyMode.PUBLIC)
    machines.sync_both()  # laptop -> desktop

    # Before any sync: desktop deletes A, laptop deletes B.
    assert set(LedgerEntry.objects.filter(not_duplicate=True).values_list("pk", flat=True)) == {
        a.pk,
        b.pk,
    }
    finance.delete_ledger_entry(a.pk, mode=PrivacyMode.PUBLIC)
    machines.on("laptop")
    assert set(LedgerEntry.objects.filter(not_duplicate=True).values_list("pk", flat=True)) == {
        a.pk,
        b.pk,
    }
    finance.delete_ledger_entry(b.pk, mode=PrivacyMode.PUBLIC)

    machines.sync_both()  # laptop -> desktop
    machines.sync_both()  # desktop -> laptop (now on laptop)

    laptop_conflicts = set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    laptop_live = set(LedgerEntry.objects.values_list("pk", flat=True))
    machines.on("desktop")
    desktop_conflicts = set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    desktop_live = set(LedgerEntry.objects.values_list("pk", flat=True))

    assert {a.pk, b.pk} <= laptop_conflicts
    assert {a.pk, b.pk} <= desktop_conflicts
    assert a.pk in laptop_live
    assert b.pk in desktop_live
    assert c.pk in laptop_live & desktop_live


@pytest.mark.django_db(transaction=True)
def test_four_day_chain_opposite_deletes_preserve_middle_rows_with_conflicts(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry

    machines, [d1, d3, d5, d7] = _two_machine_group(keys, tmp_path, settings, (1, 3, 5, 7))

    # Laptop deletes 7 then 5; desktop deletes 1 then 3.
    finance.delete_ledger_entry(d7.pk, mode=PrivacyMode.PUBLIC)
    finance.delete_ledger_entry(d5.pk, mode=PrivacyMode.PUBLIC)
    machines.on("desktop")
    finance.delete_ledger_entry(d1.pk, mode=PrivacyMode.PUBLIC)
    finance.delete_ledger_entry(d3.pk, mode=PrivacyMode.PUBLIC)

    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)

    desktop_conflicts = set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    desktop_live = set(LedgerEntry.objects.values_list("pk", flat=True))
    machines.on("laptop")
    laptop_conflicts = set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    laptop_live = set(LedgerEntry.objects.values_list("pk", flat=True))

    # Neither side loses the group: d3 survives on laptop, d5 on desktop, both open conflicts.
    assert {d3.pk, d5.pk} <= desktop_conflicts
    assert {d3.pk, d5.pk} <= laptop_conflicts
    assert d3.pk in laptop_live
    assert d5.pk in desktop_live


@pytest.mark.django_db(transaction=True)
def test_three_equal_rows_one_deleted_against_two_raises_conflicts_for_all_three(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.finance import services as finance
    from apps.finance.models import LedgerEntry

    machines, [e1, e2, e3] = _two_machine_group(keys, tmp_path, settings, (1, 1, 1))

    # Laptop deletes e2 then e3; desktop deletes e1.
    finance.delete_ledger_entry(e2.pk, mode=PrivacyMode.PUBLIC)
    finance.delete_ledger_entry(e3.pk, mode=PrivacyMode.PUBLIC)
    machines.on("desktop")
    finance.delete_ledger_entry(e1.pk, mode=PrivacyMode.PUBLIC)

    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)

    desktop_conflicts = set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    desktop_live = set(LedgerEntry.objects.values_list("pk", flat=True))
    machines.on("laptop")
    laptop_conflicts = set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    )
    laptop_live = set(LedgerEntry.objects.values_list("pk", flat=True))

    all_ids = {e1.pk, e2.pk, e3.pk}
    assert all_ids == desktop_conflicts
    assert all_ids == laptop_conflicts
    assert e1.pk in laptop_live
    assert {e2.pk, e3.pk} <= desktop_live
    assert all_ids - (desktop_live | laptop_live) == set()


@pytest.mark.django_db(transaction=True)
def test_opposite_ordinary_admin_deletes_meet_as_conflicts_and_bulk_pair_delete_syncs_cleanly(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME

    from apps.finance.models import LedgerEntry
    from tests.helpers import bulk_delete_token, delete_token, make_owner_client

    machines, [a1, a2] = _two_machine_group(keys, tmp_path, settings, (1, 1))
    # Laptop deletes a2 from the ordinary admin page; desktop deletes a1 from the ordinary page.
    laptop_client = make_owner_client()
    url_a2 = f"/admin/finance/ledgerentry/{a2.pk}/delete/"
    assert (
        laptop_client.post(
            url_a2, {"post": "yes", **delete_token(laptop_client, url_a2)}
        ).status_code
        == 302
    )
    machines.on("desktop")
    desktop_client = make_owner_client()
    url_a1 = f"/admin/finance/ledgerentry/{a1.pk}/delete/"
    assert (
        desktop_client.post(
            url_a1, {"post": "yes", **delete_token(desktop_client, url_a1)}
        ).status_code
        == 302
    )

    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)
    assert set(
        Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).values_list(
            "entity_id", flat=True
        )
    ) == {a1.pk, a2.pk}
    assert LedgerEntry.objects.filter(pk=a2.pk).exists()
    machines.on("laptop")
    assert LedgerEntry.objects.filter(pk=a1.pk).exists()

    # Delete a fresh pair together in one admin bulk action on desktop -> both gone on laptop.
    machines.on("desktop")
    from datetime import date

    from apps.finance.models import Category, Wallet
    from apps.finance.tests.factories import book

    wallet = Wallet.objects.get()
    category = Category.objects.get(name__startswith="Cà phê đồng bộ")
    b1 = book(wallet, category, "99000", occurred_on=date(2026, 12, 2))
    b2 = book(wallet, category, "99000", occurred_on=date(2026, 12, 2))
    selected = [b1.pk, b2.pk]
    machines.sync_both()  # desktop -> laptop (now on laptop)
    assert set(LedgerEntry.objects.filter(pk__in=selected).values_list("pk", flat=True)) == set(
        selected
    )
    machines.on("desktop")
    admin_list = "/admin/finance/ledgerentry/"
    assert (
        desktop_client.post(
            admin_list,
            {
                "action": "delete_selected",
                "post": "yes",
                ACTION_CHECKBOX_NAME: selected,
                **bulk_delete_token(desktop_client, admin_list, selected),
            },
        ).status_code
        == 302
    )
    assert not LedgerEntry.objects.filter(pk__in=selected).exists()
    machines.sync_both()  # desktop -> laptop (now on laptop)
    assert not LedgerEntry.objects.filter(pk__in=selected).exists()
    assert not Conflict.objects.filter(entity_id__in=selected, closed_at__isnull=True).exists()


@pytest.mark.django_db
def test_a_bundle_with_non_stored_place_visit_date_is_refused(keys: FakeKeys, drive: Path) -> None:
    from apps.location import selectors as location_selectors
    from apps.location.tests.factories import make_place
    from apps.sync.models import ProblemKind, SyncProblem
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    place = make_place("Quán ngày sai", now=NOW, last_visited_on="05/2019")
    peer = record_now(ENTRY_ENTITY, place.pk)
    assert peer is not None
    peer["module"]["row"]["last_visited_on"] = "05/2019"
    rev = new_id()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                place.pk,
                base=Entry.objects.get(pk=place.pk).rev,
                rev=rev,
                record=with_rev(peer, rev),
            )
        ],
    )

    assert services.apply_received(now=NOW) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    assert location_selectors.get_place(place.pk, mode=PrivacyMode.PRIVATE).last_visited_on == (
        "2019-05"
    )


def _two_finance_machines(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> tuple[Any, Any, Any]:
    from datetime import date

    from apps.finance.tests.factories import make_category, make_wallet
    from apps.sync.tests.laptop import TwoMachines
    from apps.vault.models import Currency

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir(exist_ok=True)
    keys.set(SECRET)
    Currency.objects.get_or_create(
        code="VND",
        defaults={
            "name_vi": "Đồng Việt Nam",
            "name_en": "Vietnamese dong",
            "symbol": "₫",
            "minor_units": 0,
        },
    )
    machines = TwoMachines(settings.DATA_DIR)
    wallet = make_wallet("Ví đối chiếu", opened_on=date(2026, 1, 1), opening_balance="1500000")
    category = make_category("Ăn uống đối chiếu")
    machines.sync_both()  # desktop -> laptop (now on laptop)
    machines.on("desktop")
    return machines, wallet, category


@pytest.mark.django_db(transaction=True)
def test_wallet_check_made_before_peer_entries_arrive_starts_off_then_agrees(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from datetime import date

    from apps.finance import checks
    from apps.finance import services as finance
    from apps.finance.checks import CheckState
    from apps.finance.tests.factories import NOW as FINANCE_NOW
    from apps.finance.tests.factories import book

    machines, wallet, category = _two_finance_machines(keys, tmp_path, settings)
    day = date(2026, 12, 10)

    # Laptop enters an expense offline; desktop checks the real bank balance first.
    machines.on("laptop")
    book(wallet, category, "100000", occurred_on=day)
    machines.on("desktop")
    check = finance.create_wallet_check(
        wallet.pk, mode=PrivacyMode.PUBLIC, now=FINANCE_NOW, balance="1400000", checked_on=day
    )
    before = checks.check_detail(check.pk, mode=PrivacyMode.PUBLIC)
    assert (before.result.state, before.result.difference) == (CheckState.OFF, -100_000)

    # Sync both ways: desktop receives laptop's entry, and the same check now agrees.
    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    after_desktop = checks.check_detail(check.pk, mode=PrivacyMode.PUBLIC)
    assert (after_desktop.result.state, after_desktop.result.difference) == (CheckState.MATCHED, 0)
    machines.on("laptop")
    after_laptop = checks.check_detail(check.pk, mode=PrivacyMode.PUBLIC)
    assert (after_laptop.result.state, after_laptop.result.difference) == (CheckState.MATCHED, 0)


@pytest.mark.django_db(transaction=True)
def test_wallet_checks_on_both_machines_same_day_both_arrive_without_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from datetime import date

    from apps.finance import checks
    from apps.finance import services as finance
    from apps.finance.tests.factories import NOW as FINANCE_NOW

    machines, wallet, _ = _two_finance_machines(keys, tmp_path, settings)
    day = date(2026, 12, 10)

    c_desktop = finance.create_wallet_check(
        wallet.pk, mode=PrivacyMode.PUBLIC, now=FINANCE_NOW, balance="1500000", checked_on=day
    )
    machines.on("laptop")
    c_laptop = finance.create_wallet_check(
        wallet.pk, mode=PrivacyMode.PUBLIC, now=FINANCE_NOW, balance="1500000", checked_on=day
    )

    machines.sync_both()  # laptop -> desktop
    machines.sync_both()  # desktop -> laptop (now on laptop)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    laptop_ids = {r.check.pk for r in checks.wallet_checks(wallet.pk, mode=PrivacyMode.PUBLIC)}
    laptop_snap = snapshot()

    machines.on("desktop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    desktop_ids = {r.check.pk for r in checks.wallet_checks(wallet.pk, mode=PrivacyMode.PUBLIC)}
    assert desktop_ids == laptop_ids == {c_desktop.pk, c_laptop.pk}
    assert snapshot() == laptop_snap


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("same_day", [True, False])
def test_missing_entry_added_on_both_machines_matches_same_day_check_and_flags_earlier_check(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, same_day: bool
) -> None:
    from datetime import UTC, datetime, timedelta

    from django.utils import timezone

    from apps.finance import checks, duplicates
    from apps.finance import services as finance
    from apps.finance.checks import CheckState
    from apps.finance.models import LedgerFlow

    machines, wallet, category = _two_finance_machines(keys, tmp_path, settings)
    real_now = datetime.now(tz=UTC)
    today = timezone.localdate(real_now)
    day = today if same_day else today - timedelta(days=1)

    # Desktop checks real balance (missing one 50k expense), then enters it.
    check = finance.create_wallet_check(
        wallet.pk, mode=PrivacyMode.PUBLIC, now=real_now, balance="1450000", checked_on=day
    )
    first = finance.create_ledger_entry(
        mode=PrivacyMode.PUBLIC,
        now=real_now,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="50000",
        occurred_on=day,
        note="Thiếu máy 1",
    )
    # Laptop also enters the missing 50k expense before syncing.
    machines.on("laptop")
    second = finance.create_ledger_entry(
        mode=PrivacyMode.PUBLIC,
        now=real_now,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="50000",
        occurred_on=day,
        note="Thiếu máy 2",
    )

    machines.sync_both()  # laptop -> desktop
    machines.sync_both()  # desktop -> laptop (now on laptop)

    for machine in ("desktop", "laptop"):
        machines.on(machine)
        detail = checks.check_detail(check.pk, mode=PrivacyMode.PUBLIC)
        if same_day:
            assert detail.result.state is CheckState.MATCHED
            assert [e.pk for e in detail.entries] == [second.pk]
        else:
            assert detail.result.state is CheckState.OFF
            assert detail.result.difference == 50_000
            assert {e.pk for e in detail.entries} == {first.pk, second.pk}

        groups = duplicates.duplicate_groups(mode=PrivacyMode.PUBLIC).groups
        assert any({e.pk for e in group} == {first.pk, second.pk} for group in groups)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("resolution", ["keep_wallet", "take_delete"])
def test_wallet_without_entries_purged_there_while_check_added_here_resolves_equal(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, resolution: str
) -> None:
    from apps.finance import services as finance
    from apps.finance.models import Wallet, WalletCheck
    from apps.finance.tests.factories import NOW as FINANCE_NOW
    from apps.sync.models import ConflictKind
    from apps.sync.services.resolve import Seen, keep_here, take_there
    from apps.vault import services as vault

    machines, wallet, _ = _two_finance_machines(keys, tmp_path, settings)

    # Laptop purges the empty wallet offline.
    machines.on("laptop")
    vault.trash_entry(wallet.pk, mode=PrivacyMode.PRIVATE, now=NOW)
    vault.purge_entry(wallet.pk, mode=PrivacyMode.PRIVATE)
    services.push(now=NOW)

    # Desktop adds a wallet check offline and pushes it.
    machines.on("desktop")
    check = finance.create_wallet_check(
        wallet.pk, mode=PrivacyMode.PUBLIC, now=FINANCE_NOW, balance="1500000"
    )
    services.push(now=NOW)

    # Laptop pulls desktop's check -> MISSING_LINK conflict.
    machines.on("laptop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    laptop_conflict = Conflict.objects.get(
        entity="finance.walletcheck", entity_id=check.pk, closed_at__isnull=True
    )
    assert laptop_conflict.kind == ConflictKind.MISSING_LINK

    # Desktop pulls laptop's purge -> DELETED_WITH_NEW conflict on the wallet.
    machines.on("desktop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    desktop_conflict = Conflict.objects.get(
        entity=ENTRY_ENTITY, entity_id=wallet.pk, closed_at__isnull=True
    )
    assert desktop_conflict.kind == ConflictKind.DELETED_WITH_NEW

    detail = selectors.conflict_detail(desktop_conflict.pk, mode=PrivacyMode.PRIVATE)
    assert detail is not None
    seen = Seen(here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest)
    if resolution == "keep_wallet":
        keep_here(desktop_conflict.pk, mode=PrivacyMode.PRIVATE, seen=seen, now=NOW)
    else:
        take_there(desktop_conflict.pk, mode=PrivacyMode.PRIVATE, seen=seen, now=NOW)

    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)

    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    desktop_snap = snapshot()
    if resolution == "keep_wallet":
        assert Wallet.objects.filter(pk=wallet.pk).exists()
        assert WalletCheck.objects.filter(pk=check.pk).exists()
    else:
        assert not Wallet.objects.filter(pk=wallet.pk).exists()
        assert not WalletCheck.objects.filter(pk=check.pk).exists()

    machines.on("laptop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert snapshot() == desktop_snap


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["edit", "delete"])
def test_wallet_check_through_real_restore_keeps_both_machines_equal(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, change: str
) -> None:
    from datetime import date

    from apps.finance import checks
    from apps.finance import services as finance
    from apps.finance.checks import CheckState
    from apps.finance.models import LedgerEntry, WalletCheck
    from apps.finance.tests.factories import NOW as FINANCE_NOW
    from apps.finance.tests.factories import book

    machines, wallet, category = _two_finance_machines(keys, tmp_path, settings)
    day = date(2026, 12, 10)

    # Desktop starts with an entry and a check that agrees, synced to laptop, then backed up.
    entry = book(wallet, category, "100000", occurred_on=day)
    check = finance.create_wallet_check(
        wallet.pk, mode=PrivacyMode.PUBLIC, now=FINANCE_NOW, balance="1400000", checked_on=day
    )
    assert checks.wallet_checks(wallet.pk, mode=PrivacyMode.PUBLIC)[0].state is CheckState.MATCHED
    machines.sync_both()  # desktop -> laptop
    machines.on("desktop")
    backup = services.backup_now(now=NOW)

    # Entry the check depends on is edited or deleted and synced to laptop.
    if change == "edit":
        finance.update_ledger_entry(
            entry.pk, mode=PrivacyMode.PUBLIC, now=FINANCE_NOW, changes={"amount": "150000"}
        )
        expected_result = (CheckState.OFF, 1_350_000, 50_000)
    else:
        finance.delete_ledger_entry(entry.pk, mode=PrivacyMode.PUBLIC)
        expected_result = (CheckState.OFF, 1_500_000, -100_000)
    machines.sync_both()  # desktop -> laptop
    machines.on("desktop")

    # Desktop restores from the backup and syncs again.
    machines.restore_desktop(backup)
    machines.sync_both()  # desktop -> laptop
    machines.sync_both()  # laptop -> desktop (now on desktop)

    desktop_snap = snapshot()
    for machine in ("desktop", "laptop"):
        machines.on(machine)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert list(WalletCheck.objects.values_list("pk", flat=True)) == [check.pk]
        if change == "edit":
            assert list(LedgerEntry.objects.values_list("pk", "amount")) == [(entry.pk, 150_000)]
        else:
            assert not LedgerEntry.objects.exists()
        [res] = checks.wallet_checks(wallet.pk, mode=PrivacyMode.PUBLIC)
        assert (res.state, res.ledger_balance, res.difference) == expected_result
        assert snapshot() == desktop_snap


@pytest.mark.django_db(transaction=True)
def test_person_relationships_travel_with_the_person(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.people import selectors as people_reads
    from apps.people import services as people
    from apps.people.models import PersonRole, RelationshipKind
    from apps.people.tests.factories import T0, make_person
    from apps.sync.tests.laptop import TwoMachines

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)
    person = make_person(
        "Trần Thị B",
        role=PersonRole.ACQUAINTANCE,
        details=people.PersonDetails(
            relationships=[RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE],
            relationship_note="bạn đại học",
            lost_contact=True,
        ),
    )
    machines.sync_both()

    loaded = people_reads.get_person(person.pk, mode=PrivacyMode.PRIVATE)
    assert people_reads.relationship_kinds(loaded) == [
        RelationshipKind.FRIEND,
        RelationshipKind.COLLEAGUE,
    ]
    assert (loaded.relationship_note, loaded.lost_contact) == ("bạn đại học", True)

    people.update_person(
        person.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        changes={
            "relationships": [RelationshipKind.FAMILY],
            "relationship_note": "anh họ",
            "lost_contact": False,
        },
    )
    machines.sync_both()
    machines.on("desktop")
    back = people_reads.get_person(person.pk, mode=PrivacyMode.PRIVATE)
    assert people_reads.relationship_kinds(back) == [RelationshipKind.FAMILY]
    assert (back.relationship_note, back.lost_contact) == ("anh họ", False)


@pytest.mark.django_db(transaction=True)
def test_picture_trash_restore_and_purge_travel_between_machines(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.fiction.tests.factories import make_fiction
    from apps.media import selectors as media_reads
    from apps.media.models import Media
    from apps.sync.tests.laptop import TwoMachines

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)
    story = make_fiction("Truyện đồng bộ ảnh thùng rác")
    [photo] = media.add_media(story.pk, mode=PrivacyMode.PRIVATE, files=[upload()], now=NOW)
    machines.sync_both()
    assert [row.pk for row in list_media(story.pk, mode=PrivacyMode.PRIVATE)] == [photo.pk]

    # Trash on laptop → travels to desktop.
    media.trash_media(photo.pk, mode=PrivacyMode.PRIVATE, now=NOW)
    machines.sync_both()
    machines.on("desktop")
    assert list_media(story.pk, mode=PrivacyMode.PRIVATE) == []
    trashed = media_reads.get_trashed_media(photo.pk, mode=PrivacyMode.PRIVATE)
    assert (trashed.deleted_at, trashed.is_primary) == (NOW, False)

    # Restore on desktop → travels to laptop, back as main.
    media.restore_media(photo.pk, mode=PrivacyMode.PRIVATE)
    machines.sync_both()
    restored = media_reads.get_media(photo.pk, mode=PrivacyMode.PRIVATE)
    assert (restored.deleted_at, restored.is_primary) == (None, True)

    # Trash + purge on laptop → disappears on desktop.
    media.trash_media(photo.pk, mode=PrivacyMode.PRIVATE, now=NOW)
    media.purge_media(photo.pk, mode=PrivacyMode.PRIVATE)
    machines.sync_both()
    machines.on("desktop")
    assert not Media.objects.filter(pk=photo.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_other_machines_same_picture_clashes_with_trashed_copy_here_and_applies_after_purge(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.fiction.tests.factories import make_fiction
    from apps.sync.tests.laptop import TwoMachines

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)
    story = make_fiction("Truyện trùng ảnh trong thùng rác")
    machines.sync_both()

    # Desktop adds the picture and puts it in the trash (row stays with its sha256).
    machines.on("desktop")
    [desktop_image] = media.add_media(story.pk, mode=PrivacyMode.PRIVATE, files=[upload()], now=NOW)
    media.trash_media(desktop_image.pk, mode=PrivacyMode.PRIVATE, now=NOW)

    # Laptop adds the same picture before syncing → clash on desktop!
    machines.on("laptop")
    [laptop_image] = media.add_media(story.pk, mode=PrivacyMode.PRIVATE, files=[upload()], now=NOW)
    services.sync_now(now=NOW)

    machines.on("desktop")
    services.sync_now(now=NOW)
    clash = Conflict.objects.get(closed_at__isnull=True)
    assert (clash.kind, clash.entity_id) == (ConflictKind.CLASH, laptop_image.pk)

    # Purging the trashed copy on desktop frees (entry, sha256) so laptop's image applies.
    media.purge_media(desktop_image.pk, mode=PrivacyMode.PRIVATE)
    services.sync_now(now=NOW)
    assert (
        Conflict.objects.get(entity_id=laptop_image.pk).closed_how
        == ConflictClosed.APPLIED_AFTER_CLASH
    )
    assert [row.pk for row in list_media(story.pk, mode=PrivacyMode.PRIVATE)] == [laptop_image.pk]


@pytest.mark.django_db(transaction=True)
def test_picture_caption_travels_and_concurrent_edits_conflict_by_field(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.fiction.tests.factories import make_fiction
    from apps.media import selectors as media_reads
    from apps.media.tests.factories import picture_bytes
    from apps.sync import comparison
    from apps.sync.services import Side
    from apps.sync.tests.held import detail_of, seen
    from apps.sync.tests.laptop import TwoMachines

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)
    story = make_fiction("Truyện đồng bộ chú thích ảnh")
    [first, second] = media.add_media(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        files=[upload("1.png"), upload("2.png", data=picture_bytes(color="blue"))],
        caption="Ảnh gốc",
        now=NOW,
    )
    machines.sync_both()

    # Caption changed on desktop reaches laptop.
    machines.on("desktop")
    assert media_reads.get_media(first.pk, mode=PrivacyMode.PRIVATE).caption == "Ảnh gốc"
    media.update_media(first.pk, mode=PrivacyMode.PRIVATE, changes={"caption": "Bàn cạnh cửa sổ"})
    machines.sync_both()
    machines.on("laptop")
    assert media_reads.get_media(first.pk, mode=PrivacyMode.PRIVATE).caption == "Bàn cạnh cửa sổ"
    assert not Conflict.objects.exists()

    # Both machines edit caption of `first` → conflict showing "Chú thích".
    media.update_media(first.pk, mode=PrivacyMode.PRIVATE, changes={"caption": "Bản laptop"})
    machines.on("desktop")
    media.update_media(first.pk, mode=PrivacyMode.PRIVATE, changes={"caption": "Bản desktop"})
    machines.sync_both()
    machines.on("desktop")
    services.sync_now(now=NOW)
    caption_conflict = Conflict.objects.get(
        entity="media.media", entity_id=first.pk, closed_at=None
    )
    assert caption_conflict.kind == ConflictKind.BOTH_EDITED
    detail = detail_of(caption_conflict)
    by_field = {row.field: row for row in detail.rows}
    assert (by_field["Chú thích"].here, by_field["Chú thích"].there) == (
        "Bản desktop",
        "Bản laptop",
    )
    assert comparison.choices_of(detail.rows) == {"media.media.caption"}
    services.keep_here(
        caption_conflict.pk, mode=PrivacyMode.PRIVATE, seen=seen(caption_conflict), now=NOW
    )
    machines.sync_both()

    # One machine changes caption of `second`, the other makes `second` main → BOTH_EDITED with
    # two separate choices (`caption` and `is_primary`), resolved by field so both edits stay.
    machines.on("desktop")
    media.update_media(second.pk, mode=PrivacyMode.PRIVATE, changes={"caption": "Cảnh chiều"})
    machines.on("laptop")
    media.set_primary(second.pk, mode=PrivacyMode.PRIVATE, primary=True)
    services.sync_now(now=NOW)
    machines.on("desktop")
    services.sync_now(now=NOW)

    mixed_conflict = Conflict.objects.get(entity="media.media", entity_id=second.pk, closed_at=None)
    assert mixed_conflict.kind == ConflictKind.BOTH_EDITED
    mixed_detail = detail_of(mixed_conflict)
    assert comparison.choices_of(mixed_detail.rows) == {
        "media.media.caption",
        "media.media.is_primary",
    }
    services.resolve_by_field(
        mixed_conflict.pk,
        mode=PrivacyMode.PRIVATE,
        seen=seen(mixed_conflict),
        picks={"media.media.caption": Side.HERE, "media.media.is_primary": Side.THERE},
        now=NOW,
    )
    machines.sync_both()
    for machine in ("desktop", "laptop"):
        machines.on(machine)
        row = media_reads.get_media(second.pk, mode=PrivacyMode.PRIVATE)
        assert (row.caption, row.is_primary) == ("Cảnh chiều", True)
        assert not Conflict.objects.filter(closed_at=None).exists()


@pytest.mark.django_db
def test_a_bundle_with_overlong_picture_caption_is_refused(keys: FakeKeys, drive: Path) -> None:
    from apps.fiction.tests.factories import make_fiction
    from apps.media import selectors as media_reads
    from apps.sync.models import ProblemKind, SyncProblem
    from apps.sync.tests.laptop import item, record_now, with_rev
    from shared.ids import new_id

    keys.set(SECRET)
    services.set_machine_name("desktop")
    story = make_fiction("Truyện chú thích quá dài")
    [photo] = media.add_media(
        story.pk, mode=PrivacyMode.PRIVATE, files=[upload()], caption="Hợp lệ", now=NOW
    )
    peer = record_now("media.media", photo.pk)
    assert peer is not None
    peer["row"]["caption"] = "a" * 301
    rev = new_id()
    deliver(
        drive,
        [item("media.media", photo.pk, base=photo.rev, rev=rev, record=with_rev(peer, rev))],
    )

    assert services.apply_received(now=NOW) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    assert media_reads.get_media(photo.pk, mode=PrivacyMode.PRIVATE).caption == "Hợp lệ"
