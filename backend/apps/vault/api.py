"""Read-only entries API (docs/modules/vault.md → Slice 3). Writes come with Phase 3."""

from __future__ import annotations

from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import LimitOffsetPagination, paginate

from apps.vault import selectors
from apps.vault.models import Entry
from apps.vault.schemas import EntryOut
from shared.privacy import request_mode

router = Router(tags=["entries"])


@router.get("", response=list[EntryOut], summary="Entries visible in the current mode")
@paginate(LimitOffsetPagination)
def list_entries(request: HttpRequest) -> QuerySet[Entry]:
    return selectors.list_entries(mode=request_mode(request))


@router.get("/{entry_id}", response=EntryOut, summary="One entry")
def get_entry(request: HttpRequest, entry_id: UUID) -> Entry:
    try:
        return selectors.get_entry(entry_id, mode=request_mode(request))
    except selectors.EntryNotFound:
        # Same answer for a hidden entry and a missing one.
        raise HttpError(404, "Not found.") from None
