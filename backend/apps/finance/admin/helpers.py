"""Small helpers shared across finance admin modules."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from django.contrib import messages
from django.http import HttpRequest, QueryDict

from apps.finance import budgets
from shared.privacy import request_mode


def single_value(mapping: QueryDict, key: str) -> str | None:
    """Return the value when a GET/POST field appears exactly once, else None."""
    values = mapping.getlist(key)
    return values[0] if len(values) == 1 else None


def notify_entries_budgets(request: HttpRequest, entry_ids: Sequence[UUID]) -> None:
    """Add budget warning/info messages once per category across one or more saved entries."""
    mode = request_mode(request)
    notices = dict.fromkeys(
        notice
        for entry_id in entry_ids
        for notice in budgets.entry_budget_notices(entry_id, mode=mode)
    )
    for notice in notices:
        if notice.is_over:
            messages.warning(request, notice.text)
        else:
            messages.info(request, notice.text)


def notify_entry_budgets(request: HttpRequest, entry_id: UUID) -> None:
    """Add the budget warning/info messages for a saved ledger entry."""
    notify_entries_budgets(request, (entry_id,))
