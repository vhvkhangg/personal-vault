"""Reader search, lookups and answer jobs; the same with and without the PIN."""

from uuid import UUID

from django.http import HttpRequest
from ninja import Router, Status

from apps.assistant import answers
from apps.assistant.adapters import query_embedder
from apps.assistant.lookups import lookup_page
from apps.assistant.retrieval import SourceLimits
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

assistant_router = Router(tags=["assistant"])


@assistant_router.post("/search", response=AssistantSearchOut)
def assistant_search(request: HttpRequest, payload: AssistantSearchIn) -> AssistantSearchOut:
    result = search_vault(payload.text, scope=payload.scope, embedder=query_embedder())
    return AssistantSearchOut(
        results=[
            AssistantHitOut.model_validate(hit, from_attributes=True) for hit in result.results
        ],
        words_only=result.words_only,
        note=note_for(result.words_only),
    )


@assistant_router.get("/pages/{page_id}/lookup", response={200: LookupOut, 404: ErrorOut})
def assistant_lookup(request: HttpRequest, page_id: UUID) -> LookupOut:
    return LookupOut.model_validate(lookup_page(page_id), from_attributes=True)


def _answer_out(job: answers.AnswerJob) -> AnswerOut:
    parsed = job.parsed
    return AnswerOut(
        id=job.id,
        question=job.question,
        scope=job.scope,
        page_id=job.page_id,
        only_canon=job.limits.only_canon,
        must_have=job.limits.must_have,
        must_not_have=job.limits.must_not_have,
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
    job = answers.start_answer(
        payload.question,
        scope=payload.scope,
        page_id=payload.page_id,
        limits=SourceLimits(
            only_canon=payload.only_canon,
            must_have=tuple(payload.must_have),
            must_not_have=tuple(payload.must_not_have),
        ),
    )
    return Status(202, _answer_out(answers.get_answer(job.id)))


@assistant_router.get("/answers", response=list[AnswerListOut])
def assistant_recent_answers(request: HttpRequest) -> list[AnswerListOut]:
    return [
        AnswerListOut.model_validate(job, from_attributes=True) for job in answers.recent_answers()
    ]


@assistant_router.get("/answers/{id}", response={200: AnswerOut, 404: ErrorOut})
def assistant_answer(request: HttpRequest, id: UUID) -> AnswerOut:
    return _answer_out(answers.get_answer(id))


@assistant_router.post("/answers/{id}/stop", response={200: AnswerOut, 404: ErrorOut})
def assistant_stop(request: HttpRequest, id: UUID) -> AnswerOut:
    return _answer_out(answers.stop_answer(id))
