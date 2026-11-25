"""Display modes of the app (docs/privacy.md). Unknown mode means PUBLIC."""

from enum import StrEnum


class PrivacyMode(StrEnum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"
