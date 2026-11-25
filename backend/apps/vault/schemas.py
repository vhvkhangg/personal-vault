from uuid import UUID

from ninja import Schema

from apps.vault.models import Entry
from apps.vault.sensitivity import annotated_sensitivity
from shared.privacy import Sensitivity


class EntryOut(Schema):
    id: UUID
    kind: str
    rating: int | None
    favorite: bool
    sensitivity: Sensitivity

    @staticmethod
    def resolve_sensitivity(entry: Entry) -> Sensitivity:
        # Read from the annotation the selector added: no database query per row.
        return annotated_sensitivity(entry)


class ErrorOut(Schema):
    detail: str
