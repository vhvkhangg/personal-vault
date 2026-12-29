import pytest

from apps.vault import entry_boxes
from apps.vault.entry_boxes import EntryBox
from apps.vault.models import Entry
from shared.privacy import PrivacyMode


def _first(entry: Entry, mode: PrivacyMode) -> str | None:
    return "một"


def _second(entry: Entry, mode: PrivacyMode) -> str | None:
    return None


def test_boxes_keep_their_order_and_registering_again_adds_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(entry_boxes, "_boxes", [])
    for title, read in (("Hộp một", _first), ("Hộp hai", _second), ("Hộp một", _first)):
        entry_boxes.register(title, read)
    assert entry_boxes.boxes() == (EntryBox("Hộp một", _first), EntryBox("Hộp hai", _second))
