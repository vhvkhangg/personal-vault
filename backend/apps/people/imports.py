"""Resolve and write the credits supplied by the work importers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.people import selectors, services
from apps.people.models import CHARACTER_MAX_LENGTH, CREDIT_ROLES, CreditRole, Person
from apps.portability.importers import ImportContext, RowError
from apps.portability.parse import Cell, match_label, split_credit, split_several
from apps.portability.work_columns import name_error, valid_name
from apps.vault.selectors import find_live_entries
from shared.privacy import PrivacyMode
from shared.text import normalize_name


@dataclass(frozen=True)
class CreditValue:
    name: str
    role: str
    character: str


def check_credits(
    cells: Mapping[str, Cell],
    columns: Mapping[str, str | None],
    *,
    kind: str,
    mode: PrivacyMode,
    context: ImportContext,
    errors: list[RowError],
) -> list[CreditValue]:
    labels = {role.value: selectors.ROLE_LABELS[role] for role in CREDIT_ROLES[kind]}
    credits: list[CreditValue] = []
    seen: set[tuple[str | UUID, str]] = set()
    for column, default in columns.items():
        for text in split_several(cells.get(column), ";"):
            name, inside = split_credit(text)
            role, character = _credit_role(default, inside, labels)
            if role is None:
                allowed = ", ".join(labels.values())
                if default is None and not inside:
                    message = (
                        f"{column}: ghi vai trò trong ngoặc, ví dụ “Đỗ An (Biên kịch)”; "
                        f"dùng: {allowed}."
                    )
                else:
                    message = (
                        f"{column}: vai trò “{inside or ''}” không dùng ở đây; dùng: {allowed}."
                    )
                errors.append(RowError(column, message))
                continue
            error = _credit_error(column, name, role, character, kind=kind)
            if error is not None:
                errors.append(error)
                continue
            key = normalize_name(name)
            if key not in context.people:
                matches = find_live_entries(name, kind=Person.entry_kind(), mode=mode)
                if len(matches) > 1:
                    errors.append(
                        RowError(
                            column,
                            f"{column}: có {len(matches)} người tên “{name}”. "
                            "Bỏ tên này khỏi file rồi gắn người sau khi nhập.",
                        )
                    )
                    continue
                context.people[key] = matches[0].pk if matches else None
            identity = (context.people[key] or key, role)
            if identity in seen:
                errors.append(
                    RowError(column, f"{column}: {services.DuplicateCredit.public_message}")
                )
                continue
            seen.add(identity)
            credits.append(CreditValue(name, role, character))
    return credits


def _credit_role(
    default: str | None, inside: str | None, labels: Mapping[str, str]
) -> tuple[str | None, str]:
    if inside is None:
        return default, ""
    match = re.fullmatch(r"vai\s+(.+)", inside, flags=re.IGNORECASE)
    if default == CreditRole.ACTOR and match:
        return default, match[1].strip()
    return match_label(inside, labels), ""


def _credit_error(
    column: str,
    name: str,
    role: str,
    character: str,
    *,
    kind: str,
) -> RowError | None:
    if not valid_name(name):
        return name_error(column)
    if len(character) > CHARACTER_MAX_LENGTH:
        return RowError(column, f"{column}: tên vai tối đa {CHARACTER_MAX_LENGTH} ký tự.")
    try:
        services.check_credit(kind=kind, role=role, character=character)
    except services.InvalidCredit as error:
        return RowError(column, f"{column}: {error.public_message}")
    return None


def write_credits(
    entry_id: UUID,
    credits: Sequence[CreditValue],
    *,
    mode: PrivacyMode,
    now: datetime,
    context: ImportContext,
) -> None:
    for value in credits:
        key = normalize_name(value.name)
        person_id = context.people[key]
        if person_id is None:
            credit = services.credit_new_person(
                entry_id,
                mode=mode,
                now=now,
                name=value.name,
                role=value.role,
                character=value.character,
            )
            context.people[key] = credit.person_id
        else:
            services.add_credit(
                entry_id,
                mode=mode,
                person_id=person_id,
                role=value.role,
                character=value.character,
            )
