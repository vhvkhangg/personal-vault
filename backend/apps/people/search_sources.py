"""A person's own text for the search document (docs/modules/people.md → Reads): the
note and the relationship note. Names are searched by vault; a linked person's text is
never added (vault search sources contract)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.people.models import Account, Person

if TYPE_CHECKING:
    from apps.vault.models import Entry


def person_text(entry: Entry) -> Iterable[str]:
    row = Person.objects.filter(pk=entry.pk).values_list("relationship_note", "note").first()
    return () if row is None else tuple(text for text in row if text)


def account_text(entry: Entry) -> Iterable[str]:
    """Handle, platform id and note: the account's own text, never its person's."""
    row = Account.objects.filter(pk=entry.pk).values_list("handle", "external_id", "note").first()
    return () if row is None else tuple(text for text in row if text)
