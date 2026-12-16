"""Mode-aware Reader search, lookups and answer jobs."""

from uuid import UUID

from django.http import HttpRequest
from ninja import Router, Status

from apps.assistant import answers
from apps.assistant.adapters import default_embedder
from apps.assistant.lookups import lookup_page
from apps.assistant.schemas import (
    AnswerAskIn,
    AnswerListOut,
    AnswerOut,
    AnswerSourceOut,
    AssistantHitOut,
    AssistantSearchIn,
    AssistantSearchOut,
    LookupOut,
)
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


def _answer_out(job: answers.AnswerJob) -> AnswerOut:
    parsed = job.parsed
    return AnswerOut(
        id=job.id,
        question=job.question,
        scope=job.scope,
        page_id=job.page_id,
        state=job.state,
        state_text=job.state_text,
        elapsed_seconds=job.elapsed_seconds,
        text="".join(f"[{part}]" if isinstance(part, int) else part for part in parsed.parts),
        citations=[
            AnswerSourceOut(
                number=source.number,
                kind=source.kind,
                id=source.id,
                title=source.title,
                location=source.location,
                heading=source.heading,
                anchor=source.anchor,
                path=source.path,
                canon=source.canon,
                cited=source.number in parsed.cited,
            )
            for source in job.sources
        ],
        tags=job.tags,
        words_only=job.words_only,
        note=note_for(job.words_only),
        problem=job.problem,
    )


@assistant_router.post(
    "/answers", response={202: AnswerOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut}
)
def assistant_ask(request: HttpRequest, payload: AnswerAskIn) -> Status[AnswerOut]:
    mode = request_mode(request)
    job = answers.start_answer(
        payload.question, mode=mode, scope=payload.scope, page_id=payload.page_id
    )
    return Status(202, _answer_out(answers.get_answer(job.id, mode=mode)))


@assistant_router.get("/answers", response=list[AnswerListOut])
def assistant_recent_answers(request: HttpRequest) -> list[AnswerListOut]:
    return [
        AnswerListOut.model_validate(job, from_attributes=True)
        for job in answers.recent_answers(mode=request_mode(request))
    ]


@assistant_router.get("/answers/{id}", response={200: AnswerOut, 404: ErrorOut})
def assistant_answer(request: HttpRequest, id: UUID) -> AnswerOut:
    return _answer_out(answers.get_answer(id, mode=request_mode(request)))


@assistant_router.post("/answers/{id}/stop", response={200: AnswerOut, 404: ErrorOut})
def assistant_stop(request: HttpRequest, id: UUID) -> AnswerOut:
    return _answer_out(answers.stop_answer(id, mode=request_mode(request)))
