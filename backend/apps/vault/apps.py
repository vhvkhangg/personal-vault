from django.apps import AppConfig


class VaultConfig(AppConfig):
    name = "apps.vault"
    label = "vault"  # permanent (ADR-0001)
    verbose_name = "Dữ liệu chung"
