"""Rows that link entries (relationships, credits): shown only when every end is
visible and live (docs/privacy.md → Derived data)."""

from datetime import UTC, datetime

import pytest

from apps.vault import services
from apps.vault.models import EntryName
from apps.vault.selectors import visible_links
from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.privacy import PrivacyMode

NOW = datetime(2026, 6, 1, tzinfo=UTC)


@pytest.mark.django_db
def test_a_link_needs_every_end_visible_and_live() -> None:
    # EntryName stands in for a link row with one end: the rule is the same per end.
    shown, hidden, trashed = (make_entry(kind=k) for k in (PUBLIC_KIND, PRIVATE_KIND, PUBLIC_KIND))
    services.trash_entry(trashed.pk, mode=PrivacyMode.PRIVATE, now=NOW)
    for entry in (shown, hidden, trashed):
        EntryName.objects.create(entry=entry, text="x", normalized=f"x{entry.pk}", language="vi")
    names = EntryName.objects.all()
    public = visible_links(names, mode=PrivacyMode.PUBLIC, ends=("entry",))
    private = visible_links(names, mode=PrivacyMode.PRIVATE, ends=("entry",))
    assert {n.entry_id for n in public} == {shown.pk}
    assert {n.entry_id for n in private} == {shown.pk, hidden.pk}


def test_a_link_rule_needs_at_least_one_end() -> None:
    with pytest.raises(ValueError, match="end"):
        visible_links(EntryName.objects.none(), mode=PrivacyMode.PUBLIC, ends=())
