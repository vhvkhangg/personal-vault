from django.apps import AppConfig


class UsersConfig(AppConfig):
    name = "apps.users"
    label = "users"  # permanent (ADR-0001)
    verbose_name = "Users"
