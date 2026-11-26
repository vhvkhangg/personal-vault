"""Every sensitivity change PUBLIC mode may try (docs/modules/vault.md → Phase 3 — writes
on any entry): only hiding, by NSFW or a PRIVATE override, and never a new PUBLIC pin."""

from datetime import UTC, datetime
from itertools import product

import pytest

from apps.vault.models import Entry
from apps.vault.selectors import visible
from apps.vault.services import PublicModeCanOnlyHide, set_sensitivity
from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC = PrivacyMode.PUBLIC
NOW = datetime(2026, 6, 1, tzinfo=UTC)
OVERRIDES = [None, Sensitivity.PUBLIC, Sensitivity.PRIVATE]

# Starting points PUBLIC mode can see: a PUBLIC kind with or without a PUBLIC pin, and a
# PRIVATE kind pinned PUBLIC.
STARTS = [
    (PUBLIC_KIND, None),
    (PUBLIC_KIND, Sensitivity.PUBLIC),
    (PRIVATE_KIND, Sensitivity.PUBLIC),
]


def allowed(current: Sensitivity | None, new: Sensitivity | None, nsfw: bool) -> bool:
    """The rule as the spec states it. Dropping a PUBLIC pin on a PRIVATE kind would hide
    the entry too, but it is not one of the two ways to hide: it needs PRIVATE mode."""
    if (new, nsfw) == (current, False):
        return True  # no change: no write
    hides = nsfw or new is Sensitivity.PRIVATE
    new_pin = new is Sensitivity.PUBLIC and current is not Sensitivity.PUBLIC
    return hides and not new_pin


@pytest.mark.parametrize(("start", "new", "nsfw"), list(product(STARTS, OVERRIDES, [False, True])))
@pytest.mark.django_db
def test_public_mode_may_only_hide(
    start: tuple[str, Sensitivity | None], new: Sensitivity | None, nsfw: bool
) -> None:
    kind, current = start
    entry = make_entry(kind=kind, override=current)
    rev = entry.rev
    changed = (new, nsfw) != (current, False)
    if not allowed(current, new, nsfw):
        with pytest.raises(PublicModeCanOnlyHide):
            set_sensitivity(entry.pk, mode=PUBLIC, override=new, nsfw=nsfw, now=NOW)
        assert Entry.objects.get(pk=entry.pk).rev == rev  # nothing written
        return
    set_sensitivity(entry.pk, mode=PUBLIC, override=new, nsfw=nsfw, now=NOW)
    still_shown = visible(Entry.objects.filter(pk=entry.pk), mode=PUBLIC).exists()
    assert still_shown is not changed  # an allowed change always hides; none keeps it
    assert (Entry.objects.get(pk=entry.pk).rev == rev) is not changed
