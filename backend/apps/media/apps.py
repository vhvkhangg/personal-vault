import logging

from django.apps import AppConfig

logger = logging.getLogger("media.apps")


def _after_sync() -> None:
    from apps.media import services

    for step in (services.delete_files_of_deleted, services.keep_pictures):
        try:
            step()
        except Exception as error:
            # The original message may hold local paths or private data.
            logger.error("%s failed after a sync (%s)", step.__name__, type(error).__name__)


class MediaConfig(AppConfig):
    name = "apps.media"
    label = "media"
    verbose_name = "Ảnh"

    def ready(self) -> None:
        from apps.media.admin_trash import MediaTrashKind
        from apps.media.selectors import page_notes
        from apps.sync.hooks import register as register_hooks
        from apps.sync.hooks import register_together
        from apps.vault.trash_kinds import register as register_trash_kind

        register_hooks(self.label, after_sync=_after_sync, notes=page_notes)
        register_together(("media.media.is_primary", "media.media.deleted_at"))
        register_trash_kind(MediaTrashKind())
