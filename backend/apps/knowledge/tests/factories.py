from datetime import UTC, datetime

from apps.knowledge.models import Note
from apps.knowledge.services import create_note
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 12, 13, 7, 5, tzinfo=UTC)


def make_note(
    title: str = "Ghi chú thử",
    *,
    body: str = "",
    at: datetime = T0,
    nsfw: bool = False,
    override: Sensitivity | None = None,
) -> Note:
    return create_note(
        mode=PrivacyMode.PRIVATE,
        now=at,
        names=[NewName(title, NameLanguage.VI)],
        body=body,
        nsfw=nsfw,
        sensitivity_override=override,
    )
