"""A note laid out for reading, with where it leads and where it is mentioned
(docs/modules/small-gaps.md → 2. Notes)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from apps.knowledge import selectors
from apps.knowledge.links import linked_name
from apps.knowledge.models import Note
from apps.knowledge.pictures import pictures_by_code
from apps.vault.selectors import PRIMARY_NAME
from shared.markdown import (
    LinkState,
    ParsedHeading,
    ParsedLink,
    RenderLink,
    RenderTexts,
    heading_key,
    parse_page,
    render_page,
)
from shared.privacy import PrivacyMode

NOTE_TEXTS = RenderTexts(
    missing_page="Chưa có ghi chú này",
    missing_heading="Ghi chú có, mục nhỏ này không có",
    other_file="Không phải ghi chú, app không mở được.",
    remote_image="Ảnh ngoài app, không tải.",
    missing_picture="Ảnh này không còn.",
    file_embed="Tệp {name}: app không mở được.",
    embed_mark=" (nhúng)",
)

type _Headings = dict[str, int]  # heading key → its number in the note


@dataclass(frozen=True)
class NotePage:
    title: str
    html: str
    links: list[selectors.FoundNote]
    backlinks: list[selectors.LinkedNote]
    shared_titles: list[selectors.SharedTitle]


def note_page(entry_id: UUID, *, mode: PrivacyMode) -> NotePage:
    note = selectors.get_note(entry_id, mode=mode)
    return NotePage(
        title=getattr(note, PRIMARY_NAME, None) or "",
        html=_html(note, mode=mode),
        links=selectors.outgoing(note, mode=mode),
        backlinks=selectors.backlinks(note, mode=mode),
        shared_titles=selectors.shared_titles(note, mode=mode),
    )


def _html(note: Note, *, mode: PrivacyMode) -> str:
    page = parse_page(note.body)
    names = [linked_name(link) for link in page.links]
    found = selectors.find_linked([name for name in names if name], mode=mode)
    ends = [found.get(name) if name else None for name in names]

    asked = {end.id for link, end in zip(page.links, ends, strict=True) if end and link.heading}
    bodies = selectors.note_bodies(asked - {note.pk}, mode=mode)
    headings = {note_id: _headings(parse_page(body).headings) for note_id, body in bodies.items()}
    headings[note.pk] = _headings(page.headings)

    links = [
        _render_link(link, end, here=note.pk, headings=headings)
        for link, end in zip(page.links, ends, strict=True)
    ]
    return render_page(
        note.body,
        page_id=str(note.pk),
        links=links,
        texts=NOTE_TEXTS,
        pictures=pictures_by_code(note.pk, mode=mode),
    )


def _headings(headings: Sequence[ParsedHeading]) -> _Headings:
    # A link to a repeated heading opens the first one, as in the Reader.
    return {heading_key(heading.text): heading.order for heading in reversed(headings)}


def _render_link(
    link: ParsedLink,
    end: selectors.FoundNote | None,
    *,
    here: UUID,
    headings: Mapping[UUID, _Headings],
) -> RenderLink:
    title = None
    if not link.target:  # `[[#Mục]]`: this note
        note_id = here
    elif link.markdown:
        return RenderLink(LinkState.OTHER_FILE)
    elif end is None:
        return RenderLink(LinkState.MISSING_PAGE)
    else:
        note_id, title = end.id, end.title
    if not link.heading:
        return RenderLink(LinkState.RESOLVED, str(note_id), title=title)
    order = headings.get(note_id, {}).get(heading_key(link.heading))
    state = LinkState.MISSING_HEADING if order is None else LinkState.RESOLVED
    return RenderLink(state, str(note_id), order, title)
