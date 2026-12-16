from django.apps import AppConfig


class AssistantConfig(AppConfig):
    name = "apps.assistant"
    verbose_name = "Trợ lý"

    def ready(self) -> None:
        from apps.assistant.indexing import index_entry_chunks, index_source
        from apps.reader.scan_hooks import register
        from apps.vault.index_hooks import register as register_entry

        register(index_source)
        register_entry(index_entry_chunks)
