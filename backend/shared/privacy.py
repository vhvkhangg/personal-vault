"""Privacy vocabulary shared by every module (docs/privacy.md).

- `PrivacyMode`: the display mode of a request. Unknown mode means PUBLIC.
- `Sensitivity`: the level a chunk had until assistant 0003. Only assistant migration 0001
  imports it.
"""

from enum import StrEnum

# Attributes the users middleware sets on each request (see apps.users.middleware).
REQUEST_MODE_ATTR = "privacy_mode"
NSFW_ONLY_ATTR = "privacy_nsfw_only"
STILL_PRIVATE_ATTR = "privacy_still_private"  # asks the stored session again

# The one answer (403) of the NSFW section without the PIN, whatever was asked.
SECTION_CLOSED = "Nhập PIN để mở phần NSFW."


class PrivacyMode(StrEnum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"


class Sensitivity(StrEnum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"


def request_mode(request: object) -> PrivacyMode:
    """The mode decided for this request; PUBLIC if it was never decided."""
    mode = getattr(request, REQUEST_MODE_ATTR, None)
    return mode if isinstance(mode, PrivacyMode) else PrivacyMode.PUBLIC


def still_private(request: object) -> bool:
    """Whether the PIN still holds, asked again once a page that took seconds is ready: it may
    have been closed in another tab meanwhile. False when nobody can tell. After a False, send
    nothing of the page."""
    check = getattr(request, STILL_PRIVATE_ATTR, None)
    return request_mode(request) is PrivacyMode.PRIVATE and callable(check) and check() is True


def nsfw_only(request: object) -> bool:
    """Whether this request came to the NSFW section (`/api/nsfw/…`) with the PIN open: its
    lists hold only NSFW entries and what it creates is NSFW."""
    return getattr(request, NSFW_ONLY_ATTR, False) is True


def handle_as_public(request: object) -> None:
    """Handle the rest of this request without the PIN, though the session has it open: a
    form made without the PIN is saved as it was shown. It only ever hides; nothing outside
    `apps.users` can open PRIVATE."""
    setattr(request, REQUEST_MODE_ATTR, PrivacyMode.PUBLIC)
