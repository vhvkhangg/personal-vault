"""Two-machine sync tests for budgets and category delete confirmation with incoming budgets."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.finance import budgets as budget_reads
from apps.finance import services as finance
from apps.finance.models import Budget, Category, CategoryFlow
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import currency_id, make_category
from apps.sync import selectors, services
from apps.sync.models import Conflict, ConflictKind
from apps.sync.services.resolve import Seen, keep_here, take_there
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines, snapshot
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

pytestmark = pytest.mark.django_db(transaction=True)

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
DEC = date(2026, 12, 1)
JAN = date(2027, 1, 1)
FEB = date(2027, 2, 1)
MAR = date(2027, 3, 1)
APR = date(2027, 4, 1)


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


def _setup_two(keys: FakeKeys, tmp_path: Path, settings: Settings) -> tuple[TwoMachines, Category]:
    machines = _make_machines(keys, tmp_path, settings)
    machines.on("desktop")
    cat = make_category("Quà tặng đồng bộ", flow=CategoryFlow.EXPENSE)
    machines.sync_both()
    machines.on("desktop")
    return machines, cat


def _resolve(conflict: Conflict, *, take: bool) -> None:
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    seen = Seen(here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest)
    if take:
        take_there(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)
    else:
        keep_here(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)


def test_same_budget_change_on_both_machines_produces_no_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    del drive
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    for name in ("desktop", "laptop"):
        machines.on(name)
        finance.set_budgets(
            mode=PUBLIC,
            now=FINANCE_NOW,
            month=FEB,
            currency_id=vnd,
            amounts={cat.pk: "3000000"},
            only_this_month=False,
        )

    machines.sync_both()
    machines.sync_both()

    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        row = next(
            line
            for line in budget_reads.budget_page(mode=PUBLIC, month=FEB, currency_id=vnd).lines
            if line.category_id == cat.pk
        )
        assert row.amount == 3_000_000
    machines.on("desktop")
    snap = snapshot()
    desktop_page = budget_reads.budget_page(mode=PUBLIC, month=FEB, currency_id=vnd)
    machines.on("laptop")
    assert snapshot() == snap
    assert budget_reads.budget_page(mode=PUBLIC, month=FEB, currency_id=vnd) == desktop_page

    # Both machines make the same change to the budget they both already have: still no conflict.
    for name in ("desktop", "laptop"):
        machines.on(name)
        finance.set_budgets(
            mode=PUBLIC,
            now=FINANCE_NOW,
            month=FEB,
            currency_id=vnd,
            amounts={cat.pk: "4500000"},
            only_this_month=True,
        )
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    snap2 = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert snapshot() == snap2
        row = next(
            line
            for line in budget_reads.budget_page(mode=PUBLIC, month=FEB, currency_id=vnd).lines
            if line.category_id == cat.pk
        )
        assert (row.amount, row.only_this_month) == (4_500_000, True)


@pytest.mark.parametrize("take", [False, True])
def test_two_different_amounts_produce_one_conflict_and_both_choices_converge(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, take: bool
) -> None:
    del drive
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "3000000"},
        only_this_month=False,
    )
    machines.on("laptop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "4000000"},
        only_this_month=False,
    )

    machines.sync_both()
    machines.on("desktop")
    conflicts = list(Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True))
    assert len(conflicts) == 1
    _resolve(conflicts[0], take=take)

    machines.sync_both()
    machines.sync_both()

    expected = 4_000_000 if take else 3_000_000
    machines.on("desktop")
    snap = snapshot()
    desktop_page = budget_reads.budget_page(mode=PUBLIC, month=FEB, currency_id=vnd)
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        page = budget_reads.budget_page(mode=PUBLIC, month=FEB, currency_id=vnd)
        assert page == desktop_page
        row = next(line for line in page.lines if line.category_id == cat.pk)
        assert row.amount == expected
        assert snapshot() == snap


@pytest.mark.parametrize("take", [False, True])
def test_feb_alone_here_and_from_here_there_is_one_conflict_and_march_april_follow(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, take: bool
) -> None:
    del drive
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    # Baseline 1 000 000 from Dec onward on both machines.
    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=DEC,
        currency_id=vnd,
        amounts={cat.pk: "1000000"},
        only_this_month=False,
    )
    machines.sync_both()

    # Desktop sets Feb ALONE to 5 000 000; Laptop sets Feb FROM HERE ON to 2 000 000.
    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "5000000"},
        only_this_month=True,
    )
    machines.on("laptop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "2000000"},
        only_this_month=False,
    )

    machines.sync_both()
    machines.on("desktop")
    [conflict] = list(Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True))
    _resolve(conflict, take=take)

    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert snapshot() == snap
        for month, expected in (
            (FEB, 2_000_000 if take else 5_000_000),
            (MAR, 2_000_000 if take else 1_000_000),
            (APR, 2_000_000 if take else 1_000_000),
        ):
            page = budget_reads.budget_page(mode=PUBLIC, month=month, currency_id=vnd)
            row = next(line for line in page.lines if line.category_id == cat.pk)
            assert row.amount == expected


def test_clashed_category_budget_kept_absent_restored_and_set_again_never_lost_silently(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    """A category held back by a name clash, its budget answered 'Giữ bản máy này',
    the category restored, and the budget set again must never be silently dropped."""
    del drive
    machines = _make_machines(keys, tmp_path, settings)
    vnd = currency_id("VND")

    # Desktop creates category C and sets a budget on it; laptop creates a same-named category.
    machines.on("desktop")
    cat_desktop = finance.create_category(name="Trùng tên", flow=CategoryFlow.EXPENSE)
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat_desktop.pk: "3000000"},
        only_this_month=False,
    )
    services.push(now=NOW)

    machines.on("laptop")
    cat_laptop = finance.create_category(name="Trùng tên", flow=CategoryFlow.EXPENSE)
    services.pull(now=NOW)
    services.apply_received(now=NOW)

    cat_conflict = Conflict.objects.get(
        entity="finance.category", entity_id=cat_desktop.pk, closed_at__isnull=True
    )
    assert cat_conflict.kind == ConflictKind.CLASH
    budget_conflict = Conflict.objects.get(entity="finance.budget", closed_at__isnull=True)
    assert budget_conflict.kind == ConflictKind.MISSING_LINK

    # Laptop answers "Giữ bản máy này" on the budget conflict -> tombstones the budget.
    _resolve(budget_conflict, take=False)
    machines.sync_both()  # laptop -> desktop -> laptop

    # Desktop now has the budget deleted.
    machines.on("desktop")
    assert not Budget.objects.filter(category_id=cat_desktop.pk).exists()

    # Laptop renames its clashing category so Desktop's category applies ("restored" on laptop).
    machines.on("laptop")
    finance.update_category(cat_laptop.pk, changes={"name": "Khác tên"})
    services.apply_received(now=NOW)
    assert Category.objects.filter(pk=cat_desktop.pk).exists()
    machines.sync_both()

    # Now Desktop sets the SAME budget amount again on the restored category and syncs!
    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat_desktop.pk: "3000000"},
        only_this_month=False,
    )
    machines.sync_both()

    # Must NEVER be silently lost: either applied or raised as a conflict on laptop!
    machines.on("laptop")
    open_conflicts = list(Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True))
    if open_conflicts:
        assert open_conflicts[0].kind == ConflictKind.DELETED_HERE
        _resolve(open_conflicts[0], take=True)
        machines.sync_both()
        machines.sync_both()

    machines.on("desktop")
    snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert snapshot() == snap
        row = Budget.objects.get(category_id=cat_desktop.pk, currency_id=vnd, month=FEB)
        assert row.amount == 3_000_000


@pytest.mark.parametrize("order", ["delete_first", "budget_first"])
@pytest.mark.parametrize("mode_case", ["added", "edited"])
@pytest.mark.parametrize("take", [False, True])
def test_category_deleted_there_with_budget_added_or_edited_here(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    order: str,
    mode_case: str,
    take: bool,
) -> None:
    del drive
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    if mode_case == "edited":
        machines.on("desktop")
        finance.set_budgets(
            mode=PUBLIC,
            now=FINANCE_NOW,
            month=FEB,
            currency_id=vnd,
            amounts={cat.pk: "1000000"},
            only_this_month=False,
        )
        machines.sync_both()

    # Laptop deletes category offline; Desktop adds or edits budget offline.
    machines.on("laptop")
    finance.delete_category(cat.pk)
    services.push(now=NOW)

    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "2500000"},
        only_this_month=False,
    )
    services.push(now=NOW)

    if order == "delete_first":
        machines.on("desktop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
    else:
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
        machines.on("desktop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)

    machines.on("desktop")
    cat_conflict = Conflict.objects.get(
        entity="finance.category", entity_id=cat.pk, closed_at__isnull=True
    )
    assert cat_conflict.kind == ConflictKind.DELETED_WITH_NEW
    _resolve(cat_conflict, take=take)

    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    snap = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert snapshot() == snap
        if take:
            assert not Category.objects.filter(pk=cat.pk).exists()
            assert not Budget.objects.filter(category_id=cat.pk).exists()
        else:
            assert Category.objects.filter(pk=cat.pk).exists()
            assert Budget.objects.get(category_id=cat.pk, month=FEB).amount == 2_500_000


def test_category_delete_confirmation_refuses_when_budget_arrives_by_sync_meanwhile(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    del drive
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    # Desktop opens category delete confirmation while there are no budgets on `cat`.
    machines.on("desktop")
    client: Client = make_owner_client()
    delete_url = f"/admin/finance/category/{cat.pk}/delete/"
    confirm_html = client.get(delete_url).content.decode()
    match = re.search(r'<input[^>]+name="pv_state"[^>]+value="([^"]*)"', confirm_html)
    assert match is not None
    pv_state = match.group(1)

    # Laptop adds a budget on `cat` and syncs to Desktop before Desktop confirms delete!
    machines.on("laptop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "2000000"},
        only_this_month=False,
    )
    services.push(now=NOW)

    machines.on("desktop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    assert Budget.objects.filter(category_id=cat.pk).exists()

    # Desktop confirms delete with the stale token -> refused, category & budget remain!
    resp = client.post(delete_url, {"post": "yes", "pv_state": pv_state}, follow=True)
    assert resp.status_code == 200
    assert Category.objects.filter(pk=cat.pk).exists()
    assert Budget.objects.filter(category_id=cat.pk).exists()
    assert "chưa xóa gì" in resp.content.decode()


def test_received_budget_recreated_after_category_delete_and_restore_never_lost_silently_a(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    """Finding 12(a): A sets 100, sync; B deletes category, category comes back via conflict
    answer, B sets 100 again; A meanwhile changed it to 200. Must raise a conflict (never
    silently drop B's 100)."""
    from apps.sync.models import AppliedChange
    from apps.vault.models import SyncChange

    del drive
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    # A sets 100, both sync -> B only RECEIVED the budget (no local SyncChange for it on B).
    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "100"},
        only_this_month=False,
    )
    machines.sync_both()

    # A renames the category and pushes; B offline deletes the category (cascading budget 100).
    machines.on("desktop")
    finance.update_category(cat.pk, changes={"name": "Quà tặng A"})
    services.push(now=NOW)

    machines.on("laptop")
    budget_id = Budget.objects.get(category_id=cat.pk, currency_id=vnd, month=FEB).pk
    assert not SyncChange.objects.filter(entity="finance.budget", entity_id=budget_id).exists()
    assert AppliedChange.objects.filter(entity="finance.budget", entity_id=budget_id).exists()
    finance.delete_category(cat.pk)
    services.push(now=NOW)
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    cat_conflict = Conflict.objects.get(
        entity="finance.category", entity_id=cat.pk, closed_at__isnull=True
    )
    assert cat_conflict.kind == ConflictKind.DELETED_HERE

    # B brings the category back via conflict answer (`take_there`) and sets 100 again.
    _resolve(cat_conflict, take=True)
    assert not Budget.objects.filter(category_id=cat.pk).exists()
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "100"},
        only_this_month=False,
    )

    # Meanwhile A changed its budget to 200.
    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "200"},
        only_this_month=False,
    )

    machines.sync_both()
    machines.sync_both()

    # Must NOT silently end at 200 on both with zero conflicts!
    machines.on("desktop")
    desktop_conflicts = list(
        Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True)
    )
    machines.on("laptop")
    laptop_conflicts = list(
        Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True)
    )
    assert desktop_conflicts or laptop_conflicts


def test_received_budget_recreated_with_lost_delete_bundle_never_diverges_silently_b(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    """Finding 12(b): A sets 100 then 200 sent together; B deletes category, brings it back and
    sets 100 again; when B's delete bundle is lost and resent, machines must NEVER stay
    silently different (A=200, B=100) with no conflict."""
    from apps.sync.models import AppliedChange
    from apps.vault.models import SyncChange

    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    # A sets 100 then 200 in one push; B pulls both together (earlier_revs carries 100's rev).
    machines.on("desktop")
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "100"},
        only_this_month=False,
    )
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "200"},
        only_this_month=False,
    )
    machines.sync_both()

    # A renames the category and pushes; B deletes the category (pushing bundle 1), then brings
    # it back via conflict answer and sets 100 again (pushing bundle 2).
    machines.on("desktop")
    finance.update_category(cat.pk, changes={"name": "Quà tặng B"})
    services.push(now=NOW)

    machines.on("laptop")
    budget_id = Budget.objects.get(category_id=cat.pk, currency_id=vnd, month=FEB).pk
    assert not SyncChange.objects.filter(entity="finance.budget", entity_id=budget_id).exists()
    assert AppliedChange.objects.filter(entity="finance.budget", entity_id=budget_id).exists()
    finance.delete_category(cat.pk)
    services.push(now=NOW)
    delete_bundles = sorted(drive.glob("laptop-*.age"))
    assert delete_bundles
    delete_bundle = delete_bundles[-1]
    lost_seq = int(delete_bundle.stem.rsplit("-", 1)[1])

    services.pull(now=NOW)
    services.apply_received(now=NOW)
    cat_conflict = Conflict.objects.get(
        entity="finance.category", entity_id=cat.pk, closed_at__isnull=True
    )
    _resolve(cat_conflict, take=True)
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "100"},
        only_this_month=False,
    )
    services.push(now=NOW)

    # Lose B's delete bundle before A pulls, then let A ask for resend and B resend.
    delete_bundle.unlink()
    machines.on("desktop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    services.ask_resend(machine="laptop", sequence=lost_seq, now=NOW)
    services.push(now=NOW)

    machines.on("laptop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    services.push(now=NOW)

    machines.on("desktop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)

    desktop_amount = Budget.objects.get(category_id=cat.pk, currency_id=vnd, month=FEB).amount
    desktop_conflicts = list(
        Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True)
    )
    machines.on("laptop")
    laptop_amount = Budget.objects.get(category_id=cat.pk, currency_id=vnd, month=FEB).amount
    laptop_conflicts = list(
        Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True)
    )

    # Either a conflict is raised or both machines hold the same amount — never silent divergence!
    assert desktop_conflicts or laptop_conflicts or desktop_amount == laptop_amount


def test_never_here_budget_conflict_retyped_with_first_amount_keeps_a_question(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    """Round 2 Finding 1: B sets 100 (r1), A gets it and changes to 200 (r2); B restores from
    a backup before r1 (bundle with r1 given up), pulls r2 held as NEVER_HERE, and types 100
    again. Must NOT mint r1 and let r2 silently overwrite 100 on the next sync."""
    machines, cat = _setup_two(keys, tmp_path, settings)
    vnd = currency_id("VND")

    # Desktop (B) backs up before setting 100, then sets 100 (r1) and syncs to Laptop (A).
    machines.on("desktop")
    before = services.backup_now(now=NOW)
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "100"},
        only_this_month=False,
    )
    services.push(now=NOW)
    r1_bundle = sorted(drive.glob("desktop-*.age"))[-1]

    # Laptop (A) pulls r1, changes to 200 (r2, base=r1), and pushes.
    machines.on("laptop")
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "200"},
        only_this_month=False,
    )
    services.push(now=NOW)

    # Lose Desktop's bundle with r1 and restore Desktop from `before` giving up lost bundles.
    r1_bundle.unlink()
    machines.on("desktop")
    machines.restore_desktop(before, give_up=True)

    # Desktop pulls r2: held as NEVER_HERE (no AppliedChange and no SyncChange for the budget).
    services.pull(now=NOW)
    services.apply_received(now=NOW)
    held = Conflict.objects.get(entity="finance.budget", closed_at__isnull=True)
    assert held.kind == ConflictKind.NEVER_HERE

    # Owner types 100 on Desktop again, then both machines sync.
    finance.set_budgets(
        mode=PUBLIC,
        now=FINANCE_NOW,
        month=FEB,
        currency_id=vnd,
        amounts={cat.pk: "100"},
        only_this_month=False,
    )
    machines.sync_both()
    machines.sync_both()

    # Must still have an open conflict on at least one machine (never silently 200 everywhere).
    machines.on("desktop")
    desktop_conflicts = list(
        Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True)
    )
    machines.on("laptop")
    laptop_conflicts = list(
        Conflict.objects.filter(entity="finance.budget", closed_at__isnull=True)
    )
    assert desktop_conflicts or laptop_conflicts
