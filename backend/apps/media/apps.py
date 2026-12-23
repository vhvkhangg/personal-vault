from django.apps import AppConfig


class MediaConfig(AppConfig):
    name = "apps.media"
    label = "media"
    verbose_name = "Ảnh"

    def ready(self) -> None:
        from apps.media.selectors import page_notes
        from apps.media.services import keep_keys, keep_old_keys, keep_pictures
        from apps.sync.hooks import register as register_hooks

        register_hooks(
            self.label,
            before_backup=keep_keys,
            before_install=keep_old_keys,
            after_sync=keep_pictures,
            notes=page_notes,
        )
