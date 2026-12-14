from datetime import datetime
from uuid import UUID

from ninja import Schema


class MediaOut(Schema):
    id: UUID
    is_primary: bool
    is_private: bool
    content_type: str
    size: int
    width: int
    height: int
    created_at: datetime


class MediaPatch(Schema):
    is_primary: bool | None = None
    is_private: bool | None = None


class MediaErrorOut(Schema):
    detail: str
    file: str | None = None
