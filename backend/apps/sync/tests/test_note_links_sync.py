"""Links between notes on two machines: each works its own rows out of the text it receives
(docs/modules/small-gaps.md → 2. Notes → Links)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.knowledge import selectors, services
from apps.knowledge.models import NoteLink
from apps.knowledge.tests.factories import make_note
from apps.sync.models import Conflict
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines
from apps.vault import services as vault
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def machines(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> TwoMachines:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    return TwoMachines(settings.DATA_DIR)


def test_received_notes_have_their_links_and_a_received_rename_keeps_them(
    machines: TwoMachines,
) -> None:
    beans = make_note("Chọn hạt cà phê")
    brew = make_note("Pha cà phê phin", body="[[Chọn hạt cà phê]]")
    machines.sync_both()

    # On the laptop, which received both: the link is there, so a new title keeps the old one.
    assert machines.playing == "laptop"
    assert [found.id for found in selectors.outgoing(brew, mode=PUBLIC)] == [beans.pk]
    vault.rename_entry(beans.pk, mode=PUBLIC, now=NOW, text="Chọn hạt")
    machines.sync_both()

    assert machines.playing == "desktop"
    [found] = selectors.outgoing(brew, mode=PUBLIC)
    assert (found.id, found.title) == (beans.pk, "Chọn hạt")
    assert [source.id for source in selectors.backlinks(beans, mode=PUBLIC)] == [brew.pk]

    services.update_note(brew.pk, mode=PUBLIC, now=NOW, changes={"body": "[[Phin]]"})
    machines.sync_both()
    assert machines.playing == "laptop"
    assert list(NoteLink.objects.values_list("target", flat=True)) == ["phin"]
    assert not Conflict.objects.exists()
