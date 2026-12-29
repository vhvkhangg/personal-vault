"""Read-only boxes a module adds to the edit page of every entry (Pattern: Registry).

`admin_kit.EntryAdminMixin` asks every box each time it shows a saved entry, with the mode of
the page. A box answers safe HTML made with `format_html` (plain text is escaped), or None to
stay off that entry's page.
"""

from collections.abc import Callable
from dataclasses import dataclass

from apps.vault.models import Entry
from shared.privacy import PrivacyMode

type Read = Callable[[Entry, PrivacyMode], str | None]


@dataclass(frozen=True)
class EntryBox:
    title: str
    read: Read


_boxes: list[EntryBox] = []


def register(title: str, read: Read) -> None:
    box = EntryBox(title, read)
    if box not in _boxes:  # AppConfig.ready() can run twice
        _boxes.append(box)


def boxes() -> tuple[EntryBox, ...]:
    return tuple(_boxes)
