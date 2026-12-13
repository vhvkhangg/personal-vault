from typing import Any

from django.apps import AppConfig


class UsersConfig(AppConfig):
    name = "apps.users"
    label = "users"  # permanent (ADR-0001)
    verbose_name = "Đăng nhập"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        user_logged_in.connect(_start_public, dispatch_uid="users.start_public_on_login")


def _start_public(sender: object, request: Any, **kwargs: Any) -> None:
    """Every login (admin or API) starts in PUBLIC mode. Wiring only: the rule is
    `services.lock`; Django's login() would otherwise keep an unlocked session."""
    from apps.users import services

    if request is not None:
        services.lock(request.session)
