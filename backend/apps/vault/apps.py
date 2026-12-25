from django.apps import AppConfig


class VaultConfig(AppConfig):
    name = "apps.vault"
    label = "vault"  # permanent (ADR-0001)
    verbose_name = "Dữ liệu chung"

    def ready(self) -> None:
        from apps.vault.models import Entry, TagGroup
        from apps.vault.record_checks import register_edit
        from apps.vault.sync_checks import check_edited_entry, check_edited_group

        register_edit(Entry, check_edited_entry)
        register_edit(TagGroup, check_edited_group)
