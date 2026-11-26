"""The rules every work keeps, for fiction and film (docs/modules/vault.md → Phase 3).

Pattern: Template Method. A module's create or update service checks its own fields,
then calls `create_work` / `update_work`, which check the shared ones and write through
`create_entry` / `save_with_stamp`. So a module can add rules but never skip one.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import transaction

from apps.vault.models import (
    WORK_CREATORS_MAX_LENGTH,
    WORK_FIELD_ORDER,
    WORK_PROGRESS_MAX_LENGTH,
    WORK_YEAR_MAX,
    WORK_YEAR_MIN,
    Entry,
    NameLanguage,
    ProgressStatus,
    ReleaseStatus,
)
from apps.vault.selectors import EntryNotFound, ReferenceList, VaultError, entry_rows, get_reference
from apps.vault.services.core import (
    create_entry,
    ensure_still_visible,
    refuse_public_pin,
    save_with_stamp,
)
from apps.vault.services.names import add_name
from shared.privacy import PrivacyMode, Sensitivity


class InvalidWorkValue(VaultError, ValueError):
    """A work field is not valid (a name is required; year 1000 to 2100; progress up to 50
    and authors up to 300 characters; known statuses only; only the work's own fields)."""

    public_message = (
        "A work needs a name; year 1000-2100; progress up to 50 and authors up to 300"
        " characters; known statuses and fields only."
    )


@dataclass(frozen=True)
class NewName:
    text: str
    language: NameLanguage


@dataclass(frozen=True)
class WorkData:
    """The shared fields of a new work; ids for the reference rows."""

    country_id: UUID | None = None
    original_language_id: UUID | None = None
    year: int | None = None
    release_status: str | None = None
    status: str | None = None
    progress: str = ""
    creators_text: str = ""
    review: str = ""

    def as_changes(self) -> dict[str, object]:
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        values["country"] = values.pop("country_id")
        values["original_language"] = values.pop("original_language_id")
        return values


# Keys a change may use: the model field names (reference fields take ids).
WORK_FIELDS = frozenset(WORK_FIELD_ORDER)


def work_data(values: Mapping[str, Any]) -> WorkData:
    """A `WorkData` from a form's or a request's values keyed like `WORK_FIELDS` (other
    keys are ignored; "" and None both mean unset), so callers never list the fields."""
    return WorkData(
        country_id=values.get("country"),
        original_language_id=values.get("original_language"),
        year=values.get("year"),
        release_status=values.get("release_status") or None,
        status=values.get("status") or None,
        progress=values.get("progress") or "",
        creators_text=values.get("creators_text") or "",
        review=values.get("review") or "",
    )


def _refuse_reserved(keys: Collection[str]) -> None:
    """A module's own fields may not be a shared work field or an `Entry` field: its
    unchecked value would replace the checked one (or skip the sensitivity rules)."""
    reserved = {name for f in Entry._meta.concrete_fields for name in (f.name, f.attname)}
    reserved |= WORK_FIELDS | {"country_id", "original_language_id"}
    taken = set(keys) & reserved
    if taken:
        raise TypeError(f"module fields may not reuse shared fields: {sorted(taken)}")


def _text(value: object, *, max_length: int | None) -> str:
    if not isinstance(value, str):
        raise InvalidWorkValue
    cleaned = unicodedata.normalize("NFC", value).strip()
    if max_length is not None and len(cleaned) > max_length:
        raise InvalidWorkValue
    return cleaned


def _choice(value: object, choices: type[ReleaseStatus] | type[ProgressStatus]) -> str:
    if value in (None, ""):
        return ""
    if value not in choices.values:
        raise InvalidWorkValue
    return str(value)


def _work_values(changes: Mapping[str, object], *, mode: PrivacyMode) -> dict[str, Any]:
    """The checked model values for the shared fields in `changes`."""
    values: dict[str, Any] = {}
    for key, value in changes.items():
        if key in ("country", "original_language"):
            kind = ReferenceList.COUNTRY if key == "country" else ReferenceList.LANGUAGE
            values[key] = None if value is None else get_reference(kind, value, mode=mode)  # type: ignore[arg-type]
        elif key == "year":
            if value is not None and (
                type(value) is not int or not WORK_YEAR_MIN <= value <= WORK_YEAR_MAX
            ):
                raise InvalidWorkValue
            values[key] = value
        elif key == "release_status":
            values[key] = _choice(value, ReleaseStatus)
        elif key == "status":
            values[key] = _choice(value, ProgressStatus)
        elif key == "progress":
            values[key] = _text(value, max_length=WORK_PROGRESS_MAX_LENGTH)
        elif key == "creators_text":
            values[key] = _text(value, max_length=WORK_CREATORS_MAX_LENGTH)
        elif key == "review":
            values[key] = _text(value, max_length=None)
        else:
            raise InvalidWorkValue
    return values


@transaction.atomic
def create_work[M: Entry](
    model: type[M],
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[NewName],
    work: WorkData,
    nsfw: bool = False,
    sensitivity_override: Sensitivity | None = None,
    **own: object,
) -> M:
    """Insert a work: shared fields checked, names added (the first is primary), indexed.

    `own` are the module's fields, already checked by the module. In PUBLIC mode a work
    that would be PRIVATE (NSFW, an override, a PRIVATE kind) is refused: PUBLIC mode
    never handles a PRIVATE record.
    """
    _refuse_reserved(own)
    if not names:
        raise InvalidWorkValue
    refuse_public_pin(mode=mode, current=None, new=sensitivity_override)
    values = _work_values(work.as_changes(), mode=mode)
    entry = create_entry(
        model, now=now, nsfw=nsfw, sensitivity_override=sensitivity_override, **values, **own
    )
    ensure_still_visible(entry.pk, mode=mode)
    for position, name in enumerate(names):
        add_name(
            entry.pk,
            mode=mode,
            text=name.text,
            language=name.language,
            primary=position == 0,
            now=now,
        )
    return entry_rows(model.objects.filter(pk=entry.pk), mode=mode).get()


@transaction.atomic
def update_work[M: Entry](
    model: type[M],
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    changes: Mapping[str, object],
    own_fields: Collection[str],
) -> M:
    """Change shared and module fields of a visible, live work; hidden, trashed and
    missing ids look alike. `own_fields` are the module's keys, already checked by it;
    any other key is refused (sensitivity has its own service, `set_sensitivity`)."""
    _refuse_reserved(own_fields)
    entry = entry_rows(model.objects.filter(pk=entry_id), mode=mode).first()
    if entry is None:
        raise EntryNotFound
    unknown = set(changes) - WORK_FIELDS - set(own_fields)
    if unknown:
        raise InvalidWorkValue
    values = _work_values({k: v for k, v in changes.items() if k in WORK_FIELDS}, mode=mode)
    values.update({k: v for k, v in changes.items() if k in own_fields})
    if not values:  # nothing to change: no write, no sync churn
        return entry
    for key, value in values.items():
        setattr(entry, key, value)
    save_with_stamp(entry, now=now, fields=list(values))
    ensure_still_visible(entry.pk, mode=mode)
    return entry
