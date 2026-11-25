"""Authentication backend that applies the login limit to every login path.

Pattern: Adapter — wraps Django's `ModelBackend` so Django admin and the API, which both
call `authenticate()`, go through `services` in one place.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from asgiref.sync import sync_to_async
from django.contrib.auth.backends import ModelBackend
from django.http import HttpRequest

from apps.users import services
from apps.users.models import User
from shared.clock import Clock, SystemClock


class ThrottledModelBackend(ModelBackend):
    clock: Clock = SystemClock()  # class attribute, so tests can swap in a fake

    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: Any,
    ) -> User | None:
        if username is not None:
            # Same normalisation Django applies when it stores the username and in the
            # admin form, so the API accepts any Unicode spelling the admin accepts.
            username = unicodedata.normalize("NFKC", username)
        now = self.clock.now()
        try:
            services.check_not_locked(now=now)
            user = super().authenticate(request, username=username, password=password, **kwargs)
            if user is None:
                services.record_failed_login(now=now)
                return None
            services.record_successful_login(now=now)
        except services.LoginLocked:
            # A plain failure: callers must not be able to tell a lock from a typo.
            return None
        return user

    async def aauthenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: Any,
    ) -> User | None:
        # ModelBackend's async version does not call `authenticate`; route it through
        # the limit as well.
        return await sync_to_async(self.authenticate)(
            request, username=username, password=password, **kwargs
        )
