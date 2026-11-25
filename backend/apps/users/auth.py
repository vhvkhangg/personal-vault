"""Authentication backend that applies the login limit to every login path.

Pattern: Adapter — wraps Django's `ModelBackend` so Django admin and the API, which both
call `authenticate()`, go through `services` in one place.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth.backends import ModelBackend
from django.http import HttpRequest

from apps.users import services
from apps.users.models import User
from shared.clock import Clock, SystemClock

clock: Clock = SystemClock()


class ThrottledModelBackend(ModelBackend):
    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: Any,
    ) -> User | None:
        now = clock.now()
        try:
            services.check_not_locked(now=now)
        except services.LoginLocked:
            # A plain failure: callers must not be able to tell a lock from a typo.
            return None
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is None:
            services.record_failed_login(now=now)
        else:
            services.record_successful_login()
        return user
