"""What the comparison rows say on the conflict page (docs/modules/sync.md → What the page shows):
a person's relationships, amounts as money, and grouped fields (Choosing per field).
Then and now of a backup: `test_old_versions`."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps

from apps.fiction.tests.factories import make_fiction
from apps.finance.tests.factories import book, currency_id, make_category, make_wallet, transfer
from apps.people.models import RelationshipKind
from apps.people.services import PersonDetails
from apps.people.tests.factories import make_person
from apps.sync import comparison, hooks, selectors
from apps.sync.models import Conflict, ConflictKind
from apps.sync.tests.held import MARK, MOMENT, detail_of, hold, record_of
from apps.sync.tests.laptop import NOW, item, record_now, with_rev
from apps.vault.models import ENTRY_ENTITY, Entry
from shared.ids import new_id
from shared.plain_json import encode
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE
LEDGER = "finance.ledgerentry"
DAY = date(2026, 12, 13)


def _rows(
    entity: str, entity_id: UUID, change: Callable[[dict[str, Any]], None]
) -> dict[str, tuple[str, str, bool]]:
    """The conflict page's rows, by field, when the laptop sent the record with `change` made."""
    record = record_now(entity, entity_id)
    assert record is not None
    change(record)
    rev = new_id()
    sent = item(entity, entity_id, base=new_id(), rev=rev, record=with_rev(record, rev))
    conflict = Conflict.objects.create(
        entity=entity, entity_id=entity_id, kind=ConflictKind.BOTH_EDITED, machine="laptop",
        sequence=1, incoming=json.dumps(sent, default=encode), detected_at=NOW,
    )  # fmt: skip
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    return {row.field: (row.here, row.there, row.differs) for row in detail.rows}


def test_a_conflict_shows_no_private_text_in_its_repr() -> None:
    story = make_fiction("CANARY-PRIVATE", nsfw=True)
    record = record_now(ENTRY_ENTITY, story.pk)
    assert record is not None
    links = selectors._ConflictLinks(PRIVATE, {})
    shown = comparison.shown(record, links=links)
    rows = comparison.comparison_rows(shown, {}, mode=PRIVATE)
    assert any("CANARY-PRIVATE" in row.here for row in rows)
    detail = selectors.ConflictDetail(
        Conflict(), "", rows, here_rev=None, there_rev=new_id(), keep_deletes=False,
        take_deletes=False,
    )  # fmt: skip
    assert "CANARY" not in repr(detail) + repr(rows) + repr(shown)


def _amount(number: int) -> Callable[[dict[str, Any]], None]:
    def change(record: dict[str, Any]) -> None:
        record["row"]["amount"] = number

    return change


def test_a_persons_relationships_that_changed_show_in_words() -> None:
    person = make_person("A", details=PersonDetails(relationships=[RelationshipKind.FRIEND]))

    def to_family(record: dict[str, Any]) -> None:
        record["children"]["people.personrelationship"][0]["kind"] = "family"

    rows = _rows(ENTRY_ENTITY, person.pk, to_family)
    assert rows["Quan hệ với tôi"] == ("Quan hệ: Bạn bè", "Quan hệ: Gia đình", True)


@pytest.mark.parametrize(
    ("code", "typed", "sent", "here", "there"),
    [
        ("USD", "1500.00", 150_050, "1500.00 USD", "1500.50 USD"),
        ("VND", "45000", 46_000, "45000 VND", "46000 VND"),
    ],
)
def test_an_amount_reads_as_money_in_the_wallets_currency(
    code: str, typed: str, sent: int, here: str, there: str
) -> None:
    wallet = make_wallet(currency_id=currency_id(code), opening_balance="0")
    entry = book(wallet, make_category(), typed, occurred_on=DAY)
    assert _rows(LEDGER, entry.pk, _amount(sent))["Số tiền"] == (here, there, True)


def test_the_two_amounts_of_a_transfer_have_each_their_own_currency() -> None:
    dong, dollar = make_wallet("Ví một"), make_wallet("Ví hai", currency_id=currency_id("USD"))
    entry = transfer(dong, dollar, "250000", to_amount="10.05", occurred_on=DAY)
    rows = _rows(LEDGER, entry.pk, _amount(260_000))
    assert rows["Số tiền"] == ("250000 VND", "260000 VND", True)
    assert rows["Số tiền nhận"] == ("10.05 USD", "10.05 USD", False)


def test_an_amount_that_is_not_there_stays_empty() -> None:
    entry = book(make_wallet(), make_category(), "45000", occurred_on=DAY)
    assert _rows(LEDGER, entry.pk, _amount(1))["Số tiền nhận"] == ("—", "—", False)


def test_the_opening_balance_of_a_wallet_reads_as_money() -> None:
    wallet = make_wallet(currency_id=currency_id("USD"), opening_balance="-12.30")

    def other_balance(record: dict[str, Any]) -> None:
        record["module"]["row"]["opening_balance"] = 150_000

    rows = _rows(ENTRY_ENTITY, wallet.pk, other_balance)
    assert rows["Số dư đầu"] == ("-12.30 USD", "1500.00 USD", True)


@pytest.mark.parametrize(
    ("code", "typed", "sent", "here", "there"),
    [
        ("USD", "-12.30", 150_050, "-12.30 USD", "1500.50 USD"),
        ("VND", "1500000", 1_450_000, "1500000 VND", "1450000 VND"),
    ],
)
def test_a_wallet_check_balance_reads_as_money_in_the_wallets_currency(
    code: str, typed: str, sent: int, here: str, there: str
) -> None:
    from apps.finance import services as finance
    from apps.finance.tests.factories import NOW as FINANCE_NOW

    wallet = make_wallet(currency_id=currency_id(code), opening_balance="0")
    check = finance.create_wallet_check(wallet.pk, mode=PRIVATE, now=FINANCE_NOW, balance=typed)

    def other_balance(record: dict[str, Any]) -> None:
        record["row"]["balance"] = sent

    assert _rows("finance.walletcheck", check.pk, other_balance)["Số dư thực tế"] == (
        here,
        there,
        True,
    )


@pytest.mark.parametrize(
    ("code", "typed", "sent", "here", "there"),
    [
        ("USD", "150.00", 20_050, "150.00 USD", "200.50 USD"),
        ("VND", "3000000", 0, "3000000 VND", "0 VND"),
    ],
)
def test_budget_amounts_read_as_money_and_stand_together_as_one_choice(
    code: str, typed: str, sent: int, here: str, there: str
) -> None:
    from apps.finance import services as finance
    from apps.finance.models import Budget
    from apps.finance.tests.factories import NOW as FINANCE_NOW

    cur = currency_id(code)
    cat = make_category("Ngân sách so sánh")
    finance.set_budgets(
        mode=PRIVATE,
        now=FINANCE_NOW,
        month=date(2026, 12, 1),
        currency_id=cur,
        amounts={cat.pk: typed},
        only_this_month=False,
    )
    row = Budget.objects.get(category=cat, currency_id=cur)

    def other(record: dict[str, Any]) -> None:
        record["row"]["amount"] = sent
        record["row"]["month_amount"] = sent

    rows = _rows("finance.budget", row.pk, other)
    assert rows["Ngân sách từ tháng này"] == (here, there, True)
    assert rows["Ngân sách chỉ tháng này"] == ("—", there, True)

    Conflict.objects.filter(entity="finance.budget", entity_id=row.pk).delete()
    peer = record_of("finance.budget", row.pk)
    peer["row"] |= {"amount": None, "month_amount": sent}
    detail_rows = detail_of(hold("finance.budget", row.pk, peer)).rows
    assert comparison.choices_of(detail_rows) == {"finance.budget.amount"}


def test_recurring_amount_and_turn_entry_name_in_conflict() -> None:
    from datetime import UTC, datetime

    from apps.finance import services as finance
    from apps.finance.models import LedgerFlow, RecurringTurn, TurnState

    wallet = make_wallet("Ngân hàng A")
    cat = make_category("Nhà ở")
    day = date(2027, 1, 5)
    at_day = datetime(2027, 1, 5, 2, 0, tzinfo=UTC)
    repeat = finance.create_recurring(
        mode=PRIVATE,
        now=at_day,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=day,
    )

    def other_amount(record: dict[str, Any]) -> None:
        record["row"]["amount"] = 4_500_000

    assert _rows("finance.recurring", repeat.pk, other_amount)["Số tiền"] == (
        "4000000 VND",
        "4500000 VND",
        True,
    )

    turn = finance.record_turn(repeat.pk, day, mode=PRIVATE, now=at_day)
    second = finance.create_ledger_entry(
        mode=PRIVATE,
        now=at_day,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=cat.pk,
        amount="4200000",
        occurred_on=day,
        note="Tiền nhà máy kia",
    )
    assert isinstance(turn, RecurringTurn)

    def other_turn(record: dict[str, Any]) -> None:
        record["row"]["state"] = TurnState.RECORDED
        record["row"]["entry_id"] = second.pk

    turn_rows = _rows("finance.recurringturn", turn.pk, other_turn)
    assert turn_rows["Giao dịch"] == (
        "05/01/2027 · 4 000 000 VND · Ngân hàng A mẫu · Tiền nhà",
        "05/01/2027 · 4 200 000 VND · Ngân hàng A mẫu · Tiền nhà máy kia",
        True,
    )
    Conflict.objects.filter(entity="finance.recurringturn", entity_id=turn.pk).delete()
    peer = record_of("finance.recurringturn", turn.pk)
    peer["row"] |= {"state": TurnState.SKIPPED, "entry_id": None}
    detail_rows = detail_of(hold("finance.recurringturn", turn.pk, peer)).rows
    assert comparison.choices_of(detail_rows) == {"finance.recurringturn.state"}


def test_an_amount_whose_currency_is_not_found_says_so() -> None:
    wallet = make_wallet()
    entry = book(wallet, make_category(), "45000", occurred_on=DAY)

    def unknown_wallet(record: dict[str, Any]) -> None:
        record["row"]["wallet_id"] = new_id()

    def unknown_currency(record: dict[str, Any]) -> None:
        record["module"]["row"]["currency_id"] = new_id()

    assert _rows(LEDGER, entry.pk, unknown_wallet)["Số tiền"] == (
        "45000 VND", "45000 (đơn vị nhỏ nhất)", True,
    )  # fmt: skip
    assert _rows(ENTRY_ENTITY, wallet.pk, unknown_currency)["Số dư đầu"] == (
        "1500000 VND", "1500000 (đơn vị nhỏ nhất)", True,
    )  # fmt: skip


# --- what the owner chooses, and what goes together (Choosing per field) ---------------------

STORY = "fiction.fiction"
NAMES, TAGS = "vault.entryname", "vault.entrytag"
DECISIONS = "people.followdecision"
# The table of the spec, in its order.
TOGETHER = {
    ("fiction.fiction.volume_chapters", "fiction.fiction.chapter_count"),
    (
        "fiction.fiction.progress_volume",
        "fiction.fiction.progress_kind",
        "fiction.fiction.progress_number",
    ),
    ("fiction.chapter.marked", "fiction.chapter.note"),
    ("fiction.chapter.volume", "fiction.chapter.kind", "fiction.chapter.number"),
    ("film.episode.marked", "film.episode.note"),
    ("film.episode.season", "film.episode.number"),
    (
        "vault.workarc.first_group",
        "vault.workarc.first",
        "vault.workarc.last_group",
        "vault.workarc.last",
    ),
    ("people.person.birth_year", "people.person.birth_month", "people.person.birth_day"),
    ("people.account.platform_id", "people.account.handle", "people.account.external_id",
     "people.account.url"),
    ("location.place.street", "location.place.ward_id", "location.place.province_id",
     "location.place.country_id"),
    ("location.place.latitude", "location.place.longitude"),
    ("location.place.price_low", "location.place.price_high", "location.place.currency_id"),
    ("finance.wallet.currency_id", "finance.wallet.opening_balance", "finance.wallet.opened_on"),
    ("finance.ledgerentry.flow", "finance.ledgerentry.wallet_id", "finance.ledgerentry.amount",
     "finance.ledgerentry.category_id", "finance.ledgerentry.to_wallet_id",
     "finance.ledgerentry.to_amount", "finance.ledgerentry.not_duplicate",
     "finance.ledgerentry.mail_id", "finance.ledgerentry.remember"),
    (
        "finance.bankmail.kind",
        "finance.bankmail.mailbox",
        "finance.bankmail.sent_at",
        "finance.bankmail.occurred_at",
        "finance.bankmail.amount_text",
        "finance.bankmail.currency_code",
        "finance.bankmail.payee",
        "finance.bankmail.content",
        "finance.bankmail.reference",
        "finance.bankmail.tail",
        "finance.bankmail.paid_from",
        "finance.bankmail.subject",
        "finance.bankmail.problem",
        "finance.bankmail.state",
        "finance.bankmail.round",
    ),
    ("finance.budget.amount", "finance.budget.month_amount"),
    (
        "finance.recurring.flow",
        "finance.recurring.wallet_id",
        "finance.recurring.amount",
        "finance.recurring.category_id",
        "finance.recurring.to_wallet_id",
    ),
    (
        "finance.recurring.unit",
        "finance.recurring.every",
        "finance.recurring.first_on",
        "finance.recurring.last_on",
        "finance.recurring.remind_from",
    ),
    ("finance.recurringturn.state", "finance.recurringturn.entry_id"),
    ("people.credit.role", "people.credit.character"),
    ("feed.article.url", "feed.article.site"),
    ("media.media.is_primary", "media.media.deleted_at"),
}  # fmt: skip


def test_a_row_that_differs_has_a_choice_and_the_others_have_none() -> None:
    story = make_fiction()
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"] |= {"rating": 8, "updated_at": NOW}
    record["module"]["row"]["review"] = "Hay"
    record["children"][NAMES][0]["text"] = "Tên khác"

    rows = detail_of(hold(ENTRY_ENTITY, story.pk, record)).rows

    assert {row.choice for row in rows if row.differs} == {
        "vault.entry.rating", f"{STORY}.review", NAMES, "",
    }  # fmt: skip
    [moment] = [row for row in rows if row.differs and not row.choice]
    assert moment.field == "Sửa lần cuối"
    assert {(row.choice, row.follows) for row in rows if not row.differs} == {("", "")}
    assert {row.follows for row in rows} == {""}
    assert comparison.choices_of(rows) == {"vault.entry.rating", f"{STORY}.review", NAMES}


def test_the_rows_of_one_choice_stand_together_under_the_first_that_differs() -> None:
    entry = book(make_wallet(), make_category(), "45000", occurred_on=DAY)
    record = record_of(LEDGER, entry.pk)
    record["row"] |= {
        "amount": 46_000, "wallet_id": make_wallet("Ví hai").pk, "note": "Khác",
        "occurred_on": date(2026, 12, 14),
    }  # fmt: skip

    rows = detail_of(hold(LEDGER, entry.pk, record)).rows

    fields = [row.field for row in rows]
    first = fields.index("Số tiền")
    assert fields[first : first + 2] == ["Số tiền", "Ví"]
    chosen = {row.field: (row.choice, row.follows) for row in rows if row.differs}
    assert chosen == {
        "Số tiền": (f"{LEDGER}.flow", ""),
        "Ví": (f"{LEDGER}.flow", "Số tiền"),
        "Ghi chú": (f"{LEDGER}.note", ""),
        "Ngày": (f"{LEDGER}.occurred_on", ""),
    }
    alone = [row.field for row in rows if row.field != "Ví"]
    assert alone == sorted(alone)  # only what follows leaves its place


def test_a_group_that_is_equal_has_no_choice() -> None:
    entry = book(make_wallet(), make_category(), "45000", occurred_on=DAY)
    record = record_of(LEDGER, entry.pk)
    record["row"]["note"] = "Khác"
    rows = detail_of(hold(LEDGER, entry.pk, record)).rows
    assert comparison.choices_of(rows) == {f"{LEDGER}.note"}


def _follow_decisions(*ids: UUID, account: UUID) -> list[dict[str, Any]]:
    return [
        {"id": one, "account_id": account, "status": status, "decided_on": DAY, "reason": "",
         "seen_at": ""}
        for one, status in zip(ids, ("followed", "unfollowed"), strict=True)
    ]  # fmt: skip


def test_two_decisions_of_one_day_in_another_order_differ() -> None:
    account, first, second = (UUID(int=number) for number in (1, 2, 3))

    def shown(*ids: UUID) -> comparison.Shown:
        children = {DECISIONS: _follow_decisions(*ids, account=account)}
        return comparison.shown(
            {"entry": {}, "module": None, "children": children},
            links=selectors._ConflictLinks(PRIVATE, {}),
        )

    [row] = comparison.comparison_rows(shown(first, second), shown(second, first), mode=PRIVATE)
    assert (row.differs, row.choice) == (True, DECISIONS)
    assert row.here.index("Đã unfollow") < row.there.index("Đã unfollow")  # the newest first
    [same] = comparison.comparison_rows(shown(first, second), shown(first, second), mode=PRIVATE)
    assert (same.differs, same.choice) == (False, "")


def test_two_lists_whose_order_says_nothing_are_equal_in_any_order() -> None:
    story = make_fiction()
    record = record_of(ENTRY_ENTITY, story.pk)
    [name] = record["children"][NAMES]
    more = {**name, "id": new_id(), "text": "Alias", "normalized": "alias", "is_primary": False}
    record["children"][NAMES] = [name, more]
    turned = copy.deepcopy(record)
    turned["children"][NAMES].reverse()
    links = selectors._ConflictLinks(PRIVATE, {})
    rows = comparison.comparison_rows(
        comparison.shown(record, links=links), comparison.shown(turned, links=links), mode=PRIVATE
    )
    assert not any(row.differs for row in rows)


def _version(**changes: Any) -> dict[str, Any]:
    """An entry with a module row and two lists."""
    return {
        "entry": {"id": 1, "rating": changes.get("rating"), "favorite": changes.get("favorite")},
        "module": {"model": STORY, "row": {"entry_ptr_id": 1, "review": changes.get("review")}},
        "children": {
            label: rows
            for label, rows in ((NAMES, changes.get("names")), (TAGS, changes.get("tags")))
            if rows
        },
    }


def test_a_version_with_some_fields_of_the_other_one() -> None:
    base = _version(rating=1, favorite=False, review="cũ", names=[{"text": "A"}])
    other = _version(rating=2, favorite=True, review="mới", names=[{"text": "B"}])
    before = copy.deepcopy((base, other))

    for choices, expected in (
        ({"vault.entry.rating"}, _version(rating=2, favorite=False, review="cũ",
                                          names=[{"text": "A"}])),
        ({f"{STORY}.review"}, _version(rating=1, favorite=False, review="mới",
                                       names=[{"text": "A"}])),
        ({NAMES}, _version(rating=1, favorite=False, review="cũ", names=[{"text": "B"}])),
        (set(), base),
    ):  # fmt: skip
        mixed = comparison.with_fields_of(base, other, choices)
        assert mixed == expected
        mixed["entry"]["rating"] = 9
        mixed["children"][NAMES][0]["text"] = "Z"
        assert (base, other) == before


def test_a_list_that_is_empty_on_one_side_is_taken_as_empty() -> None:
    tagged, bare = _version(tags=[{"tag_id": 1}]), _version()
    assert comparison.with_fields_of(tagged, bare, {TAGS})["children"] == {TAGS: []}
    assert comparison.with_fields_of(bare, tagged, {TAGS})["children"] == {TAGS: [{"tag_id": 1}]}


def test_a_name_brings_its_search_form_and_a_column_not_sent_stays() -> None:
    base = {"model": "vault.tag", "row": {"name": "Mèo", "normalized": "meo", "group_id": 1}}
    other = {"model": "vault.tag", "row": {"name": "Chó", "normalized": "cho"}}
    mixed = comparison.with_fields_of(base, other, {"vault.tag.name", "vault.tag.group_id"})
    assert mixed["row"] == {"name": "Chó", "normalized": "cho", "group_id": 1}
    older = {"model": "vault.tag", "row": {"group_id": 2}}
    mixed = comparison.with_fields_of(base, older, {"vault.tag.name", "vault.tag.group_id"})
    assert mixed["row"] == {"name": "Mèo", "normalized": "meo", "group_id": 2}


def test_only_the_fields_of_the_spec_go_together() -> None:
    assert set(hooks._groups.values()) == TOGETHER


@pytest.mark.parametrize("group", sorted(TOGETHER), ids=lambda group: group[0])
def test_a_pick_takes_every_field_that_goes_with_it(group: tuple[str, ...]) -> None:
    columns = [field.rpartition(".")[2] for field in group]
    label = group[0].rpartition(".")[0]
    model = django_apps.get_model(label)
    assert set(columns) <= {column.attname for column in model._meta.local_concrete_fields}

    def version(value: str) -> dict[str, Any]:
        row = {**dict.fromkeys(columns, value), "unrelated": value}
        if issubclass(model, Entry):
            return {"entry": {}, "module": {"model": label, "row": row}, "children": {}}
        return {"model": label, "row": row}

    mixed = comparison.with_fields_of(version("kia"), version("này"), {group[0]})
    row = mixed["module"]["row"] if "module" in mixed else mixed["row"]
    assert row == {**dict.fromkeys(columns, "này"), "unrelated": "kia"}


def test_a_field_goes_with_one_group_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hooks, "_groups", dict(hooks._groups))
    before = dict(hooks._groups)
    with pytest.raises(ValueError, match=r"people\.credit\.role"):
        hooks.register_together(("people.credit.position", "people.credit.role"))
    assert hooks._groups == before
    assert hooks.group_of("people.credit.position") is None


def test_the_mark_and_the_moment_of_an_entry_have_the_names_the_page_uses() -> None:
    columns = {f"{ENTRY_ENTITY}.{column.attname}" for column in Entry._meta.local_concrete_fields}
    assert {MARK, MOMENT} <= columns


def test_place_last_visited_on_formats_stored_date_and_keeps_unreadable_text() -> None:
    from apps.location.tests.factories import make_place

    place = make_place("Quán hiển thị ngày", last_visited_on="05/2019")

    def spoil_date(record: dict[str, Any]) -> None:
        record["module"]["row"]["last_visited_on"] = "not-a-date"

    rows = _rows(ENTRY_ENTITY, place.pk, spoil_date)
    here, there, differs = rows["Ghé gần nhất"]
    assert (here, there, differs) == ("05/2019", "not-a-date", True)


def test_place_price_shows_as_money_and_missing_currency_says_so() -> None:
    from apps.location.tests.factories import make_place
    from apps.vault.models import Currency

    usd = Currency.objects.get(code="USD")
    place = make_place("Quán hiển thị giá", price="50.000 - 80.000")

    def peer_usd(record: dict[str, Any]) -> None:
        record["module"]["row"] |= {
            "price_low": 1_234,
            "price_high": None,
            "currency_id": usd.pk,
        }

    rows = _rows(ENTRY_ENTITY, place.pk, peer_usd)
    assert rows["Giá thấp nhất"] == ("50000 VND", "12.34 USD", True)
    assert rows["Giá cao nhất"] == ("80000 VND", "—", True)
    assert rows["Tiền tệ"] == ("Đồng Việt Nam", "Đô la Mỹ", True)

    Conflict.objects.filter(entity=ENTRY_ENTITY, entity_id=place.pk).delete()

    def missing_currency(record: dict[str, Any]) -> None:
        record["module"]["row"] |= {
            "price_low": 1_234,
            "price_high": None,
            "currency_id": new_id(),
        }

    unknown_rows = _rows(ENTRY_ENTITY, place.pk, missing_currency)
    assert unknown_rows["Giá thấp nhất"] == ("50000 VND", "1234 (đơn vị nhỏ nhất)", True)


def test_bank_mail_name_never_shows_account_and_whole_mail_is_one_choice() -> None:
    from datetime import UTC, datetime

    from apps.finance import services as finance
    from apps.finance.adapters import RawMail
    from apps.finance.models import BankMail, LedgerFlow
    from apps.finance.tests.mail_samples import mb_card_mail, mb_transfer_mail

    at = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    wallet = make_wallet("Ví MB", mail_tails="4321, 6789")
    cat = make_category("Cà phê")
    finance.take_mails(
        [
            RawMail("cmpcard1", at, mb_card_mail(payee="HIGHLANDS COFFEE")),
            RawMail(
                "cmptr1",
                at,
                mb_transfer_mail(payee="NGUYEN VAN TEST - 0000111122 (VCB)", reference="FTCMP1"),
            ),
        ],
        mailbox="a" * 64,
        now=at,
    )
    card_mail = BankMail.objects.get(message_id="cmpcard1")
    tr_mail = BankMail.objects.get(message_id="cmptr1")
    entry = finance.enter_mail(
        card_mail.pk,
        mode=PRIVATE,
        now=at,
        values={"flow": LedgerFlow.EXPENSE, "category": cat.pk},
        remember=True,
        expected_state=None,
    )

    def other_mail(record: dict[str, Any]) -> None:
        record["row"]["mail_id"] = tr_mail.pk

    ledger_rows = _rows(LEDGER, entry.pk, other_mail)
    assert ledger_rows["Thư ngân hàng"] == (
        "Thư MB ngày 25/12/2026 · HIGHLANDS COFFEE",
        "Thư MB ngày 25/12/2026 · NGUYEN VAN TEST",
        True,
    )
    assert "0000111122" not in ledger_rows["Thư ngân hàng"][1]

    # Whole mail (every field except message_id) is one choice in a conflict.
    peer = record_of("finance.bankmail", card_mail.pk)
    peer["row"] |= {"payee": "OTHER SHOP", "amount_text": "90000", "round": 1}
    detail_rows = detail_of(hold("finance.bankmail", card_mail.pk, peer)).rows
    assert comparison.choices_of(detail_rows) == {"finance.bankmail.kind"}
    assert wallet.pk is not None


def test_media_deleted_at_shows_label_and_readable_time_in_conflict_and_old_versions(
    settings: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime

    from apps.media import services as media
    from apps.media.tests.factories import configure_drive, upload
    from apps.sync import old_versions, records
    from apps.sync.services import Side
    from apps.sync.services.open_backup import OpenBackup
    from apps.sync.services.take_back import SeenNow, take_back

    configure_drive(settings, tmp_path / "drive", monkeypatch)
    at_trash = datetime(2026, 12, 29, 9, 40, tzinfo=UTC)  # 16:40 in Vietnam (+07)
    story = make_fiction("Truyện có ảnh so sánh")
    [photo] = media.add_media(story.pk, mode=PRIVATE, files=[upload()], now=NOW)
    backup_records = {
        (entity, pk): comparison.plain_record(rec) for entity, pk, rec in records.every_record()
    }
    opened = OpenBackup(name="2026-12-29-0900", local_time=NOW, records=backup_records)

    media.trash_media(photo.pk, mode=PRIVATE, now=at_trash)

    # Conflict page: label "Lúc bỏ vào thùng rác", readable time, grouped with "Ảnh chính".
    peer = record_of("media.media", photo.pk)
    peer["row"] |= {"is_primary": True, "deleted_at": None}
    detail = detail_of(hold("media.media", photo.pk, peer))
    by_field = {row.field: row for row in detail.rows}
    assert by_field["Lúc bỏ vào thùng rác"].here == "29/12/2026 16:40"
    assert by_field["Lúc bỏ vào thùng rác"].there == "—"
    assert by_field["Lúc bỏ vào thùng rác"].differs is True
    assert by_field["Ảnh chính"].here == "Không"
    assert by_field["Ảnh chính"].there == "Có"
    assert comparison.choices_of(detail.rows) == {"media.media.is_primary"}

    # "Bản cũ": shows the field with readable time, state TRASHED, and taking back restores it.
    Conflict.objects.filter(entity="media.media", entity_id=photo.pk).delete()
    version = old_versions.old_version(opened, "media.media", photo.pk, mode=PRIVATE)
    assert version is not None
    assert (version.state, version.is_open_here, version.is_in_trash) == (
        old_versions.State.TRASHED,
        False,
        True,
    )
    old_by_field = {row.field: row for row in version.rows}
    assert old_by_field["Lúc bỏ vào thùng rác"].here == "29/12/2026 16:40"
    assert old_by_field["Lúc bỏ vào thùng rác"].there == "—"
    assert version.rev is not None
    take_back(
        opened,
        "media.media",
        photo.pk,
        picks={"media.media.is_primary": Side.THERE},
        seen=SeenNow(version.rev, version.is_nsfw, version.lost_links),
        mode=PRIVATE,
        still_private=lambda: True,
        now=at_trash,
    )
    photo.refresh_from_db()
    assert (photo.deleted_at, photo.is_primary) == (None, True)


def test_media_caption_shows_as_its_own_choice_in_conflict(
    settings: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.media import services as media
    from apps.media.tests.factories import configure_drive, upload

    configure_drive(settings, tmp_path / "drive", monkeypatch)
    story = make_fiction("Truyện so sánh chú thích")
    [photo] = media.add_media(
        story.pk, mode=PRIVATE, files=[upload()], caption="Chú thích máy này", now=NOW
    )
    peer = record_of("media.media", photo.pk)
    peer["row"]["caption"] = "Chú thích máy kia"
    detail = detail_of(hold("media.media", photo.pk, peer))
    by_field = {row.field: row for row in detail.rows}
    assert by_field["Chú thích"].here == "Chú thích máy này"
    assert by_field["Chú thích"].there == "Chú thích máy kia"
    assert by_field["Chú thích"].differs is True
    assert by_field["Chú thích"].choice == "media.media.caption"
    assert comparison.choices_of(detail.rows) == {"media.media.caption"}
