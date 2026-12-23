from datetime import UTC, datetime

from apps.collection.models import Collection
from apps.collection.services import create_collection
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode

T0 = datetime(2026, 12, 13, 8, 10, tzinfo=UTC)
PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


def make_collection(title: str = "Tuyển tập thử", *, description: str = "") -> Collection:
    return create_collection(
        mode=PUBLIC,
        now=T0,
        names=[NewName(title, NameLanguage.VI)],
        description=description,
    )
