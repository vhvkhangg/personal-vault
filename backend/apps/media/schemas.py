from datetime import datetime
from uuid import UUID

from ninja import Schema


class MediaOut(Schema):
    id: UUID
    is_primary: bool
    content_type: str
    size: int
    width: int
    height: int
    created_at: datetime


class MediaTrashOut(MediaOut):
    entry_id: UUID
    deleted_at: datetime


class MediaPatch(Schema):
    is_primary: bool


class MediaErrorOut(Schema):
    detail: str
    file: str | None = None
