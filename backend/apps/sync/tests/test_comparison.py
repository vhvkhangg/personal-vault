"""What the comparison rows say on the conflict page (docs/modules/sync.md → What the page shows):
a relationship's kind, and amounts as money. Then and now of a backup: `test_old_versions`."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import UUID

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.finance.tests.factories import book, currency_id, make_category, make_wallet, transfer
from apps.people.models import RelationshipKind
from apps.people.tests.factories import link, make_person
from apps.sync import comparison, selectors
from apps.sync.models import Conflict, ConflictKind
from apps.sync.tests.laptop import NOW, item, record_now, with_rev
from apps.vault.models import ENTRY_ENTITY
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


def test_a_relationship_that_changed_its_kind_shows_it() -> None:
    row = link(make_person("A"), make_person("B"), kind=RelationshipKind.FRIEND)

    def to_family(record: dict[str, Any]) -> None:
        record["row"]["kind"] = "family"

    rows = _rows("people.relationship", row.pk, to_family)
    assert rows["Kiểu quan hệ"] == ("Bạn bè", "Gia đình", True)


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
