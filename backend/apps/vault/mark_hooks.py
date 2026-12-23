"""What a module does when an entry is marked NSFW or the mark is taken off (Pattern:
Registry).

`services.set_nsfw_with_notes` calls every hook for every entry, just before the mark
changes and in the same transaction. A hook refuses the change by raising a `VaultError`;
otherwise it returns what it did, as a sentence for the owner, or "".
"""

from collections.abc import Callable

from apps.vault.models import Entry

type Hook = Callable[[Entry, bool], str]  # the entry as it is, and its new mark
_hooks: list[Hook] = []


def register(hook: Hook) -> None:
    if hook not in _hooks:  # AppConfig.ready() can run twice
        _hooks.append(hook)


def before_mark(entry: Entry, *, nsfw: bool) -> list[str]:
    return [note for hook in _hooks if (note := hook(entry, nsfw))]
