from django.apps import AppConfig


class AssistantConfig(AppConfig):
    name = "apps.assistant"
    verbose_name = "Trợ lý"

    def ready(self) -> None:
        from apps.assistant.indexing import index_source
        from apps.reader.scan_hooks import register

        register(index_source)
