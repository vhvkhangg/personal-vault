from django.apps import AppConfig


class MediaConfig(AppConfig):
    name = "apps.media"
    label = "media"
    verbose_name = "Ảnh"

    def ready(self) -> None:
        from apps.media.selectors import page_notes
        from apps.media.services import keep_pictures
        from apps.sync.hooks import register as register_hooks

        register_hooks(self.label, after_sync=keep_pictures, notes=page_notes)
