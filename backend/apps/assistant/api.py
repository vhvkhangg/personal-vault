"""Mode-aware Reader search and lookups."""

from uuid import UUID

from django.http import HttpRequest
from ninja import Router

from apps.assistant.adapters import default_embedder
from apps.assistant.lookups import lookup_page
from apps.assistant.schemas import AssistantHitOut, AssistantSearchIn, AssistantSearchOut, LookupOut
from apps.assistant.selectors import note_for, search_vault
from apps.reader.schemas import ErrorOut
from shared.privacy import request_mode

assistant_router = Router(tags=["assistant"])


@assistant_router.post("/search", response=AssistantSearchOut)
def assistant_search(request: HttpRequest, payload: AssistantSearchIn) -> AssistantSearchOut:
    result = search_vault(
        payload.text, scope=payload.scope, mode=request_mode(request), embedder=default_embedder()
    )
    return AssistantSearchOut(
        results=[
            AssistantHitOut.model_validate(hit, from_attributes=True) for hit in result.results
        ],
        words_only=result.words_only,
        note=note_for(result.words_only),
    )


@assistant_router.get("/pages/{page_id}/lookup", response={200: LookupOut, 404: ErrorOut})
def assistant_lookup(request: HttpRequest, page_id: UUID) -> LookupOut:
    result = lookup_page(page_id, mode=request_mode(request))
    return LookupOut.model_validate(result, from_attributes=True)
