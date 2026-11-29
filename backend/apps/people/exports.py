"""People in the markdown export (docs/modules/people.md → Export). Rows come from this
app's selectors with the mode the export chose; relationships are not exported."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date

from apps.people import selectors
from apps.people.models import FollowStatus, Gender, Person, PersonRole
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode, Sensitivity

COLUMNS = (
    "Tên", "Tên khác", "Loại", "Giới tính", "Sinh nhật", "Quốc gia", "Chiều cao (cm)",
    "Cân nặng (kg)", "Tag", "Điểm", "Yêu thích", "Ghi chú",
)  # fmt: skip


def _number(value: int | None) -> str:
    return "" if value is None else str(value)


def _birthday(person: Person) -> str:
    """ "14/2", "14/2/1995", or the year alone; empty when unknown."""
    if person.birth_month is None or person.birth_day is None:
        return _number(person.birth_year)
    day = f"{person.birth_day}/{person.birth_month}"
    return day if person.birth_year is None else f"{day}/{person.birth_year}"


def people_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    people = selectors.list_people(mode=mode).select_related("country")
    other_names = vault.other_names_by_entry(people, mode=mode)
    tags = vault.tags_by_entry(people, mode=mode)
    for person in people:
        yield ExportRow(
            cells=(
                getattr(person, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(person.pk, [])),
                dict(PersonRole.choices).get(person.role, person.role),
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
            private=vault.annotated_sensitivity(person) is not Sensitivity.PUBLIC,
        )


EXPORTER = Exporter(module="people", title="Người", columns=COLUMNS, rows=people_rows)


ACCOUNT_COLUMNS = (
    "Tên", "Tên khác", "Nền tảng", "Handle", "ID", "Link", "Người", "Quyết định", "Ngày",
    "Lý do", "Tag", "Điểm", "Yêu thích", "Ghi chú",
)  # fmt: skip


def _day(value: object) -> str:
    """ "1/5/2026", or empty."""
    if not isinstance(value, date):
        return ""
    return f"{value.day}/{value.month}/{value.year}"


def account_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    accounts = selectors.list_accounts(mode=mode)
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
            # Its own sensitivity, or its person's when the row names a non-PUBLIC person.
            private=vault.annotated_sensitivity(account) is not Sensitivity.PUBLIC
            or (
                getattr(account, selectors.ACCOUNT_PERSON, None) is not None
                and not getattr(account, selectors.ACCOUNT_PERSON_PUBLIC, False)
            ),
        )


ACCOUNT_EXPORTER = Exporter(
    module="accounts", title="Tài khoản", columns=ACCOUNT_COLUMNS, rows=account_rows
)
