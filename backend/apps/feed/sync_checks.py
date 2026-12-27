"""The rule of a feed's address on a version the owner mixed in a conflict or took back."""

from apps.feed import selectors, services
from apps.feed.models import Source
from apps.vault.record_checks import Edit


def check_edited_source(edit: Edit[Source]) -> None:
    """Check a live version's address unless this source is already live here with it.

    Two live sources that already share an address came so from two machines; editing another
    field on one still works, while restoring a trashed one or switching to a taken address
    does not.
    """
    source = edit.row
    if source.deleted_at is not None:
        return
    if source.url != selectors.live_address(source.pk, mode=edit.mode):
        services.check_source_url(source.url, mode=edit.mode, excluding=source.pk)
