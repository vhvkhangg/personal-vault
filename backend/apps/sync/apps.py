from django.apps import AppConfig


class SyncConfig(AppConfig):
    name = "apps.sync"
    label = "sync"  # permanent (ADR-0001)
    verbose_name = "Đồng bộ"

    def ready(self) -> None:
        from apps.sync.hooks import register_together

        # `vault` may not import `sync`, so the stage range group is registered here.
        register_together(
            (
                "vault.workarc.first_group",
                "vault.workarc.first",
                "vault.workarc.last_group",
                "vault.workarc.last",
            ),
        )
