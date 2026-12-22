from django.apps import AppConfig


class MediaConfig(AppConfig):
    name = "apps.media"
    label = "media"
    verbose_name = "Ảnh"

    def ready(self) -> None:
        from apps.media.models import Media
        from apps.media.record_hides import hide_here, is_private, mark_row_private
        from apps.media.selectors import page_notes
        from apps.media.services import keep_keys, keep_pictures
        from apps.sync.hooks import register as register_hooks
        from apps.vault.record_hides import register

        register(
            Media._meta.label_lower,
            is_private=is_private,
            mark_row_private=mark_row_private,
            hide_here=hide_here,
        )
        register_hooks(
            self.label, before_backup=keep_keys, after_sync=keep_pictures, notes=page_notes
        )
