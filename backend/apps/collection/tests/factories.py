from datetime import UTC, datetime

from apps.collection.models import Collection, CollectionItem
from apps.collection.services import create_collection
from apps.vault.models import Entry, NameLanguage
from apps.vault.services import NewName, insert_record
from shared.privacy import PrivacyMode

T0 = datetime(2026, 12, 13, 8, 10, tzinfo=UTC)
PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


def make_collection(
    title: str = "Tuyển tập thử", *, description: str = "", nsfw: bool = False
) -> Collection:
    return create_collection(
        mode=PRIVATE if nsfw else PUBLIC,
        now=T0,
        names=[NewName(title, NameLanguage.VI)],
        description=description,
        nsfw=nsfw,
    )


def make_filled(
    rule: dict[str, object], title: str = "Bộ tự đầy", *, nsfw: bool = False
) -> Collection:
    """A collection that fills itself, made with the PIN entered: any tag may stand in it."""
    return create_collection(
        mode=PRIVATE, now=T0, names=[NewName(title, NameLanguage.VI)], nsfw=nsfw, rule=rule
    )


def leftover_item(
    collection: Collection, entry: Entry, *, position: int = 1, note: str = ""
) -> CollectionItem:
    """An item written past `add_item`: what two machines leave when one marks the entry
    while the other adds it to a collection of the other kind."""
    item = CollectionItem(collection=collection, entry=entry, position=position, note=note)
    insert_record(item)
    return item
