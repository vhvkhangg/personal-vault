"""Where a page finds the pictures and exports of its mode."""

from __future__ import annotations

from django.urls import reverse

from shared.privacy import PrivacyMode


def api_address(name: str, *args: object, mode: PrivacyMode) -> str:
    """The API address of a picture or an export for a page drawn in `mode`: with the PIN,
    the one of the NSFW section, since the normal one never answers with NSFW."""
    namespace = "api-nsfw" if mode is PrivacyMode.PRIVATE else "api"
    return reverse(f"{namespace}:{name}", args=args)
