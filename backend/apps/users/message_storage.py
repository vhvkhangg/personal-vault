"""Where Django keeps the messages for the next page: one made with the PIN shows only with the PIN
(docs/privacy.md → Mode of a request, "Asked again").

Django's own message after a save links to the record, and the page that would show it may be
dropped because the PIN ended; the message then waits for the next page, which is the PIN page.
"""

from __future__ import annotations

from django.contrib.messages.storage.base import BaseStorage, Message
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.messages.storage.session import SessionStorage

from shared.privacy import PrivacyMode, request_mode

MADE_WITH_PIN = "pv-private"  # one more word in a message's `extra_tags`


class _PinMessages(BaseStorage):
    """Mixin: goes before one of Django's storages."""

    def add(self, level: int, message: str, extra_tags: str | None = "") -> None:
        if request_mode(self.request) is PrivacyMode.PRIVATE:
            extra_tags = f"{extra_tags or ''} {MADE_WITH_PIN}".strip()
        super().add(level, message, extra_tags)

    @property
    def _loaded_messages(self) -> list[Message]:
        loaded: list[Message] = super()._loaded_messages  # type: ignore[misc]  # not in the stubs
        if request_mode(self.request) is not PrivacyMode.PRIVATE:
            # In place: Django adds the messages of this request to this same list.
            loaded[:] = [m for m in loaded if MADE_WITH_PIN not in (m.extra_tags or "").split()]
        return loaded


class PinFallbackStorage(_PinMessages, FallbackStorage):
    """In a cookie, and what does not fit there in the session: Django's default."""


class PinSessionStorage(_PinMessages, SessionStorage):
    """In the session: a try run, whose cookies the real app would see."""
