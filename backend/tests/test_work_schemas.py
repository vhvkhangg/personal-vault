"""Every Work module's API shapes carry every shared Work field (docs/modules/vault.md →
Phase 3): a new shared field missed in one schema would be dropped without an error."""

import pytest
from ninja import Schema

from apps.fiction.schemas import FictionIn, FictionOut, FictionPatch
from apps.film.schemas import FilmIn, FilmOut, FilmPatch
from apps.vault.services import WORK_FIELDS


@pytest.mark.parametrize(
    "schema", [FictionIn, FictionPatch, FictionOut, FilmIn, FilmPatch, FilmOut]
)
def test_every_work_schema_has_every_shared_field(schema: type[Schema]) -> None:
    assert set(WORK_FIELDS) - set(schema.model_fields) == set()
