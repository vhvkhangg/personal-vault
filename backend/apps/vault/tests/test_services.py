from datetime import UTC, datetime
from uuid import UUID

import pytest
from django.db import IntegrityError, transaction

from apps.fiction.tests.factories import make_fiction
from apps.sync.models import ReceivedBundle
from apps.vault import services
from apps.vault.models import Entry, SyncChange
from apps.vault.selectors import EntryNotFound, get_entry
from apps.vault.sensitivity import annotated_sensitivity
from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


@pytest.mark.django_db
def test_save_with_stamp_saves_updated_at_and_a_new_rev() -> None:
    entry = make_entry()
    old_rev = entry.rev
    entry.favorite = True
    services.save_with_stamp(entry, now=T0, fields=["favorite"])
    entry.refresh_from_db()
    assert entry.favorite is True
    assert entry.updated_at == T0
    assert entry.rev != old_rev
    assert UUID(str(entry.rev)).version == 7


@pytest.mark.django_db
def test_hidden_id_is_not_found_exactly_like_a_missing_one() -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    with pytest.raises(EntryNotFound) as hidden_error:
        get_entry(hidden.pk, mode=PUBLIC)
    with pytest.raises(EntryNotFound) as missing_error:
        get_entry(new_id(), mode=PUBLIC)
    assert str(hidden_error.value) == str(missing_error.value)
    assert get_entry(hidden.pk, mode=PRIVATE) == hidden


@pytest.mark.django_db
def test_writes_in_public_mode_cannot_touch_hidden_entries() -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    with pytest.raises(EntryNotFound):
        services.set_favorite(hidden.pk, mode=PUBLIC, favorite=True, now=T0)
    with pytest.raises(EntryNotFound):
        services.set_rating(hidden.pk, mode=PUBLIC, rating=9, now=T0)
    with pytest.raises(EntryNotFound):
        services.set_sensitivity(hidden.pk, mode=PUBLIC, override=None, nsfw=False, now=T0)
    hidden.refresh_from_db()
    assert hidden.favorite is False
    assert hidden.rating is None


@pytest.mark.django_db
def test_set_rating_favorite_and_sensitivity() -> None:
    entry = make_entry(kind=PUBLIC_KIND)
    services.set_rating(entry.pk, mode=PUBLIC, rating=8, now=T0)
    services.set_favorite(entry.pk, mode=PUBLIC, favorite=True, now=T0)
    services.set_sensitivity(
        entry.pk, mode=PUBLIC, override=Sensitivity.PRIVATE, nsfw=False, now=T0
    )
    entry.refresh_from_db()
    assert (entry.rating, entry.favorite) == (8, True)
    assert entry.sensitivity_override == Sensitivity.PRIVATE
    assert entry.updated_at == T0
    services.set_rating(entry.pk, mode=PRIVATE, rating=None, now=T0)  # clear the rating
    entry.refresh_from_db()
    assert entry.rating is None


@pytest.mark.django_db
@pytest.mark.parametrize("rating", [0, 11, -1])
def test_rating_must_be_between_1_and_10(rating: int) -> None:
    entry = make_entry()
    with pytest.raises(services.InvalidRating):
        services.set_rating(entry.pk, mode=PRIVATE, rating=rating, now=T0)


@pytest.mark.django_db
def test_database_also_refuses_out_of_range_ratings() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Entry.objects.create(kind=PUBLIC_KIND, rating=11)


@pytest.mark.django_db
def test_returned_entry_reports_its_new_sensitivity() -> None:
    entry = get_entry(make_entry(kind=PUBLIC_KIND).pk, mode=PUBLIC)
    assert annotated_sensitivity(entry) is Sensitivity.PUBLIC
    changed = services.set_sensitivity(
        entry.pk, mode=PUBLIC, override=Sensitivity.PRIVATE, nsfw=False, now=T0
    )
    assert annotated_sensitivity(changed) is Sensitivity.PRIVATE


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("pending_nsfw", "allowed_without_nsfw"),
    [
        pytest.param(None, (None, Sensitivity.PUBLIC, Sensitivity.PRIVATE), id="no-hide"),
        pytest.param(False, (Sensitivity.PRIVATE,), id="private-hide"),
        pytest.param(True, (), id="nsfw-hide"),
    ],
)
@pytest.mark.parametrize("override", [None, Sensitivity.PUBLIC, Sensitivity.PRIVATE])
@pytest.mark.parametrize("nsfw", [False, True])
def test_sensitivity_edit_agrees_with_the_waiting_hide(
    pending_nsfw: bool | None,
    allowed_without_nsfw: tuple[Sensitivity | None, ...],
    override: Sensitivity | None,
    nsfw: bool,
) -> None:
    """A request is allowed when enforcing the pending hide would leave its fields as asked."""
    entry = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PRIVATE, nsfw=not nsfw)
    if pending_nsfw is not None:
        ReceivedBundle.objects.create(
            machine="laptop",
            sequence=1,
            received_at=T0,
            pending_hides={str(entry.pk): pending_nsfw},
        )

    rev = entry.rev
    changes = SyncChange.objects.filter(entity_id=entry.pk).order_by("pk")
    outbox = list(changes.values())
    if not nsfw and override not in allowed_without_nsfw:
        with pytest.raises(services.UnhideWaitsForHide):
            services.set_sensitivity(entry.pk, mode=PRIVATE, override=override, nsfw=nsfw, now=T0)
        entry.refresh_from_db()
        assert (entry.rev, entry.sensitivity_override, entry.nsfw) == (
            rev,
            Sensitivity.PRIVATE,
            not nsfw,
        )
        assert list(changes.values()) == outbox
    else:
        services.set_sensitivity(entry.pk, mode=PRIVATE, override=override, nsfw=nsfw, now=T0)
        entry.refresh_from_db()
        assert (entry.sensitivity_override, entry.nsfw) == (override, nsfw)
        assert entry.rev != rev
        assert changes.filter(base_rev=rev, rev=entry.rev).exists()


@pytest.mark.django_db
def test_waiting_hide_refuses_an_unhide_even_if_fields_already_match() -> None:
    entry = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    ReceivedBundle.objects.create(
        machine="laptop", sequence=1, received_at=T0, pending_hides={str(entry.pk): False}
    )

    with pytest.raises(services.UnhideWaitsForHide):
        services.set_sensitivity(
            entry.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=T0
        )
