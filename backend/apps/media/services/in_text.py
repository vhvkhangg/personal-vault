"""Which pictures stand in the text of their entry (Pattern: Registry).

A module whose texts can show a picture registers a check for its entry kind
(docs/modules/small-gaps.md → Pictures in the text). The question before pictures go to the
trash asks it; a kind without a check has no such text.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from uuid import UUID

from apps.media.models import Media

type InText = Callable[[Sequence[Media]], set[UUID]]
_checks: dict[str, InText] = {}


def register_in_text(kind: str, check: InText) -> None:
    """`check` gets pictures of entries of `kind` and answers the ids of those in a text."""
    _checks[kind] = check


def pictures_in_text(pictures: Iterable[Media]) -> set[UUID]:
    """Each check is asked once, so it can read its texts together."""
    by_kind: defaultdict[str, list[Media]] = defaultdict(list)
    for picture in pictures:
        by_kind[picture.entry.kind].append(picture)
    found: set[UUID] = set()
    for kind, rows in by_kind.items():
        if check := _checks.get(kind):
            found |= check(rows)
    return found
