"""Two-machine sync tests for repeats, turns, look-alikes, deletes and conflicts."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.finance import budgets, duplicates, recurring
from apps.finance import services as finance
from apps.finance.models import (
    Budget,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    Recurring,
    RecurringTurn,
    TurnState,
    Wallet,
)
from apps.finance.tests.factories import currency_id, make_category, make_wallet
from apps.sync import selectors, services
from apps.sync.models import Conflict, ConflictKind, Machine
from apps.sync.services.resolve import Seen, Side, keep_here, resolve_by_field, take_there
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines, deliver, item, record_now, snapshot
from apps.vault import services as vault
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db(transaction=True)

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
START = date(2025, 1, 1)
JAN_5 = date(2027, 1, 5)
AT_JAN_5 = datetime(2027, 1, 5, 2, 0, tzinfo=UTC)
AT_JAN_6 = datetime(2027, 1, 6, 2, 0, tzinfo=UTC)


def _make_machines(keys: FakeKeys, tmp_path: Path, settings: Settings) -> TwoMachines:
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
    return TwoMachines(settings.DATA_DIR)


def _setup_repeat(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> tuple[TwoMachines, Wallet, Category, Recurring]:
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    wallet = make_wallet("Ngân hàng A", opened_on=START, opening_balance="20000000")
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    repeat = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    machines.sync_both()
    machines.on("desktop")
    return machines, wallet, cat, repeat


def _sync_order(machines: TwoMachines, first: str) -> None:
    second = "laptop" if first == "desktop" else "desktop"
    machines.on(first)
    services.sync_now(now=NOW)
    machines.on(second)
    services.sync_now(now=NOW)
    machines.on(first)
    services.sync_now(now=NOW)


def _resolve(conflict: Conflict, *, take: bool) -> None:
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    seen = Seen(here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest)
    if take:
        take_there(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)
    else:
        keep_here(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("take", [False, True])
def test_record_on_both_machines_makes_two_entries_one_turn_conflict_naming_both_and_duplicates(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str, take: bool
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    t_desk = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert t_desk.entry is not None
    e_desk_id = t_desk.entry.pk

    machines.on("laptop")
    t_lap = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert t_lap.entry is not None
    e_lap_id = t_lap.entry.pk
    assert e_desk_id != e_lap_id

    _sync_order(machines, first)

    # Both machines hold BOTH transactions and ONE open conflict on the turn naming both!
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert set(LedgerEntry.objects.values_list("pk", flat=True)) == {e_desk_id, e_lap_id}
        [conflict] = list(
            Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True)
        )
        detail = selectors.conflict_detail(conflict.pk, mode=PUBLIC)
        assert detail is not None
        entry_row = next(row for row in detail.rows if row.field == "Giao dịch")
        expected_label = "05/01/2027 · 4 000 000 VND · Ngân hàng A mẫu · Tiền nhà"
        assert entry_row.here == expected_label
        assert entry_row.there == expected_label
        assert entry_row.differs is True
        groups = duplicates.duplicate_groups(mode=PUBLIC).groups
        assert [{e.pk for e in g} for g in groups] == [{e_desk_id, e_lap_id}]

    # Resolve on desktop -> both machines converge, both transactions stay, duplicates show them.
    machines.on("desktop")
    [conflict] = list(
        Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True)
    )
    _resolve(conflict, take=take)
    machines.sync_both()
    machines.sync_both()

    expected_entry = e_lap_id if take else e_desk_id
    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert set(LedgerEntry.objects.values_list("pk", flat=True)) == {e_desk_id, e_lap_id}
        turn = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
        assert (turn.state, turn.entry_id) == (TurnState.RECORDED, expected_entry)
        assert [{e.pk for e in g} for g in duplicates.duplicate_groups(mode=PUBLIC).groups] == [
            {e_desk_id, e_lap_id}
        ]
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("take", [False, True])
def test_record_here_and_skip_there_creates_one_turn_conflict_and_converges(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str, take: bool
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    t_desk = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert t_desk.entry is not None
    e_desk_id = t_desk.entry.pk

    machines.on("laptop")
    finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)

    _sync_order(machines, first)

    for name in ("desktop", "laptop"):
        machines.on(name)
        assert list(LedgerEntry.objects.values_list("pk", flat=True)) == [e_desk_id]
        assert (
            Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True).count()
            == 1
        )

    machines.on("desktop")
    [conflict] = list(
        Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True)
    )
    _resolve(conflict, take=take)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert list(LedgerEntry.objects.values_list("pk", flat=True)) == [e_desk_id]
        turn = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
        if take:
            assert (turn.state, turn.entry_id) == (TurnState.SKIPPED, None)
        else:
            assert (turn.state, turn.entry_id) == (TurnState.RECORDED, e_desk_id)
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_skip_on_both_and_take_same_entry_on_both_produce_no_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, wallet, cat, repeat = _setup_repeat(keys, tmp_path, settings)
    machines.on("desktop")
    r_take = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền mạng",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="250000",
        first_on=JAN_5,
    )
    existing = finance.create_ledger_entry(
        mode=PUBLIC,
        now=AT_JAN_5,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="250000",
        occurred_on=JAN_5,
        note="FPT",
    )
    machines.sync_both()

    for name in ("desktop", "laptop"):
        machines.on(name)
        finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
        finance.take_turn(r_take.pk, JAN_5, entry_id=existing.pk, mode=PUBLIC, now=AT_JAN_5)

    _sync_order(machines, first)

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5).state == TurnState.SKIPPED
        taken = RecurringTurn.objects.get(recurring=r_take, due_on=JAN_5)
        assert (taken.state, taken.entry_id) == (TurnState.RECORDED, existing.pk)
        assert LedgerEntry.objects.get(pk=existing.pk).source == LedgerSource.MANUAL
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("same_day", [False, True])
def test_two_repeats_taking_same_transaction_on_two_machines_older_or_smaller_id_keeps_it(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str, same_day: bool
) -> None:
    del drive
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    wallet = make_wallet("Ngân hàng A", opened_on=START, opening_balance="20000000")
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    day2 = JAN_5 if same_day else date(2027, 1, 6)
    existing = finance.create_ledger_entry(
        mode=PUBLIC,
        now=AT_JAN_5,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4000000",
        occurred_on=JAN_5,
        note="Thanh toán",
    )
    machines.sync_both()

    # Each machine adds its own repeat offline and takes the same suggested transaction.
    machines.on("desktop")
    r1 = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    t1 = finance.take_turn(r1.pk, JAN_5, entry_id=existing.pk, mode=PUBLIC, now=AT_JAN_6)

    machines.on("laptop")
    r2 = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền nhà 2",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=day2,
    )
    t2 = finance.take_turn(r2.pk, day2, entry_id=existing.pk, mode=PUBLIC, now=AT_JAN_6)

    _sync_order(machines, first)

    expected_loser = (r2.pk, day2) if (not same_day or t1.pk < t2.pk) else (r1.pk, JAN_5)
    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        waiting = [
            (row.recurring.pk, row.due_on)
            for row in recurring.review_rows(mode=PUBLIC, today=date(2027, 1, 6)).rows
        ]
        assert waiting == [expected_loser]
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_turn_arrives_while_repeat_in_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    # Both machines edit the repeat AND laptop skips its turn -> turn still applies cleanly!
    machines.on("desktop")
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=AT_JAN_5, changes={"name": "Tiền nhà A"})
    machines.on("laptop")
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=AT_JAN_5, changes={"name": "Tiền nhà B"})
    finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)

    _sync_order(machines, first)

    for name, expected_name in (("desktop", "Tiền nhà A"), ("laptop", "Tiền nhà B")):
        machines.on(name)
        assert (
            Conflict.objects.filter(entity="finance.recurring", closed_at__isnull=True).count() == 1
        )
        assert not Conflict.objects.filter(
            entity="finance.recurringturn", closed_at__isnull=True
        ).exists()
        assert Recurring.objects.get(pk=repeat.pk).name == expected_name
        assert RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5).state == TurnState.SKIPPED


def test_turn_arriving_before_its_repeat_waits_as_missing_link_then_applies(
    keys: FakeKeys, drive: Path
) -> None:
    from apps.vault.models import Currency, SyncChange

    keys.set(SECRET)
    services.set_machine_name("desktop")
    Currency.objects.get_or_create(
        code="VND",
        defaults={
            "name_vi": "Đồng Việt Nam",
            "name_en": "Vietnamese dong",
            "symbol": "₫",
            "minor_units": 0,
        },
    )
    wallet = make_wallet("Ngân hàng A", opened_on=START)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    r_new = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Sắp gửi sau",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="300000",
        first_on=JAN_5,
    )
    t_new = finance.skip_turn(r_new.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    r_rec = record_now("finance.recurring", r_new.pk)
    t_rec = record_now("finance.recurringturn", t_new.pk)
    assert r_rec is not None
    assert t_rec is not None

    # Forget r_new and t_new locally so they arrive purely from laptop, turn before repeat.
    Recurring.objects.filter(pk=r_new.pk).delete()
    SyncChange.objects.filter(entity_id__in=[r_new.pk, t_new.pk]).delete()

    deliver(
        drive,
        [item("finance.recurringturn", t_new.pk, base=None, rev=t_new.rev, record=t_rec)],
    )
    services.apply_received(now=NOW)
    held = Conflict.objects.get(entity="finance.recurringturn", entity_id=t_new.pk)
    assert held.kind == ConflictKind.MISSING_LINK
    assert held.closed_at is None
    assert not RecurringTurn.objects.filter(pk=t_new.pk).exists()

    deliver(
        drive,
        [item("finance.recurring", r_new.pk, base=None, rev=r_new.rev, record=r_rec)],
    )
    services.apply_received(now=NOW)
    held.refresh_from_db()
    assert held.closed_at is not None
    assert Recurring.objects.filter(pk=r_new.pk).exists()
    assert RecurringTurn.objects.get(pk=t_new.pk).state == TurnState.SKIPPED


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("take_delete", [True, False])
def test_delete_repeat_there_while_recording_here_keeps_transaction_on_both(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    take_delete: bool,
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    turn = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert turn.entry is not None
    entry_id = turn.entry.pk

    machines.on("laptop")
    finance.delete_recurring(repeat.pk, mode=PUBLIC)

    _sync_order(machines, first)

    # Desktop kept the repeat (delete held because of the new turn) and the transaction!
    machines.on("desktop")
    assert LedgerEntry.objects.filter(pk=entry_id).exists()
    assert Recurring.objects.filter(pk=repeat.pk).exists()
    del_conflict = Conflict.objects.get(entity="finance.recurring", closed_at__isnull=True)
    assert del_conflict.kind == ConflictKind.DELETED_WITH_NEW

    # Laptop ALSO has the transaction; the turn is held as MISSING_LINK since repeat was deleted.
    machines.on("laptop")
    assert LedgerEntry.objects.filter(pk=entry_id).exists()
    assert not Recurring.objects.filter(pk=repeat.pk).exists()
    assert Conflict.objects.filter(
        entity="finance.recurringturn", kind=ConflictKind.MISSING_LINK, closed_at__isnull=True
    ).exists()

    # Resolve on desktop either way:
    # - take_delete=True: repeat & turn gone on both; transaction stays on BOTH!
    # - take_delete=False ("Giữ bản máy này"): repeat, turn AND transaction are on BOTH!
    machines.on("desktop")
    _resolve(del_conflict, take=take_delete)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        kept_entry = LedgerEntry.objects.get(pk=entry_id)
        assert kept_entry.source == LedgerSource.REPEAT
        if take_delete:
            assert not Recurring.objects.filter(pk=repeat.pk).exists()
            assert not RecurringTurn.objects.filter(recurring_id=repeat.pk).exists()
        else:
            assert Recurring.objects.filter(pk=repeat.pk).exists()
            kept_turn = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
            assert (kept_turn.state, kept_turn.entry_id) == (TurnState.RECORDED, entry_id)
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_deleting_transaction_there_leaves_turn_settled_with_null_entry_on_both(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    turn = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert turn.entry is not None
    entry_id = turn.entry.pk
    machines.sync_both()

    machines.on("laptop")
    finance.delete_ledger_entry(entry_id, mode=PUBLIC)

    _sync_order(machines, first)

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not LedgerEntry.objects.filter(pk=entry_id).exists()
        row = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
        assert (row.state, row.entry_id) == (TurnState.RECORDED, None)
        assert recurring.review_rows(mode=PUBLIC, today=JAN_5).rows == ()
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_repeat_edited_on_both_resolves_per_field_and_converges(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    finance.update_recurring(
        repeat.pk, mode=PUBLIC, now=AT_JAN_5, changes={"name": "Tiền thuê nhà"}
    )
    machines.on("laptop")
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=AT_JAN_5, changes={"amount": "4500000"})

    _sync_order(machines, first)

    machines.on("desktop")
    [conflict] = list(Conflict.objects.filter(entity="finance.recurring", closed_at__isnull=True))
    detail = selectors.conflict_detail(conflict.pk, mode=PUBLIC)
    assert detail is not None
    seen = Seen(here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest)
    resolve_by_field(
        conflict.pk,
        mode=PUBLIC,
        seen=seen,
        picks={
            "finance.recurring.name": Side.HERE,
            "finance.recurring.flow": Side.THERE,
        },
        now=NOW,
    )
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        row = Recurring.objects.get(pk=repeat.pk)
        assert (row.name, row.amount) == ("Tiền thuê nhà", 4_500_000)
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_turn_kept_absent_on_conflict_then_decided_again_is_never_lost_in_silence(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    """Answer 'Giữ bản máy này' while absent, then decide again: must not reuse old rev."""
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    # Desktop backs up before deciding JAN_5, then skips JAN_5 (rev r1) and pushes.
    machines.on("desktop")
    before = services.backup_now(now=NOW)
    t_first = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    first_rev = t_first.rev
    services.push(now=NOW)
    r1_bundle = sorted(drive.glob("desktop-*.age"))[-1]

    # Laptop receives r1, reopens JAN_5 (rev r2, base=r1), and pushes.
    machines.on("laptop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    finance.reopen_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    services.push(now=NOW)

    # Desktop loses r1 bundle and restores from `before` giving up lost bundles -> turn is absent!
    r1_bundle.unlink()
    machines.on("desktop")
    machines.restore_desktop(before, give_up=True)

    # Desktop pulls r2: held as NEVER_HERE while absent on desktop.
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    held = Conflict.objects.get(
        entity="finance.recurringturn", entity_id=t_first.pk, closed_at__isnull=True
    )
    assert held.kind == ConflictKind.NEVER_HERE
    assert not RecurringTurn.objects.filter(pk=t_first.pk).exists()

    # Owner answers "Giữ bản máy này" while absent -> tombstones the turn on both machines!
    _resolve(held, take=False)
    _sync_order(machines, first)

    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not RecurringTurn.objects.filter(pk=t_first.pk).exists()

    # Now desktop decides JAN_5 AGAIN (skip_turn -> same id, MUST mint a fresh rev != first_rev!).
    machines.on("desktop")
    t_second = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert t_second.pk == t_first.pk
    assert t_second.rev != first_rev

    _sync_order(machines, first)

    # Never lost in silence: laptop sees a DELETED_HERE conflict (instead of silently dropping it
    # as old rev r1), and taking desktop's new decision converges both machines cleanly!
    machines.on("desktop")
    assert RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5).state == TurnState.SKIPPED
    machines.on("laptop")
    re_conflict = Conflict.objects.get(
        entity="finance.recurringturn", entity_id=t_first.pk, closed_at__isnull=True
    )
    assert re_conflict.kind == ConflictKind.DELETED_HERE
    _resolve(re_conflict, take=True)

    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        row = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
        assert row.state == TurnState.SKIPPED
        assert snapshot() == desk_snap


@pytest.mark.parametrize("take", [False, True])
def test_turn_conflict_resolved_each_way_then_reopened_and_decided_again(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, take: bool
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    # Record on desktop, skip on laptop -> one turn conflict, resolved either way.
    machines.on("desktop")
    t_desk = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert t_desk.entry is not None
    entry_id = t_desk.entry.pk
    machines.on("laptop")
    finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    [conflict] = list(
        Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True)
    )
    _resolve(conflict, take=take)
    machines.sync_both()
    machines.sync_both()

    # Reopen ("Nhắc lại") on desktop and sync -> open on both machines.
    machines.on("desktop")
    finance.reopen_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    machines.sync_both()
    machines.sync_both()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        row = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
        assert (row.state, row.entry_id) == (TurnState.OPEN, None)

    # Decide the same way on both (take the existing transaction) -> converges with NO conflict!
    for name in ("desktop", "laptop"):
        machines.on(name)
        finance.take_turn(repeat.pk, JAN_5, entry_id=entry_id, mode=PUBLIC, now=AT_JAN_5)
    machines.sync_both()
    machines.sync_both()
    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        row = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
        assert (row.state, row.entry_id) == (TurnState.RECORDED, entry_id)
        assert snapshot() == desk_snap

    # Reopen again, then decide DIFFERENTLY on the two machines -> raises a conflict (question).
    machines.on("desktop")
    finance.reopen_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    machines.sync_both()
    machines.sync_both()
    machines.on("desktop")
    finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    machines.on("laptop")
    finance.take_turn(repeat.pk, JAN_5, entry_id=entry_id, mode=PUBLIC, now=AT_JAN_5)
    machines.sync_both()
    machines.sync_both()

    for name in ("desktop", "laptop"):
        machines.on(name)
        assert (
            Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True).count()
            == 1
        )
    machines.on("desktop")
    [second_conflict] = list(
        Conflict.objects.filter(entity="finance.recurringturn", closed_at__isnull=True)
    )
    _resolve(second_conflict, take=False)
    machines.sync_both()
    machines.sync_both()
    machines.on("desktop")
    final_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5).state == TurnState.SKIPPED
        assert snapshot() == final_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("take_repeat", [True, False])
def test_repeat_deleted_with_wallet_there_while_moved_here(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    take_repeat: bool,
) -> None:
    """(a) Laptop deletes the repeat then wallet A, while desktop moves the repeat to wallet B."""
    del drive
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    wallet_a = make_wallet("Ví A", opened_on=START, opening_balance="20000000")
    wallet_b = make_wallet("Ví B", opened_on=START, opening_balance="20000000")
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    feb_5 = date(2027, 2, 5)
    at_feb_5 = datetime(2027, 2, 5, 2, 0, tzinfo=UTC)
    repeat = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet_a.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    t_skip = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    t_rec = finance.record_turn(
        repeat.pk, feb_5, mode=PUBLIC, now=at_feb_5, values={"wallet": wallet_b.pk}
    )
    assert t_rec.entry is not None
    entry_id = t_rec.entry.pk
    machines.sync_both()

    # Laptop deletes the repeat, then trashes & purges wallet_a; desktop moves repeat to wallet_b.
    machines.on("laptop")
    finance.delete_recurring(repeat.pk, mode=PUBLIC)
    vault.trash_entry(wallet_a.pk, mode=PUBLIC, now=at_feb_5)
    vault.purge_entry(wallet_a.pk, mode=PUBLIC)
    machines.on("desktop")
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=at_feb_5, changes={"wallet": wallet_b.pk})

    _sync_order(machines, first)

    # Question about the repeat; answer on desktop (keep_here = take back; take_there = delete).
    machines.on("desktop")
    rep_conflict = Conflict.objects.get(
        entity="finance.recurring", entity_id=repeat.pk, closed_at__isnull=True
    )
    _resolve(rep_conflict, take=not take_repeat)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not Wallet.objects.filter(pk=wallet_a.pk).exists()
        assert Wallet.objects.filter(pk=wallet_b.pk).exists()
        kept_entry = LedgerEntry.objects.get(pk=entry_id)
        assert (kept_entry.wallet_id, kept_entry.source) == (wallet_b.pk, LedgerSource.REPEAT)
        if take_repeat:
            row = Recurring.objects.get(pk=repeat.pk)
            assert row.wallet_id == wallet_b.pk
            assert RecurringTurn.objects.get(pk=t_skip.pk).state == TurnState.SKIPPED
            got_rec = RecurringTurn.objects.get(pk=t_rec.pk)
            assert (got_rec.state, got_rec.entry_id) == (TurnState.RECORDED, entry_id)
            assert recurring.review_rows(mode=PUBLIC, today=feb_5).rows == ()
        else:
            assert not Recurring.objects.filter(pk=repeat.pk).exists()
            assert not RecurringTurn.objects.filter(recurring_id=repeat.pk).exists()
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("keep_repeat", [True, False])
def test_repeat_and_wallet_deleted_there_while_turn_recorded_here(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    keep_repeat: bool,
) -> None:
    """(b) Laptop deletes repeat then wallet A while desktop records a turn: owner is asked,
    wallet A waits, and nothing is lost in silence."""
    del drive
    machines, wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    turn = finance.record_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert turn.entry is not None
    entry_id = turn.entry.pk

    machines.on("laptop")
    finance.delete_recurring(repeat.pk, mode=PUBLIC)
    vault.trash_entry(wallet.pk, mode=PUBLIC, now=AT_JAN_5)
    vault.purge_entry(wallet.pk, mode=PUBLIC)

    _sync_order(machines, first)

    # Desktop keeps wallet A, repeat, turn and entry while asking the owner.
    machines.on("desktop")
    assert Wallet.objects.filter(pk=wallet.pk, deleted_at__isnull=True).exists()
    assert Recurring.objects.filter(pk=repeat.pk).exists()
    assert LedgerEntry.objects.filter(pk=entry_id).exists()
    wallet_conflict = Conflict.objects.get(
        entity="vault.entry", entity_id=wallet.pk, closed_at__isnull=True
    )
    rep_conflict = Conflict.objects.get(
        entity="finance.recurring", entity_id=repeat.pk, closed_at__isnull=True
    )
    assert rep_conflict.kind == ConflictKind.DELETED_WITH_NEW

    # Laptop never lost the entry or turn in silence: both wait as MISSING_LINK.
    machines.on("laptop")
    assert Conflict.objects.filter(
        entity="finance.ledgerentry",
        entity_id=entry_id,
        kind=ConflictKind.MISSING_LINK,
        closed_at__isnull=True,
    ).exists()
    assert Conflict.objects.filter(
        entity="finance.recurringturn",
        entity_id=turn.pk,
        kind=ConflictKind.MISSING_LINK,
        closed_at__isnull=True,
    ).exists()

    # Resolve on desktop: wallet A must stay because of `entry`; repeat can be kept or deleted.
    machines.on("desktop")
    _resolve(wallet_conflict, take=False)
    _resolve(rep_conflict, take=not keep_repeat)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert Wallet.objects.filter(pk=wallet.pk, deleted_at__isnull=True).exists()
        kept_entry = LedgerEntry.objects.get(pk=entry_id)
        assert kept_entry.source == LedgerSource.REPEAT
        if keep_repeat:
            assert Recurring.objects.filter(pk=repeat.pk).exists()
            kept_turn = RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5)
            assert (kept_turn.state, kept_turn.entry_id) == (TurnState.RECORDED, entry_id)
        else:
            assert not Recurring.objects.filter(pk=repeat.pk).exists()
            assert not RecurringTurn.objects.filter(recurring_id=repeat.pk).exists()
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("purge", [False, True])
@pytest.mark.parametrize("keep_wallet", [True, False])
def test_repeat_added_here_while_wallet_trashed_or_purged_there(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    purge: bool,
    keep_wallet: bool,
) -> None:
    """(c) Desktop adds a repeat on A while laptop trashes or purges A: wallet A is held back."""
    del drive
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    wallet = make_wallet("Ví A", opened_on=START)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    machines.sync_both()

    machines.on("desktop")
    repeat = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    machines.on("laptop")
    vault.trash_entry(wallet.pk, mode=PUBLIC, now=AT_JAN_5)
    if purge:
        vault.purge_entry(wallet.pk, mode=PUBLIC)

    _sync_order(machines, first)

    # Desktop held wallet A back as CLASH (live wallet and repeat stay untouched).
    machines.on("desktop")
    assert Wallet.objects.filter(pk=wallet.pk, deleted_at__isnull=True).exists()
    assert Recurring.objects.filter(pk=repeat.pk).exists()
    wallet_conflict = Conflict.objects.get(
        entity="vault.entry",
        entity_id=wallet.pk,
        kind=ConflictKind.CLASH,
        closed_at__isnull=True,
    )

    if keep_wallet:
        _resolve(wallet_conflict, take=False)
    else:
        # Removing the repeat frees wallet A so laptop's trash or purge applies on the next sync.
        finance.delete_recurring(repeat.pk, mode=PUBLIC)
        services.apply_received(now=NOW)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        if keep_wallet:
            assert Wallet.objects.filter(pk=wallet.pk, deleted_at__isnull=True).exists()
            assert Recurring.objects.filter(pk=repeat.pk).exists()
        else:
            assert not Recurring.objects.filter(pk=repeat.pk).exists()
            if purge:
                assert not Wallet.objects.filter(pk=wallet.pk).exists()
            else:
                assert Wallet.objects.filter(pk=wallet.pk, deleted_at__isnull=False).exists()
        assert snapshot() == desk_snap


def test_category_refused_by_repeat_on_sync_and_wallet_freed_after_repeat_deleted(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    del drive
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    wallet = make_wallet("Ví lặp", opened_on=START)
    cat = make_category("Danh mục lặp", flow=CategoryFlow.EXPENSE)
    machines.sync_both()

    # Desktop adds a repeat using `cat`; laptop deletes `cat` while offline -> clash on sync!
    machines.on("desktop")
    repeat = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Dùng danh mục",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="100000",
        first_on=JAN_5,
    )
    machines.on("laptop")
    finance.delete_category(cat.pk)
    _sync_order(machines, "desktop")

    # On desktop, `cat` delete is held as a clash because `repeat` protects it.
    machines.on("desktop")
    assert Category.objects.filter(pk=cat.pk).exists()
    assert Recurring.objects.filter(pk=repeat.pk).exists()
    cat_conflict = Conflict.objects.get(
        entity="finance.category", entity_id=cat.pk, closed_at__isnull=True
    )
    assert cat_conflict.kind == ConflictKind.CLASH
    _resolve(cat_conflict, take=False)
    machines.sync_both()
    machines.sync_both()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert Category.objects.filter(pk=cat.pk).exists()
        assert Recurring.objects.filter(pk=repeat.pk).exists()

    # Wallet named by `repeat` cannot be trashed until `repeat` is deleted; then purge syncs.
    machines.on("desktop")
    turn = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    machines.sync_both()
    machines.on("desktop")
    with pytest.raises(finance.WalletHasRepeats):
        vault.trash_entry(wallet.pk, mode=PUBLIC, now=AT_JAN_5)
    finance.delete_recurring(repeat.pk, mode=PUBLIC)
    vault.trash_entry(wallet.pk, mode=PUBLIC, now=AT_JAN_5)
    vault.purge_entry(wallet.pk, mode=PUBLIC)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not Wallet.objects.filter(pk=wallet.pk).exists()
        assert not Recurring.objects.filter(pk=repeat.pk).exists()
        assert not RecurringTurn.objects.filter(pk=turn.pk).exists()
        assert snapshot() == desk_snap


def test_restored_machine_mints_fresh_rev_for_budget_and_turn(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    del drive
    machines, _wallet, cat, repeat = _setup_repeat(keys, tmp_path, settings)

    machines.on("desktop")
    before = services.backup_now(now=NOW)
    machines.restore_desktop(before, give_up=True)
    assert Machine.objects.get().fresh_from > 0

    month = date(2027, 1, 1)
    vnd = currency_id("VND")
    finance.set_budgets(
        mode=PUBLIC,
        now=AT_JAN_5,
        month=month,
        currency_id=vnd,
        amounts={cat.pk: "3000000"},
    )
    budget = Budget.objects.get(category=cat, currency_id=vnd, month=month)
    assert budget.rev != budgets.budget_rev(budget.pk, amount=3_000_000, month_amount=None)

    turn = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert turn.rev != recurring.turn_rev(turn.pk, state=TurnState.SKIPPED, entry_id=None)


def test_restored_machine_repeat_brought_back_and_turn_skipped_again_never_lost_in_silence(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    del drive
    machines, _wallet, _cat, repeat = _setup_repeat(keys, tmp_path, settings)

    # Desktop backs up before any turn exists.
    machines.on("desktop")
    before = services.backup_now(now=NOW)

    # Laptop skips JAN_5 (deterministic r1), then deletes the repeat (cascading the turn)
    # while offline (pushed after desktop restores and edits the repeat).
    machines.on("laptop")
    t1 = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    r1 = t1.rev
    finance.delete_recurring(repeat.pk, mode=PUBLIC)

    # Desktop restores from `before` (fresh_from > 0), edits the repeat, syncs with laptop,
    # takes the repeat back ("Giữ bản máy này"), and converges so repeat is back on both.
    machines.on("desktop")
    machines.restore_desktop(before, give_up=True)
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=AT_JAN_5, changes={"name": "Tiền nhà 2"})
    machines.sync_both()
    machines.sync_both()
    machines.on("desktop")
    rep_conflict = Conflict.objects.get(
        entity="finance.recurring", entity_id=repeat.pk, closed_at__isnull=True
    )
    _resolve(rep_conflict, take=False)
    machines.sync_both()
    machines.sync_both()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert Recurring.objects.filter(pk=repeat.pk).exists()
        assert not RecurringTurn.objects.filter(pk=t1.pk).exists()

    # Restored desktop skips JAN_5 again -> MUST mint a fresh rev != r1 so laptop never drops it!
    machines.on("desktop")
    t2 = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    assert t2.pk == t1.pk
    assert t2.rev != r1

    machines.sync_both()
    machines.sync_both()

    # With a fresh rev, desktop's skip applies cleanly on laptop so both hold SKIPPED.
    machines.on("desktop")
    desk_snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert RecurringTurn.objects.get(recurring=repeat, due_on=JAN_5).state == TurnState.SKIPPED
        assert snapshot() == desk_snap


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("resolver", ["desktop", "laptop"])
@pytest.mark.parametrize("answer", ["keep_here", "take_there", "by_field"])
def test_held_delete_overwritten_by_peer_restore_resends_repeat_turns(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    resolver: str,
    answer: str,
) -> None:
    """When laptop deletes a repeat, then takes desktop's edit back while desktop edited
    again meanwhile, laptop's upsert replaces desktop's held DELETED_THERE with BOTH_EDITED
    and must still resend the repeat's settled turns."""
    del drive
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    wallet_a = make_wallet("Ví A", opened_on=START, opening_balance="20000000")
    wallet_b = make_wallet("Ví B", opened_on=START, opening_balance="20000000")
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    feb_5 = date(2027, 2, 5)
    at_feb_5 = datetime(2027, 2, 5, 2, 0, tzinfo=UTC)
    repeat = finance.create_recurring(
        mode=PUBLIC,
        now=AT_JAN_5,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet_a.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    t_skip = finance.skip_turn(repeat.pk, JAN_5, mode=PUBLIC, now=AT_JAN_5)
    t_rec = finance.record_turn(
        repeat.pk, feb_5, mode=PUBLIC, now=at_feb_5, values={"wallet": wallet_b.pk}
    )
    assert t_rec.entry is not None
    entry_id = t_rec.entry.pk
    machines.sync_both()

    # Desktop edits #1 and pushes; laptop deletes the repeat (cascading both turns) and pushes.
    machines.on("desktop")
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=at_feb_5, changes={"name": "Tiền nhà 1"})
    services.push(now=NOW)
    machines.on("laptop")
    finance.delete_recurring(repeat.pk, mode=PUBLIC)
    services.push(now=NOW)

    # Pull & apply in `first` order -> desktop holds DELETED_THERE, laptop holds DELETED_HERE.
    second = "laptop" if first == "desktop" else "desktop"
    for name in (first, second):
        machines.on(name)
        services.pull(now=NOW)
        services.apply_received(now=NOW)

    machines.on("desktop")
    assert (
        Conflict.objects.get(
            entity="finance.recurring", entity_id=repeat.pk, closed_at__isnull=True
        ).kind
        == ConflictKind.DELETED_THERE
    )
    # Desktop edits #2 while DELETED_THERE is open.
    finance.update_recurring(repeat.pk, mode=PUBLIC, now=at_feb_5, changes={"amount": "4500000"})

    # Laptop chooses "Lấy bản máy kia" and edits name so 2 choices differ for resolve_by_field.
    machines.on("laptop")
    lap_del = Conflict.objects.get(
        entity="finance.recurring", entity_id=repeat.pk, closed_at__isnull=True
    )
    assert lap_del.kind == ConflictKind.DELETED_HERE
    _resolve(lap_del, take=True)
    finance.update_recurring(
        repeat.pk, mode=PUBLIC, now=at_feb_5, changes={"name": "Tiền nhà laptop"}
    )

    _sync_order(machines, first)

    # Resolve the BOTH_EDITED conflict on `resolver` with `answer`.
    machines.on(resolver)
    both = Conflict.objects.get(
        entity="finance.recurring", entity_id=repeat.pk, closed_at__isnull=True
    )
    assert both.kind == ConflictKind.BOTH_EDITED
    detail = selectors.conflict_detail(both.pk, mode=PUBLIC)
    assert detail is not None
    seen = Seen(here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest)
    if answer == "keep_here":
        keep_here(both.pk, mode=PUBLIC, seen=seen, now=NOW)
    elif answer == "take_there":
        take_there(both.pk, mode=PUBLIC, seen=seen, now=NOW)
    else:
        resolve_by_field(
            both.pk,
            mode=PUBLIC,
            seen=seen,
            picks={"finance.recurring.name": Side.HERE, "finance.recurring.flow": Side.THERE},
            now=NOW,
        )

    machines.sync_both()
    machines.sync_both()

    # Expected (name, amount) for each (resolver, answer).
    desk_vals = ("Tiền nhà 1", 4_500_000)
    lap_vals = ("Tiền nhà laptop", 4_000_000)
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
        got = Recurring.objects.get(pk=repeat.pk)
        assert (got.name, got.amount) == expected
        assert RecurringTurn.objects.get(pk=t_skip.pk).state == TurnState.SKIPPED
        got_rec = RecurringTurn.objects.get(pk=t_rec.pk)
        assert (got_rec.state, got_rec.entry_id) == (TurnState.RECORDED, entry_id)
        assert LedgerEntry.objects.get(pk=entry_id).source == LedgerSource.REPEAT
        assert recurring.review_rows(mode=PUBLIC, today=feb_5).rows == ()
        assert snapshot() == desk_snap
