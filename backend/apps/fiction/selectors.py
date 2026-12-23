"""Reads for stories (docs/modules/fiction.md → Reads). Every one goes through
`vault.selectors.entry_rows`, which applies the visibility filter."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from django.db.models import QuerySet

from apps.fiction.models import Fiction
from apps.people import selectors as people
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode


def list_fiction(
    *,
    mode: PrivacyMode,
    status: str | None = None,
    format: str | None = None,
    country_id: UUID | None = None,
    person_id: UUID | None = None,
    tag_ids: Sequence[UUID] = (),
    only_nsfw: bool = False,
) -> QuerySet[Fiction]:
    """Visible live stories, newest first, narrowed by the filters that are given."""
    stories = Fiction.objects.order_by("-created_at", "-id")
    if status is not None:
        stories = stories.filter(status=status)
    if format is not None:
        stories = stories.filter(format=format)
    if country_id is not None:
        stories = stories.filter(country_id=country_id)
    if person_id is not None:  # through the credits this mode sees
        stories = stories.filter(pk__in=people.credited_work_ids(person_id, mode=mode))
    return vault.entry_rows(stories, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)


def get_fiction(entry_id: UUID, *, mode: PrivacyMode) -> Fiction:
    story = vault.entry_rows(Fiction.objects.filter(pk=entry_id), mode=mode).first()
    if story is None:
        raise vault.EntryNotFound
    return story
