"""A whole database travels: every synced row of a populated database, sealed in a
bundle and applied to a database that does not have them, comes back the same
(docs/modules/sync.md → Slice 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps
from django.db.models import ProtectedError

from apps.sync import records, services
from apps.sync.models import Conflict
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, populate
from apps.vault import internal
from apps.vault import selectors as vault_selectors
from apps.vault.models import ENTRY_ENTITY, Entry
from shared.privacy import PrivacyMode


def _snapshot() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        m._meta.label_lower: {
            str(row[m._meta.pk.attname]): row
            for row in m._base_manager.values(*sorted(internal.columns(m)))
        }
        for m in internal.synced_models()
    }


def _empty_of(items: list[dict[str, Any]]) -> None:
    """This database as the other machine's would be before it receives them: new records
    gone, edited seeded rows back at their base rev."""
    Entry.objects.filter(pk__in=[i["id"] for i in items if i["entity"] == ENTRY_ENTITY]).delete()
    left = [i for i in items if i["entity"] != ENTRY_ENTITY]
    for i in [i for i in left if i["base_rev"] is not None]:
        model = django_apps.get_model(i["entity"])
        model._base_manager.filter(pk=i["id"]).update(rev=UUID(i["base_rev"]))
    new = [i for i in left if i["base_rev"] is None]
    while new:  # a row others point at goes after them
        kept = []
        for i in new:
            try:
                django_apps.get_model(i["entity"])._base_manager.filter(pk=i["id"]).delete()
            except ProtectedError:
                kept.append(i)
        assert len(kept) < len(new)
        new = kept


@pytest.mark.django_db
def test_a_populated_database_comes_back_whole(
    keys: FakeKeys, drive: Path, real_cipher: None
) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    populate()
    _, items = records.unsent_items()
    items = [dict(i, id=str(i["id"])) for i in items]
    before = _snapshot()
    _empty_of(items)
    assert _snapshot() != before
    deliver(drive, items)
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()
    assert _snapshot() == before
    found = vault_selectors.search_global("CANARY-PRIVATE", mode=PrivacyMode.PRIVATE, tag_ids=())
    assert found.groups  # the search index was rebuilt for what arrived
    hidden = vault_selectors.search_global("CANARY-PRIVATE", mode=PrivacyMode.PUBLIC, tag_ids=())
    assert not hidden.groups
    # The name index too: a similar name finds the applied entry (PRIVATE: a bare flag
    # in PUBLIC mode, the match in PRIVATE mode).
    similar = vault_selectors.find_duplicates("Truyện CANARY", mode=PrivacyMode.PRIVATE, kind=None)
    assert similar.similar
    flagged = vault_selectors.find_duplicates("Truyện CANARY", mode=PrivacyMode.PUBLIC, kind=None)
    assert not flagged.similar
    assert flagged.private_similar
