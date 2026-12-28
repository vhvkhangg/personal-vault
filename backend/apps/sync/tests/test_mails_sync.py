"""Two-machine sync tests for bank mails, deterministic ids/revs, restore and clashes."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.finance import duplicates, mails
from apps.finance import services as finance
from apps.finance.adapters import RawMail
from apps.finance.models import (
    BankMail,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    MailProblem,
    MailState,
    Wallet,
    WalletType,
)
from apps.finance.tests.factories import make_category, make_wallet
from apps.finance.tests.mail_samples import mb_card_mail, mb_transfer_mail
from apps.sync import selectors, services
from apps.sync.models import Conflict, ConflictClosed, ConflictKind, Machine
from apps.sync.services.resolve import (
    FieldsRefused,
    Side,
    resolve_by_field,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines, snapshot
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db(transaction=True)

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
MAILBOX = "b" * 64
START = date(2025, 1, 1)
T1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)


def _setup_two(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> tuple[TwoMachines, Wallet, Category, Category]:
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
    machines.on("desktop")
    bank = make_wallet(
        "Ngân hàng MB",
        wallet_type=WalletType.BANK,
        opened_on=START,
        opening_balance="10000000",
        mail_tails="6789, 4321",
    )
    coffee = make_category("Cà phê", flow=CategoryFlow.EXPENSE)
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    machines.sync_both()
    machines.on("desktop")
    return machines, bank, coffee, food


def _sync_order(machines: TwoMachines, first: str) -> None:
    second = "laptop" if first == "desktop" else "desktop"
    machines.on(first)
    services.sync_now(now=NOW)
    machines.on(second)
    services.sync_now(now=NOW)
    machines.on(first)
    services.sync_now(now=NOW)


def _raw(message_id: str, data: bytes, *, sent_at: datetime = T1) -> RawMail:
    return RawMail(message_id=message_id, sent_at=sent_at, data=data)


def _seed_remembered_coffee(machines: TwoMachines, coffee: Category) -> None:
    machines.on("desktop")
    raw = _raw(
        "seedc",
        mb_card_mail(occurred="2026-12-24 08:00:00", payee="HIGHLANDS COFFEE"),
        sent_at=T1 - timedelta(days=1),
    )
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    mail = BankMail.objects.get(message_id="seedc")
    finance.enter_mail(
        mail.pk,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    machines.sync_both()
    machines.on("desktop")


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_same_mail_read_and_auto_entered_on_both_has_one_entry_no_conflict_equal_rev(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    _seed_remembered_coffee(machines, coffee)

    raw = _raw(
        "auto1", mb_card_mail(occurred="2026-12-25 09:00:00", payee="HIGHLANDS COFFEE"), sent_at=T1
    )
    revs: dict[str, tuple[object, object]] = {}
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert finance.take_mails([raw], mailbox=MAILBOX, now=T1) == finance.TakenMails(1, 0)
        m = BankMail.objects.get(message_id="auto1")
        e = LedgerEntry.objects.get(mail=m)
        revs[name] = (m.rev, e.rev)
    assert revs["desktop"] == revs["laptop"]

    _sync_order(machines, first)
    machines.on("desktop")
    desk = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert LedgerEntry.objects.filter(mail__message_id="auto1").count() == 1
        assert snapshot() == desk


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("diff_kind", ["category", "tick_only"])
def test_same_mail_entered_differently_or_tick_only_raises_one_ledger_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str, diff_kind: str
) -> None:
    del drive
    machines, _, coffee, food = _setup_two(keys, tmp_path, settings)
    raw = _raw("diff1", mb_card_mail(occurred="2026-12-25 09:00:00", payee="NEW SHOP"), sent_at=T1)

    machines.on("desktop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    m_id = BankMail.objects.get(message_id="diff1").pk
    finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    machines.on("laptop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T1,
        values={
            "flow": LedgerFlow.EXPENSE,
            "category": food.pk if diff_kind == "category" else coffee.pk,
        },
        remember=diff_kind == "category",
        expected_state=None,
    )

    _sync_order(machines, first)

    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(
            entity="finance.bankmail", closed_at__isnull=True
        ).exists()
        assert LedgerEntry.objects.filter(mail_id=m_id).count() == 1
        assert (
            Conflict.objects.filter(entity="finance.ledgerentry", closed_at__isnull=True).count()
            == 1
        )


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_entered_here_skipped_there_keeps_transaction_without_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    raw = _raw("entskip", mb_card_mail(payee="SHOP SKIP"), sent_at=T1)

    machines.on("desktop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    m_id = BankMail.objects.get(message_id="entskip").pk
    entry = finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    machines.on("laptop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    finance.skip_mail(m_id, mode=PUBLIC)

    _sync_order(machines, first)
    machines.on("desktop")
    desk = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert LedgerEntry.objects.filter(pk=entry.pk, mail_id=m_id).exists()
        assert BankMail.objects.get(pk=m_id).state == MailState.SETTLED
        assert snapshot() == desk


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_brought_back_here_entered_there_keeps_entry_and_reasks_only_after_delete(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    raw = _raw("reopenent", mb_card_mail(payee="SHOP R"), sent_at=T1)
    machines.on("desktop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    m_id = BankMail.objects.get(message_id="reopenent").pk
    machines.sync_both()

    # Desktop skips then brings back (round 1); Laptop enters (round 0).
    machines.on("desktop")
    finance.skip_mail(m_id, mode=PUBLIC)
    finance.reopen_mail(m_id, mode=PUBLIC)

    machines.on("laptop")
    entry = finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    _sync_order(machines, first)

    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert LedgerEntry.objects.filter(pk=entry.pk, mail_id=m_id).exists()
        assert BankMail.objects.get(pk=m_id).state == MailState.WAITING
        assert BankMail.objects.get(pk=m_id).round == 1
        # A mail with a transaction does NOT show as waiting!
        assert mails.count_waiting_mails(mode=PUBLIC) == 0

    # After deleting the transaction, the mail is waiting once more.
    machines.on("desktop")
    finance.delete_ledger_entry(entry.pk, mode=PUBLIC)
    assert mails.count_waiting_mails(mode=PUBLIC) == 1


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_brought_back_on_both_has_equal_rev_and_no_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, _, _ = _setup_two(keys, tmp_path, settings)
    raw = _raw("reopenboth", mb_card_mail(payee="SHOP RB"), sent_at=T1)
    machines.on("desktop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    m_id = BankMail.objects.get(message_id="reopenboth").pk
    finance.skip_mail(m_id, mode=PUBLIC)
    machines.sync_both()

    revs: dict[str, object] = {}
    for name in ("desktop", "laptop"):
        machines.on(name)
        revs[name] = finance.reopen_mail(m_id, mode=PUBLIC).rev
    assert revs["desktop"] == revs["laptop"]

    _sync_order(machines, first)
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        mail = BankMail.objects.get(pk=m_id)
        assert (mail.state, mail.round) == (MailState.WAITING, 1)


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_two_mails_same_reference_one_read_by_each_both_enter_and_show_as_duplicates(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    # Seed remembered transfer payee.
    machines.on("desktop")
    finance.take_mails(
        [
            _raw(
                "trseed",
                mb_transfer_mail(
                    occurred="10-12-2026 08:00:00",
                    reference="FT_SEED_2",
                    payee="NGUYEN VAN B - 0000111122",
                ),
                sent_at=T1 - timedelta(days=15),
            )
        ],
        mailbox=MAILBOX,
        now=T1,
    )
    finance.enter_mail(
        BankMail.objects.get(message_id="trseed").pk,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    machines.sync_both()

    # Desktop reads message A with ref FT_SAME; Laptop reads message B with ref FT_SAME.
    machines.on("desktop")
    assert finance.take_mails(
        [
            _raw(
                "msgrefa",
                mb_transfer_mail(
                    occurred="25-12-2026 09:00:00",
                    reference="FT_SAME",
                    payee="NGUYEN VAN B - 0000111122",
                ),
                sent_at=T1,
            )
        ],
        mailbox=MAILBOX,
        now=T1,
    ) == finance.TakenMails(1, 0)
    e_a = LedgerEntry.objects.get(mail__message_id="msgrefa").pk

    machines.on("laptop")
    assert finance.take_mails(
        [
            _raw(
                "msgrefb",
                mb_transfer_mail(
                    occurred="25-12-2026 09:00:00",
                    reference="FT_SAME",
                    payee="NGUYEN VAN B - 0000111122",
                ),
                sent_at=T1 + timedelta(seconds=10),
            )
        ],
        mailbox=MAILBOX,
        now=T1,
    ) == finance.TakenMails(1, 0)
    e_b = LedgerEntry.objects.get(mail__message_id="msgrefb").pk

    _sync_order(machines, first)
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        groups = duplicates.duplicate_groups(mode=PUBLIC).groups
        assert any({e.pk for e in g} == {e_a, e_b} for g in groups)


@pytest.mark.parametrize("first", ["desktop", "laptop"])
@pytest.mark.parametrize("other_unreadable", [False, True])
def test_read_differently_by_two_versions_or_unreadable_by_one_raises_mail_conflict(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    first: str,
    other_unreadable: bool,
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)

    machines.on("desktop")
    finance.take_mails(
        [_raw("ver1", mb_card_mail(occurred="2026-12-25 08:00:00", payee="SHOP V1"), sent_at=T1)],
        mailbox=MAILBOX,
        now=T1,
    )
    m_id = BankMail.objects.get(message_id="ver1").pk
    finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    machines.on("laptop")
    if other_unreadable:
        raw_laptop = _raw("ver1", mb_card_mail(amount="-0 VND"), sent_at=T1)
    else:
        raw_laptop = _raw(
            "ver1", mb_card_mail(occurred="2026-12-25 08:00:00", payee="SHOP V2"), sent_at=T1
        )
    finance.take_mails([raw_laptop], mailbox=MAILBOX, now=T1)
    if not other_unreadable:
        finance.enter_mail(
            m_id,
            mode=PUBLIC,
            now=T1,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=True,
            expected_state=None,
        )

    _sync_order(machines, first)

    for name in ("desktop", "laptop"):
        machines.on(name)
        conflicts = list(Conflict.objects.filter(entity="finance.bankmail", closed_at__isnull=True))
        assert len(conflicts) == 1
        detail = selectors.conflict_detail(conflicts[0].pk, mode=PUBLIC)
        assert detail is not None
        if not other_unreadable:
            assert (
                Conflict.objects.filter(
                    entity="finance.ledgerentry", closed_at__isnull=True
                ).count()
                == 1
            )
        # While in conflict, this mail teaches nothing!
        probe = BankMail(
            kind=BankMail.objects.get(pk=m_id).kind,
            message_id="probever",
            mailbox=MAILBOX,
            sent_at=T2,
            payee="SHOP V1" if name == "desktop" else "SHOP V2",
        )
        assert mails.last_choice(probe, mode=PUBLIC) is None
        if other_unreadable and name == "laptop":
            assert BankMail.objects.get(pk=m_id).problem == MailProblem.NOT_READ


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_clash_of_two_rounds_ends_when_one_transaction_is_deleted(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    raw = _raw("clash1", mb_card_mail(payee="SHOP CLASH"), sent_at=T1)
    machines.on("desktop")
    finance.take_mails([raw], mailbox=MAILBOX, now=T1)
    m_id = BankMail.objects.get(message_id="clash1").pk
    machines.sync_both()

    # Desktop enters in round 0; Laptop skips, reopens (round 1), and enters in round 1.
    machines.on("desktop")
    e0 = finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    machines.on("laptop")
    finance.skip_mail(m_id, mode=PUBLIC)
    finance.reopen_mail(m_id, mode=PUBLIC)
    e1 = finance.enter_mail(
        m_id,
        mode=PUBLIC,
        now=T2,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    assert e0.pk != e1.pk

    _sync_order(machines, first)

    for name, expected_clashing in (("desktop", e1.pk), ("laptop", e0.pk)):
        machines.on(name)
        clash = Conflict.objects.get(entity="finance.ledgerentry", closed_at__isnull=True)
        assert (clash.kind, clash.entity_id) == (ConflictKind.CLASH, expected_clashing)
        # While the clash is open, this mail must not teach on either machine and next mail waits!
        probe_next = _raw(
            f"clashnext{name}",
            mb_card_mail(occurred="2026-12-25 14:00:00", payee="SHOP CLASH"),
            sent_at=T2 + timedelta(hours=1),
        )
        assert finance.take_mails([probe_next], mailbox=MAILBOX, now=T2 + timedelta(hours=1)) == (
            finance.TakenMails(entered=0, waiting=1)
        )
        next_mail = BankMail.objects.get(message_id=f"clashnext{name}")
        assert mails.last_choice(next_mail, mode=PUBLIC) is None
        # Skip the probe so the convergence assertion below sees only the clashing mail's entry.
        finance.skip_mail(next_mail.pk, mode=PUBLIC)

    # Owner deletes the entry on desktop -> clash resolves and both machines converge!
    machines.on("desktop")
    finance.delete_ledger_entry(e0.pk, mode=PUBLIC)
    machines.sync_both()
    machines.sync_both()

    machines.on("desktop")
    desk = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert list(LedgerEntry.objects.values_list("pk", flat=True)) == [e1.pk]
        assert snapshot() == desk
    machines.on("desktop")
    assert Conflict.objects.get(entity_id=e1.pk).closed_how == ConflictClosed.APPLIED_AFTER_CLASH


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_restored_machine_reads_all_again_and_new_mail_on_both_has_no_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    _seed_remembered_coffee(machines, coffee)

    old_raw = _raw(
        "oldmail",
        mb_card_mail(occurred="2026-12-25 08:00:00", payee="HIGHLANDS COFFEE"),
        sent_at=T1,
    )
    machines.on("desktop")
    backup_before = services.backup_now(now=NOW)
    assert finance.take_mails([old_raw], mailbox=MAILBOX, now=T1) == finance.TakenMails(1, 0)
    machines.sync_both()

    # Restore desktop from backup_before -> replays bundles, sets fresh_from > 0.
    machines.on("desktop")
    machines.restore_desktop(backup_before)
    assert Machine.objects.get().fresh_from > 0

    # Restored machine reads old_raw again: nothing entered twice!
    assert finance.take_mails([old_raw], mailbox=MAILBOX, now=T1) == finance.TakenMails(0, 0)

    # Now BOTH the restored desktop and laptop read and enter a brand-new mail the same way!
    new_raw = _raw(
        "afterrestore",
        mb_card_mail(occurred="2026-12-25 10:00:00", payee="HIGHLANDS COFFEE"),
        sent_at=T2,
    )
    revs: dict[str, tuple[object, object]] = {}
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert finance.take_mails([new_raw], mailbox=MAILBOX, now=T2) == finance.TakenMails(1, 0)
        m = BankMail.objects.get(message_id="afterrestore")
        e = LedgerEntry.objects.get(mail=m)
        revs[name] = (m.rev, e.rev)
    assert revs["desktop"] == revs["laptop"]

    _sync_order(machines, first)
    machines.on("desktop")
    desk = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert LedgerEntry.objects.filter(mail__message_id="afterrestore").count() == 1
        assert snapshot() == desk


@pytest.mark.parametrize("first", ["desktop", "laptop"])
def test_restored_before_deleted_entry_reads_mail_before_bundles_arrive_ends_deleted_on_both(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, first: str
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    _seed_remembered_coffee(machines, coffee)

    # Desktop backs up BEFORE the mail ever arrives.
    machines.on("desktop")
    backup_before = services.backup_now(now=NOW)

    # Laptop reads mail, auto-enters it, then deletes the transaction (NOT pushed yet!).
    mail_raw = _raw(
        "delbeforerestore",
        mb_card_mail(occurred="2026-12-25 11:00:00", payee="HIGHLANDS COFFEE"),
        sent_at=T1,
    )
    machines.on("laptop")
    assert finance.take_mails([mail_raw], mailbox=MAILBOX, now=T1) == finance.TakenMails(1, 0)
    laptop_entry_id = LedgerEntry.objects.get(mail__message_id="delbeforerestore").pk
    finance.delete_ledger_entry(laptop_entry_id, mode=PUBLIC)

    # Desktop restores from backup_before BEFORE Laptop's bundles arrive, and reads mail_raw again!
    machines.on("desktop")
    machines.restore_desktop(backup_before)
    assert Machine.objects.get().fresh_from > 0
    assert finance.take_mails([mail_raw], mailbox=MAILBOX, now=T1) == finance.TakenMails(1, 0)
    assert LedgerEntry.objects.filter(pk=laptop_entry_id).exists()

    # Now both machines sync in either order: transaction ends deleted on both, no conflict!
    _sync_order(machines, first)
    machines.on("desktop")
    desk = snapshot()
    for name in ("desktop", "laptop"):
        machines.on(name)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not LedgerEntry.objects.filter(pk=laptop_entry_id).exists()
        assert BankMail.objects.get(message_id="delbeforerestore").state == MailState.SETTLED
        assert snapshot() == desk


def test_mail_of_an_entry_stays_when_conflict_edit_is_mixed(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    del drive
    machines, _, coffee, _ = _setup_two(keys, tmp_path, settings)
    machines.on("desktop")
    finance.take_mails(
        [_raw("mixm", mb_card_mail(payee="SHOP MIX"), sent_at=T1)], mailbox=MAILBOX, now=T1
    )
    mail = BankMail.objects.get(message_id="mixm")
    entry = finance.enter_mail(
        mail.pk,
        mode=PUBLIC,
        now=T1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    from apps.sync.tests.held import hold, picks, record_of, seen

    # Incoming version tries to drop `mail_id` and change `note`.
    there = record_of("finance.ledgerentry", entry.pk)
    there["row"] |= {"mail_id": None, "remember": False, "note": "Ghi chú khác"}
    conflict = hold("finance.ledgerentry", entry.pk, there)
    chosen = {**picks(conflict), "finance.ledgerentry.flow": Side.THERE}
    with pytest.raises(FieldsRefused):
        resolve_by_field(conflict.pk, mode=PRIVATE, seen=seen(conflict), picks=chosen, now=T1)
    entry.refresh_from_db()
    assert entry.mail_id == mail.pk

    # Taking note from there while keeping flow/mail from here succeeds.
    keep_mail_picks = {
        **picks(conflict),
        "finance.ledgerentry.flow": Side.HERE,
        "finance.ledgerentry.note": Side.THERE,
    }
    resolve_by_field(conflict.pk, mode=PRIVATE, seen=seen(conflict), picks=keep_mail_picks, now=T1)
    entry.refresh_from_db()
    assert (entry.mail_id, entry.remember, entry.note) == (mail.pk, True, "Ghi chú khác")
