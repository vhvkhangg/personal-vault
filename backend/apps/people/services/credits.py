"""Writes for credits (docs/modules/people.md → Slice 5).

Work and person resolve by mode (a hidden one is "not found"). A credit is a synced record
of its own (`vault.insert_record` / `save_record` / `delete_record`): a write gives it a
new rev and leaves its ends alone, so it never looks like a change to the work or the
person (docs/modules/sync.md → Slice 1).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.people import selectors
from apps.people.models import (
    CHARACTER_MAX_LENGTH,
    CREDIT_ROLES,
    DUPLICATE_CREDIT_MESSAGE,
    Credit,
    CreditRole,
    PersonRole,
)
from apps.people.services.people import create_person
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode

CREDIT_FIELDS = frozenset({"role", "character", "position"})
POSITION_MAX = 32767  # PositiveSmallIntegerField


class InvalidCredit(VaultError, ValueError):
    """A role that fits the work, a character (actors only) up to 100 characters."""

    public_message = (
        "Vai trò phải hợp với tác phẩm (truyện: tác giả, họa sĩ, khác; phim: đạo diễn, biên "
        "kịch, diễn viên, khác); chỉ diễn viên có nhân vật, tối đa 100 ký tự; thứ tự từ 1 trở "
        "lên."
    )


class DuplicateCredit(VaultError):
    """This person already has this role in this work."""

    public_message = DUPLICATE_CREDIT_MESSAGE


def check_credit(*, kind: str, role: object, character: object) -> str:
    """The role fits the work's kind; the cleaned character, only for an actor. The admin
    form shows the same rule as a form error."""
    if role not in CREDIT_ROLES.get(kind, ()):
        raise InvalidCredit
    if not isinstance(character, str):
        raise InvalidCredit
    cleaned = unicodedata.normalize("NFC", character).strip()
    if len(cleaned) > CHARACTER_MAX_LENGTH or (cleaned and role != CreditRole.ACTOR):
        raise InvalidCredit
    return cleaned


def _rank(value: object) -> int:
    """A position sent in: a rank among the credits this mode sees (1 is the first)."""
    if type(value) is not int or not 1 <= value <= POSITION_MAX:
        raise InvalidCredit
    return value


def check_new_rank(work_id: UUID, position: object, *, mode: PrivacyMode) -> tuple[int, int]:
    """(rank asked for, rank after the last credit this mode sees) for a new credit; None
    asks for the last. The admin form shows the same rule as a form error."""
    last = len(selectors.credits_in_order(work_id, mode=mode)) + 1
    rank = last if position is None else _rank(position)
    if mode is not PrivacyMode.PRIVATE and rank > last:
        raise InvalidCredit
    return rank, last


def _numbers(order: list[Credit], *, mode: PrivacyMode) -> Iterable[int]:
    """The stored positions the credits take in this new order. With the PIN all are
    numbered 1, 2, 3… again; without it they share the positions they already had, so a
    credit this mode does not see stays where it is among them."""
    if mode is PrivacyMode.PRIVATE:
        return range(1, len(order) + 1)
    others = Credit.objects.filter(work_id=order[0].work_id).exclude(pk__in=[c.pk for c in order])
    taken = set(others.values_list("position", flat=True))
    numbers: list[int] = []
    for number in sorted(c.position for c in order):
        if numbers and number <= numbers[-1]:  # two machines gave the same one: take a free one
            number = numbers[-1] + 1
            while number in taken:
                number += 1
        numbers.append(number)
    return numbers


def _move(credit: Credit, rank: int, *, mode: PrivacyMode) -> None:
    """Put the credit at this rank among those this mode sees; each credit whose position
    changes records its change."""
    order = [c for c in selectors.credits_in_order(credit.work_id, mode=mode) if c.pk != credit.pk]
    order.insert(min(rank, len(order) + 1) - 1, credit)
    for number, each in zip(_numbers(order, mode=mode), order, strict=True):
        if each.position != number:
            each.position = number
            vault.save_record(each, fields=["position"])


@contextmanager
def _one_per_role() -> Iterator[None]:
    try:
        with transaction.atomic():  # savepoint: one credit per work, person and role
            yield
    except IntegrityError:
        raise DuplicateCredit from None


@transaction.atomic
def add_credit(
    work_id: UUID,
    *,
    mode: PrivacyMode,
    person_id: UUID,
    role: CreditRole | str,
    character: str = "",
    position: int | None = None,
) -> Credit:
    """Credit a person of any role in a story or a film, after the last credit this
    mode sees, or at `position` (a rank)."""
    work = selectors.get_work(work_id, mode=mode)
    person = selectors.get_person(person_id, mode=mode)
    cleaned = check_credit(kind=work.kind, role=role, character=character)
    rank, last = check_new_rank(work.pk, position, mode=mode)
    credit = Credit(
        work=work,
        person=person,
        role=role,
        character=cleaned,
        position=selectors.next_position(work.pk, mode=mode),
    )
    with _one_per_role():
        vault.insert_record(credit)
    if rank < last:
        _move(credit, rank, mode=mode)
    return credit


@transaction.atomic
def credit_new_person(
    work_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    name: str,
    role: CreditRole | str,
    character: str = "",
    position: int | None = None,
) -> Credit:
    """A new Người sáng tác typed on the work's page, then the credit. The person is
    NSFW when the work is, so a hidden work's author never shows on a normal page."""
    work = selectors.get_work(work_id, mode=mode)
    check_credit(kind=work.kind, role=role, character=character)
    person = create_person(
        mode=mode,
        now=now,
        names=[vault.NewName(name, NameLanguage.OTHER)],
        role=PersonRole.CREATOR,
        nsfw=work.nsfw,
    )
    return add_credit(
        work.pk, mode=mode, person_id=person.pk, role=role, character=character,
        position=position,
    )  # fmt: skip


@transaction.atomic
def update_credit(credit_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]) -> Credit:
    credit = selectors.get_credit(credit_id, mode=mode)
    if set(changes) - CREDIT_FIELDS:
        raise InvalidCredit
    # The position is a rank, compared with the one this mode sees: resending what is
    # shown writes nothing.
    rank = None
    if "position" in changes:
        rank = _rank(changes["position"])
        if rank == selectors.rank_of(credit.pk, mode=mode):
            rank = None
    role = changes.get("role", credit.role)
    character = changes.get("character", credit.character)
    work = selectors.get_work(credit.work_id, mode=mode)
    cleaned = check_credit(kind=work.kind, role=role, character=character)
    values: dict[str, Any] = {"role": role, "character": cleaned}
    changed = [key for key, value in values.items() if getattr(credit, key) != value]
    if not changed and rank is None:  # nothing to change: no write, no sync churn
        return credit
    for key in changed:
        setattr(credit, key, values[key])
    if changed:
        with _one_per_role():
            vault.save_record(credit, fields=changed)
    if rank is not None:
        _move(credit, rank, mode=mode)
    return credit


@transaction.atomic
def remove_credit(credit_id: UUID, *, mode: PrivacyMode) -> None:
    vault.delete_record(selectors.get_credit(credit_id, mode=mode))
