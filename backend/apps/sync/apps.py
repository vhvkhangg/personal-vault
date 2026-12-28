from uuid import UUID

from django.apps import AppConfig


def _was_received(entity: str, entity_id: UUID) -> bool:
    """Whether an incoming change of `(entity, entity_id)` was applied or held here."""
    from apps.sync.models import AppliedChange, Conflict

    return (
        AppliedChange.objects.filter(entity=entity, entity_id=entity_id).exists()
        or Conflict.objects.filter(entity=entity, entity_id=entity_id).exists()
    )


def _was_restored() -> bool:
    """Whether this machine was ever restored from a backup (`Machine.fresh_from > 0`),
    forgetting earlier writes and received changes the other machine may have passed."""
    from apps.sync.models import Machine

    return Machine.objects.filter(fresh_from__gt=0).exists()


class SyncConfig(AppConfig):
    name = "apps.sync"
    label = "sync"  # permanent (ADR-0001)
    verbose_name = "Đồng bộ"

    def ready(self) -> None:
        from apps.sync.hooks import register_together
        from apps.vault.received_records import register as register_received

        register_received(_was_received, restored=_was_restored)
        # `vault` may not import `sync`, so the stage range group is registered here.
        register_together(
            (
                "vault.workarc.first_group",
                "vault.workarc.first",
                "vault.workarc.last_group",
                "vault.workarc.last",
            ),
        )
