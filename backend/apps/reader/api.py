"""Mode-aware access to the local vault tree and rendered pages."""

from typing import TypedDict
from uuid import UUID

from django.http import HttpRequest
from ninja import Router

from apps.reader import selectors, sources
from apps.reader.schemas import BacklinkOut, ErrorOut, HeadingOut, PageOut, TreeOut
from shared.privacy import request_mode

reader_router = Router(tags=["reader"])


class _TreeResponse(TypedDict):
    sources: list[selectors.SourceTree]


@reader_router.get("/tree", response=TreeOut)
def reader_tree(request: HttpRequest) -> _TreeResponse:
    return {"sources": selectors.page_tree(mode=request_mode(request))}


@reader_router.get("/pages/{page_id}", response={200: PageOut, 404: ErrorOut})
def reader_page(request: HttpRequest, page_id: UUID) -> PageOut:
    mode = request_mode(request)
    page = selectors.get_page(page_id, mode=mode)
    return PageOut(
        id=page.pk,
        source=page.source,
        source_label=sources.label_of(page.source),
        title=page.title,
        folder=page.folder,
        modified_at=page.modified_at,
        frontmatter=page.frontmatter,
        problems=page.problems,
        html=page.html,
        headings=[
            HeadingOut(order=h.order, level=h.level, text=h.text, anchor=f"h-{h.order}")
            for h in page.headings.all()
        ],
        backlinks=[
            BacklinkOut.model_validate(row, from_attributes=True)
            for row in selectors.backlinks(page, mode=mode)
        ],
    )
