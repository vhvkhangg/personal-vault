from django.apps import AppConfig


class PortabilityConfig(AppConfig):
    name = "apps.portability"
    label = "portability"  # permanent (ADR-0001)
    verbose_name = "Xuất dữ liệu"
