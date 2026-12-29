"""The box "Ảnh" on the edit page of an entry.

It draws HTML in the services because the admin of another module may use nothing else of this
app (ADR-0005).
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from django.urls import reverse
from django.utils.html import format_html, format_html_join

from apps.media import selectors
from apps.media.models import Media
from apps.media.services.pictures import picture_problem
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode

type Line = Callable[[Media], str]


def _no_line(_picture: Media) -> str:
    return ""


def picture_box(entry_id: UUID, *, mode: PrivacyMode, line: Line = _no_line) -> str:
    """The pictures of an entry, the main one first, and "Thêm ảnh". `line` gives the HTML that
    stands under each picture and its caption."""
    figures = format_html_join(
        "",
        '<figure style="display: inline-block; vertical-align: top; max-width: 10rem; '
        'margin: 0 .5rem .5rem 0;">{}{}{}</figure>',
        (
            (_image(picture, mode=mode), _caption(picture), line(picture))
            for picture in selectors.list_media(entry_id, mode=mode)
        ),
    )
    add = reverse("admin:media_media_add") + f"?entry={entry_id}"
    return format_html('{}<p><a href="{}">Thêm ảnh</a></p>', figures or "Chưa có ảnh.", add)


def _image(picture: Media, *, mode: PrivacyMode) -> str:
    return picture_problem(picture) or format_html(
        '<img src="{}" width="80" alt="{}">',
        vault.api_address("media_small", picture.pk, mode=mode),
        picture.caption,
    )


def _caption(picture: Media) -> str:
    if not picture.caption:
        return ""
    return format_html("<figcaption>{}</figcaption>", picture.caption)
