"""Taking an old version back from a backup (docs/modules/sync.md → Taking an old version back
(S9b)): an ordinary edit in one transaction, with the record here now as the base and the owner's
chosen fields from the backup.

Only with the PIN: refuses any mode but PRIVATE before opening a transaction, and asks
`still_private()` first inside it. The NSFW mark never changes here, so no `mark_hooks` runs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import comparison, records
from apps.sync.comparison import WHY_NOT_TEXTS, WhyNot
from apps.sync.models import is_nsfw_entry
from apps.sync.services.open_backup import NeedsPin, OpenBackup
from apps.sync.services.resolve import (
    Side,
    WriteErrors,
    prepare_with_links,
    write_with_checks,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from shared.ids import new_id
from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.take_back")


class TakeBackError(Exception):
    """Taking an old version back was refused; nothing changed. `public_message` is fixed text."""

    public_message = "Chưa lấy lại được bản cũ này."


class PinEnded(TakeBackError):
    """The PIN ended before the write transaction ran."""

    public_message = "Nhập PIN để lấy lại bản cũ."


class RecordGone(TakeBackError):
    """The record is no longer on this machine (or not in this backup)."""

    public_message = "Mục này không còn trên máy này."


class TakeBackStale(TakeBackError):
    """The record changed since the page opened, or the posted choices do not match it."""

    public_message = "Mục này vừa thay đổi. Xem lại rồi bấm lại."


class TakeBackNotAllowed(TakeBackError):
    """One of the page's "No button, and why" rules refused the write."""

    def __init__(self, reason: WhyNot) -> None:
        super().__init__()
        self.reason = reason
        self.public_message = WHY_NOT_TEXTS[reason]


class NothingChosen(TakeBackError):
    public_message = "Mọi dòng đang chọn “Bây giờ” nên không có gì để lấy lại."


class TakeBackRuleRefused(TakeBackError):
    """A module's own rule refused the taken-back version; the text is that rule's."""

    def __init__(self, refused: vault_selectors.VaultError) -> None:
        super().__init__()
        self.public_message = f"Chưa lấy lại được: {refused.public_message}"


class TakeBackLinkDeleted(TakeBackError):
    public_message = (
        "Chưa lấy lại được: bản cũ cần một mục không còn trên máy này. "
        "Chọn “Bây giờ” ở dòng có “(đã mất)”."
    )


class TakeBackMissingLink(TakeBackError):
    public_message = (
        "Chưa lấy lại được: một mục mà bản cũ nhắc tới chưa về tới máy này. "
        "Đồng bộ rồi thử lại, hoặc chọn “Bây giờ” ở dòng có “(đã mất)”."
    )


class TakeBackClash(TakeBackError):
    public_message = (
        "Chưa lấy lại được: bản cũ trùng hoặc vướng một bản ghi đang có, ví dụ trùng tên hoặc "
        "trùng ID. Sửa bản ghi đó trước, hoặc chọn “Bây giờ” ở dòng đó."
    )


class TakeBackRefused(TakeBackError):
    public_message = "Chưa lấy lại được: bản cũ có dữ liệu mà app này không nhận."


_ERRORS = WriteErrors(
    refused=TakeBackRefused,
    missing_link=TakeBackMissingLink,
    deleted_link=TakeBackLinkDeleted,
    clash=TakeBackClash,
    rule=TakeBackRuleRefused,
)


@dataclass(frozen=True)
class SeenNow:
    """What the record's page showed of the record here now: its rev, its NSFW mark, and which
    links of the backup were already missing here."""

    rev: UUID
    nsfw: bool = False
    lost: frozenset[UUID] = frozenset()


@sensitive_variables()
def take_back(
    opened: OpenBackup,
    entity: str,
    entity_id: UUID,
    *,
    picks: Mapping[str, Side],
    seen: SeenNow,
    mode: PrivacyMode,
    still_private: Callable[[], bool],
    now: datetime,
) -> str:
    """Put the chosen fields of `opened` back into `(entity, entity_id)` here, out of the trash,
    with a new rev and one ordinary outbox change based on the rev that was here.

    Returns the record's model label (`"<app>.<model>"`; of an entry, its module's) for the view
    to find its own page.
    """
    if mode is not PrivacyMode.PRIVATE:
        raise NeedsPin
    with transaction.atomic():
        if not still_private():
            raise PinEnded
        if entity not in vault_selectors.RECORD_LABELS:
            raise RecordGone
        then = opened.records.get((entity, entity_id))
        current = records.current_record(entity, entity_id)
        if then is None or current is None:
            raise RecordGone
        now_rev = records.record_rev(current)
        if now_rev is None:
            raise RecordGone
        now_plain = comparison.plain_record(current)
        if seen != SeenNow(now_rev, is_nsfw_entry(now_plain), comparison.lost_links(then)):
            raise TakeBackStale
        choices = comparison.backup_choices(now_plain, then)
        reason, _ = comparison.take_back_check(
            entity,
            entity_id,
            then=then,
            now=now_plain,
            then_records=opened.records,
            choices=choices,
        )
        if reason is not None:
            raise TakeBackNotAllowed(reason)
        if picks.keys() != choices:
            raise TakeBackStale
        from_then = {choice for choice, side in picks.items() if side is Side.THERE}
        if not from_then and not comparison.in_trash(now_plain):
            raise NothingChosen
        mixed = comparison.with_fields_of(current, then, from_then)
        if "entry" in mixed:
            mixed["entry"]["deleted_at"] = None
            mixed["entry"]["updated_at"] = now
        else:
            if "deleted_at" in mixed["row"]:
                mixed["row"]["deleted_at"] = None
            # No edit moves a non-entry record's link to an entry today; guards a kind
            # that later can.
            if entity not in (
                vault_selectors.TAG_ENTITY,
                vault_selectors.TAG_GROUP_ENTITY,
            ) and comparison.linked_entry_hidden_then(
                then, comparison.plain_record(mixed), opened.records
            ):
                raise TakeBackNotAllowed(WhyNot.NSFW_LINK_THEN)
        prepared = prepare_with_links(entity, entity_id, now_rev, mixed, errors=_ERRORS)
        new_rev = new_id()
        write_with_checks(prepared, rev=new_rev, mode=mode, now=now, errors=_ERRORS)
        vault.record_change(entity, entity_id, base_rev=now_rev, rev=new_rev)
        logger.info("took back %s %s", entity, entity_id)
        return str(mixed["entry"]["kind"]) if "entry" in mixed else entity
