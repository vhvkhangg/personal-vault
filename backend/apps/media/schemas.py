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


class PictureCountsOut(Schema):
    """How many pictures this address shows, and how many of them have a file in each state."""

    pictures: int
    no_good_copy: int
    missing_on_drive: int
    damaged_on_drive: int
    damaged_here: int
    missing_here: int
    still_coming: int


class PictureLineOut(Schema):
    """One file that is not as it should be."""

    id: UUID  # of the picture
    entry_id: UUID
    home: str | None  # where the wrong file is: "here", "drive"; null for both
    file: str  # "original" or "small"
    state: str


class PictureCheckOut(Schema):
    """While the long work goes on only its progress: no `counts` and no `lines`."""

    state: str  # of the long work: idle, checking, repairing, done, stopped
    checked: int | None  # of all pictures, only with the PIN and while it works
    total: int | None
    message: str  # how the last long work ended
    problem: str  # why Google Drive was not looked at
    counts: PictureCountsOut | None
    lines: list[PictureLineOut]  # the first ones, worst first
    more: int  # how many lines were left out


class MediaErrorOut(Schema):
    detail: str
    file: str | None = None
