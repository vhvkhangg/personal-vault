"""Endpoints of the canary test app: `router` is written correctly, `leaky_router` is
deliberately wrong (it skips the visibility filter) so the scan can prove it catches it."""

from __future__ import annotations

from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Router, Schema, Status
from ninja.errors import HttpError
from ninja.pagination import LimitOffsetPagination, paginate

from apps.users.selectors import privacy_mode
from apps.users.services import clock
from apps.vault.models import ENTRY_ENTITY, Entry
from apps.vault.selectors import visible, visible_children
from apps.vault.services import record_change
from shared.ids import new_id
from shared.privacy import nsfw_only, request_mode
from tests.canary.testapp.models import CanaryLine, CanaryNote


class NoteOut(Schema):
    id: UUID
    title: str
    body: str


class LineOut(Schema):
    id: UUID
    text: str


router = Router(tags=["canary-test"])
leaky_router = Router(tags=["canary-test"])


@router.get("/notes", response=list[NoteOut])
@paginate(LimitOffsetPagination)
def list_notes(request: HttpRequest) -> QuerySet[CanaryNote]:
    notes = CanaryNote.objects.order_by("id")
    return visible(notes, mode=request_mode(request), only_nsfw=nsfw_only(request))


@router.get("/notes/{note_id}", response=NoteOut)
def get_note(request: HttpRequest, note_id: UUID) -> CanaryNote:
    note = visible(CanaryNote.objects.filter(pk=note_id), mode=request_mode(request)).first()
    if note is None:
        raise HttpError(404, "Not found.")
    return note


@router.get("/lines", response=list[LineOut])
@paginate(LimitOffsetPagination)
def list_lines(request: HttpRequest) -> QuerySet[CanaryLine]:
    return visible_children(CanaryLine.objects.order_by("id"), mode=request_mode(request))


class CountOut(Schema):
    count: int


@leaky_router.get("/hidden/{note_id}", response=NoteOut, include_in_schema=False)
def leaky_hidden_note(request: HttpRequest, note_id: UUID) -> CanaryNote:
    # WRONG ON PURPOSE and hidden from the schema: the endpoint list must still find it.
    return leaky_get_note(request, note_id)


@leaky_router.get("/count", response=CountOut)
def leaky_count(request: HttpRequest) -> CountOut:
    # WRONG ON PURPOSE: counts PRIVATE notes too. The differential self-test must flag it.
    return CountOut(count=CanaryNote.objects.count())


@leaky_router.get("/session-notes", response=list[NoteOut])
def leaky_session_notes(request: HttpRequest) -> QuerySet[CanaryNote]:
    # WRONG ON PURPOSE: takes the mode from the session and not from the path, so it shows
    # PRIVATE notes on the normal path once the PIN is open.
    mode = privacy_mode(request.session, now=clock.now())
    return visible(CanaryNote.objects.order_by("id"), mode=mode)


@leaky_router.get("/notes/{note_id}", response=NoteOut)
def leaky_get_note(request: HttpRequest, note_id: UUID) -> CanaryNote:
    # WRONG ON PURPOSE: no visibility filter. The canary self-test must flag this.
    note = CanaryNote.objects.filter(pk=note_id).first()
    if note is None:
        raise HttpError(404, "Not found.")
    return note


@leaky_router.post("/empty-trash", response={204: None})
def leaky_empty_trash(request: HttpRequest) -> Status[None]:
    # WRONG ON PURPOSE: empties the whole trash, PRIVATE entries too, and still answers a
    # bare 204. The scan must flag the change to PRIVATE rows despite the rollback.
    # Leave wallets out: finance's trashed canary wallet is protected by a repeat (`PROTECT`),
    # and wallets can never be NSFW anyway.
    Entry.objects.filter(deleted_at__isnull=False).exclude(kind="finance.wallet").delete()
    return Status(204, None)


@leaky_router.post("/record-change", response={204: None})
def leaky_record_change(request: HttpRequest) -> Status[None]:
    # WRONG ON PURPOSE: records a sync change for every note, PRIVATE ones too, and still
    # answers a bare 204. The scan must flag the change naming a PRIVATE record.
    for note in CanaryNote.objects.all():
        record_change(ENTRY_ENTITY, note.pk, base_rev=note.rev, rev=new_id())
    return Status(204, None)
