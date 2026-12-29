from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, StrictBool


class MediaOut(Schema):
    id: UUID
    is_primary: bool
    caption: str
    content_type: str
    size: int
    width: int
    height: int
    created_at: datetime


class MediaTrashOut(MediaOut):
    entry_id: UUID
    deleted_at: datetime


class MediaPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    is_primary: StrictBool = False
    caption: str = ""


class MediaErrorOut(Schema):
    detail: str
    file: str | None = None
