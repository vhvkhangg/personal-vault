"""The rule of a feed's address on a version the owner mixed in a conflict."""

from apps.feed import selectors, services
from apps.feed.models import Source
from apps.vault.record_checks import Edit


def check_edited_source(edit: Edit[Source]) -> None:
    """Only a new address: two sources that share one already came so from two machines."""
    source = edit.row
    if source.url != selectors.stored_address(source.pk, mode=edit.mode):
        services.check_source_url(source.url, mode=edit.mode, excluding=source.pk)
