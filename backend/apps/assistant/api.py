"""Mode-aware Reader search."""

from django.http import HttpRequest
from ninja import Router

from apps.assistant.adapters import default_embedder
from apps.assistant.schemas import AssistantHitOut, AssistantSearchIn, AssistantSearchOut
from apps.assistant.selectors import note_for, search_vault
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
