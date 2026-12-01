"""The conflict queue in admin and the status: both versions side by side, in PRIVATE
mode only (docs/modules/sync.md → Slice 4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.fiction.tests.factories import T0, make_fiction
from apps.sync import selectors, services
from apps.sync.models import Conflict
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, item, record_now, with_rev
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


def _a_conflict(keys: FakeKeys, drive: Path) -> Conflict:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    base, rev = record["entry"]["rev"], new_id()
    record["entry"]["rating"] = 5
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=base, rev=rev,
                         record=with_rev(record, rev))])  # fmt: skip
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    services.apply_received(now=NOW)
    return Conflict.objects.get()


@pytest.mark.django_db
def test_conflicts_are_listed_in_private_mode_only(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    assert [c.id for c in selectors.list_conflicts(mode=PRIVATE)] == [conflict.id]
    assert not selectors.list_conflicts(mode=PUBLIC).exists()
    assert selectors.machine_status(mode=PRIVATE).open_conflicts == 1
    assert selectors.machine_status(mode=PUBLIC).open_conflicts == 0


@pytest.mark.django_db
def test_a_conflict_shows_both_versions_field_by_field(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    assert selectors.conflict_detail(conflict.id, mode=PUBLIC) is None
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    rating = next(r for r in detail.rows if r.field == "rating")
    assert (rating.here, rating.there, rating.differs) == ("2", "5", True)
    assert not next(r for r in detail.rows if r.field == "kind").differs


@pytest.mark.django_db
def test_admin_shows_the_queue_in_private_mode(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    client = make_owner_client()
    assert client.get("/admin/sync/conflict/").status_code == 302  # PUBLIC: to the PIN
    unlock(client)
    assert client.get("/admin/sync/conflict/").status_code == 200
    page = client.get(f"/admin/sync/conflict/{conflict.id}/change/").content.decode()
    assert "rating" in page
    assert SECRET not in page
    assert client.get("/admin/sync/conflict/add/").status_code == 403
    status = client.get("/admin/sync/machine/").content.decode()
    assert "xung đột đang chờ: 1" in status
