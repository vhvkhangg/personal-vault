from django.apps import AppConfig


class SyncConfig(AppConfig):
    name = "apps.sync"
    label = "sync"  # permanent (ADR-0001)
    verbose_name = "Đồng bộ"
