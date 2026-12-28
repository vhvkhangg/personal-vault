"""People in the markdown export (docs/modules/people.md → Export). Rows come from this
app's selectors with the mode the export chose."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from functools import partial

from apps.people import selectors
from apps.people.models import FollowStatus, Gender, Person, PersonRole
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode

COLUMNS = (
    "Tên", "Tên khác", "Loại", "Quan hệ với tôi", "Giới tính", "Sinh nhật", "Quốc gia",
    "Chiều cao (cm)", "Cân nặng (kg)", "Tag", "Điểm", "Yêu thích", "Ghi chú",
)  # fmt: skip


def _relationship(person: Person) -> str:
    """ "Bạn bè, Đồng nghiệp · bạn đại học · không còn liên lạc"; empty for "Chính tôi"."""
    if person.role == PersonRole.ME:
        return ""
    parts = (
        selectors.relationship_text(person),
        person.relationship_note,
        "không còn liên lạc" if person.lost_contact else "",
    )
    return " · ".join(part for part in parts if part)


def _number(value: int | None) -> str:
    return "" if value is None else str(value)


def _birthday(person: Person) -> str:
    """ "14/2", "14/2/1995", or the year alone; empty when unknown."""
    if person.birth_month is None or person.birth_day is None:
        return _number(person.birth_year)
    day = f"{person.birth_day}/{person.birth_month}"
    return day if person.birth_year is None else f"{day}/{person.birth_year}"


def people_rows(*, mode: PrivacyMode, only_nsfw: bool = False) -> Iterator[ExportRow]:
    people = selectors.list_people(mode=mode, only_nsfw=only_nsfw).select_related("country")
    other_names = vault.other_names_by_entry(people, mode=mode)
    tags = vault.tags_by_entry(people, mode=mode)
    for person in people:
        yield ExportRow(
            cells=(
                getattr(person, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(person.pk, [])),
                dict(PersonRole.choices).get(person.role, person.role),
                _relationship(person),
                dict(Gender.choices).get(person.gender, person.gender),
                _birthday(person),
                person.country.name_vi if person.country else "",
                _number(person.height_cm),
                _number(person.weight_kg),
                ", ".join(tags.get(person.pk, [])),
                _number(person.rating),
                "★" if person.favorite else "",
                person.note,
            ),
        )


EXPORTER = Exporter(
    module="people",
    title="Người",
    columns=COLUMNS,
    rows=people_rows,
    nsfw_rows=partial(people_rows, only_nsfw=True),
)


ACCOUNT_COLUMNS = (
    "Tên", "Tên khác", "Nền tảng", "Handle", "ID", "Link", "Người", "Quyết định", "Ngày",
    "Lý do", "Tag", "Điểm", "Yêu thích", "Ghi chú",
)  # fmt: skip


def _day(value: object) -> str:
    """ "1/5/2026", or empty."""
    if not isinstance(value, date):
        return ""
    return f"{value.day}/{value.month}/{value.year}"


def account_rows(*, mode: PrivacyMode, only_nsfw: bool = False) -> Iterator[ExportRow]:
    accounts = selectors.list_accounts(mode=mode, only_nsfw=only_nsfw)
    other_names = vault.other_names_by_entry(accounts, mode=mode)
    tags = vault.tags_by_entry(accounts, mode=mode)
    for account in accounts:
        yield ExportRow(
            cells=(
                getattr(account, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(account.pk, [])),
                account.platform.name,
                account.handle,
                account.external_id or "",
                account.url,
                # The person only when visible in this mode (both-ends rule, selectors).
                getattr(account, selectors.ACCOUNT_PERSON_NAME, None) or "",
                # The current (newest) follow decision, annotated by the selector.
                dict(FollowStatus.choices).get(
                    getattr(account, selectors.ACCOUNT_STATUS, None) or "", ""
                ),
                _day(getattr(account, selectors.ACCOUNT_DECIDED_ON, None)),
                getattr(account, selectors.ACCOUNT_REASON, None) or "",
                ", ".join(tags.get(account.pk, [])),
                _number(account.rating),
                "★" if account.favorite else "",
                account.note,
            ),
        )


ACCOUNT_EXPORTER = Exporter(
    module="accounts",
    title="Tài khoản",
    columns=ACCOUNT_COLUMNS,
    rows=account_rows,
    nsfw_rows=partial(account_rows, only_nsfw=True),
)
