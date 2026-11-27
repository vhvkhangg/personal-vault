from django.apps import AppConfig
from django.db.models import Q


class PeopleConfig(AppConfig):
    name = "apps.people"
    label = "people"  # permanent (ADR-0001)
    verbose_name = "Người"

    def ready(self) -> None:
        from apps.people.exports import ACCOUNT_EXPORTER, EXPORTER
        from apps.people.models import PINNABLE_ROLES, PUBLIC_ROLES, Account, Person
        from apps.people.search_sources import account_text, person_text
        from apps.portability.exporters import register as register_export
        from apps.vault.kinds import register as register_kind
        from apps.vault.search_sources import register as register_source

        # brief §6.1: creators and public figures PUBLIC, acquaintances and "Chính tôi"
        # PRIVATE; "Chính tôi" may never be pinned PUBLIC (owner, 2026-11-27).
        register_kind(
            Person.entry_kind(),
            public_by_default=Q(person__role__in=[str(r) for r in PUBLIC_ROLES]),
            public_pin_allowed=Q(person__role__in=[str(r) for r in PINNABLE_ROLES]),
        )
        register_source(Person.entry_kind(), person_text)
        register_export(EXPORTER)
        # Công khai unless the owner makes it Cá nhân (override or NSFW; owner, 2026-11-27).
        register_kind(Account.entry_kind(), public_by_default=True)
        register_source(Account.entry_kind(), account_text)
        register_export(ACCOUNT_EXPORTER)
