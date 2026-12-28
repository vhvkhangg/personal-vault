from django.apps import AppConfig


class PeopleConfig(AppConfig):
    name = "apps.people"
    label = "people"  # permanent (ADR-0001)
    verbose_name = "Người"

    def ready(self) -> None:
        from apps.people.exports import ACCOUNT_EXPORTER, EXPORTER
        from apps.people.models import Account, Person
        from apps.people.search_sources import account_text, person_text
        from apps.people.sync_checks import check_edited_person
        from apps.portability.exporters import register as register_export
        from apps.sync.hooks import register_together
        from apps.vault.kinds import register as register_kind
        from apps.vault.record_checks import register_edit
        from apps.vault.search_sources import register as register_source

        register_kind(Person.entry_kind(), can_be_nsfw=True)
        register_source(Person.entry_kind(), person_text)
        register_export(EXPORTER)
        register_edit(Person, check_edited_person)
        register_kind(Account.entry_kind(), can_be_nsfw=True)
        register_source(Account.entry_kind(), account_text)
        register_export(ACCOUNT_EXPORTER)
        register_together(
            ("people.person.birth_year", "people.person.birth_month", "people.person.birth_day"),
            (
                "people.account.platform_id",
                "people.account.handle",
                "people.account.external_id",
                "people.account.url",
            ),
            ("people.credit.role", "people.credit.character"),
        )
