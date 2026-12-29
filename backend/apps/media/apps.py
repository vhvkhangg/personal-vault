from django.apps import AppConfig


class MediaConfig(AppConfig):
    name = "apps.media"
    label = "media"
    verbose_name = "Ảnh"

    def ready(self) -> None:
        from apps.media.admin_trash import MediaTrashKind
        from apps.media.selectors import page_notes
        from apps.media.services import keep_pictures
        from apps.sync.hooks import register as register_hooks
        from apps.sync.hooks import register_together
        from apps.vault.trash_kinds import register as register_trash_kind

        register_hooks(self.label, after_sync=keep_pictures, notes=page_notes)
        register_together(("media.media.is_primary", "media.media.deleted_at"))
        register_trash_kind(MediaTrashKind())
