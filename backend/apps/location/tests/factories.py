from datetime import UTC, datetime

from apps.location import selectors, services
from apps.location.models import Place
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 12, 14, 9, 20, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def country_id(code: str) -> str:
    return str(
        next(country.pk for country in selectors.countries(mode=PUBLIC) if country.code == code)
    )


def make_place(
    name: str = "Phở Gió",
    *,
    now: datetime = T0,
    mode: PrivacyMode = PRIVATE,
    nsfw: bool = False,
    sensitivity_override: Sensitivity | None = None,
    **fields: object,
) -> Place:
    return services.create_place(
        mode=mode,
        now=now,
        names=[vault.NewName(name, NameLanguage.VI)],
        fields=fields,
        nsfw=nsfw,
        sensitivity_override=sensitivity_override,
    )
