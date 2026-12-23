from datetime import UTC, datetime

from apps.knowledge.models import Note
from apps.knowledge.services import create_note
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode

T0 = datetime(2026, 12, 13, 7, 5, tzinfo=UTC)


def make_note(title: str = "Ghi chú thử", *, body: str = "", at: datetime = T0) -> Note:
    return create_note(
        mode=PrivacyMode.PUBLIC, now=at, names=[NewName(title, NameLanguage.VI)], body=body
    )
