from functools import partial

from django.apps import AppConfig


class SyncConfig(AppConfig):
    name = "apps.sync"
    label = "sync"  # permanent (ADR-0001)
    verbose_name = "Đồng bộ"

    def ready(self) -> None:
        from apps.sync.selectors import pending_record_hide
        from apps.vault.hide_guards import register
        from shared.privacy import PrivacyMode

        register(self.label, partial(pending_record_hide, mode=PrivacyMode.PRIVATE))
