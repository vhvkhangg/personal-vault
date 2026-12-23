from datetime import UTC, datetime

from apps.fiction.models import FictionFormat
from apps.fiction.services import create_fiction
from apps.film.models import FilmFormat, FilmStyle
from apps.film.services import create_film
from apps.location.services import create_place
from apps.sync.records import current_record
from apps.vault import replica, services
from apps.vault.indexing import index_entry
from apps.vault.models import ENTRY_ENTITY, Entry, NameLanguage
from apps.vault.tests.factories import force_nsfw
from shared.ids import new_id
from shared.privacy import PrivacyMode

NOW = datetime(2026, 12, 16, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
STORY, FILM, PLACE = "fiction.fiction", "film.film", "location.place"
KINDS = (STORY, FILM, PLACE)


def entry(
    kind: str,
    title: str,
    *,
    review: str = "",
    nsfw: bool = False,
) -> Entry:
    """A place is no kind that can be NSFW: its mark is forced, because an entry is hidden
    by the mark whatever its kind."""
    names = [services.NewName(title, NameLanguage.VI)]
    if kind == STORY:
        return create_fiction(
            mode=PRIVATE,
            now=NOW,
            names=names,
            format=FictionFormat.TEXT,
            work=services.WorkData(review=review),
            nsfw=nsfw,
        )
    if kind == FILM:
        return create_film(
            mode=PRIVATE,
            now=NOW,
            names=names,
            format=FilmFormat.MOVIE,
            style=FilmStyle.ANIMATION,
            work=services.WorkData(review=review),
            nsfw=nsfw,
        )
    assert kind == PLACE
    place = create_place(mode=PRIVATE, now=NOW, names=names, fields={"review": review})
    if nsfw:
        force_nsfw(place)
        index_entry(place.pk)
    return place


def received(row: Entry, *, nsfw: bool) -> replica.Prepared:
    record = current_record(ENTRY_ENTITY, row.pk)
    assert record is not None
    rev = new_id()
    record["entry"].update(nsfw=nsfw, rev=rev)
    return replica.prepare_received(ENTRY_ENTITY, row.pk, rev, record, replica.current_shapes())
