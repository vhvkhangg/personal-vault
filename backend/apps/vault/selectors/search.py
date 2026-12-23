"""Global and module search (docs/modules/vault.md → Slice 7)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.apps import apps as django_apps

from apps.vault import adapters
from apps.vault.models import Entry, EntryName
from apps.vault.selectors.tags import _having_tags
from apps.vault.selectors.visibility import entry_rows, visible
from shared.privacy import PrivacyMode
from shared.text import has_cjk, has_letter_or_digit, normalize_name

GLOBAL_SEARCH_MAX = 50
MODULE_SEARCH_MAX = 100


@dataclass(frozen=True)
class SearchGroup:
    module: str  # app label, e.g. "fiction"
    label: str  # the module's display name
    items: list[Entry]

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class GlobalResults:
    groups: list[SearchGroup]
    more: bool  # more matches exist (among entries this mode may see) than were kept


@dataclass(frozen=True)
class SearchPage:
    items: list[Entry]
    count: int  # results kept, at most MODULE_SEARCH_MAX
    more: bool


def _covers(query: str, name: str) -> bool:
    """Does this one name hold the whole query (last word possibly unfinished)?"""
    if has_cjk(query):
        return query in name
    *words, last = query.split()
    tokens = name.split()
    return all(word in tokens for word in words) and any(t.startswith(last) for t in tokens)


def _search_rank(
    query: str, names: list[str], updated_at: datetime, entry_id: UUID
) -> tuple[int, float, str]:
    """From the query and the entry's own names and time only, never from other rows."""
    if query in names:
        tier = 0
    elif any(_covers(query, name) for name in names):
        tier = 1
    else:
        tier = 2
    return tier, -updated_at.timestamp(), entry_id.hex


def _search_ranked_ids(
    text: str, *, mode: PrivacyMode, only_nsfw: bool, tag_ids: Sequence[UUID], module: str | None
) -> list[UUID]:
    """Ids of every visible match, best first. Filtered (mode, scope, live, module, tags) before
    anything is ranked or cut, so hidden entries change neither the results nor their
    order. Ranks from light rows (id, time, names) read with subqueries, so a short query
    matching many entries never loads them whole or hits SQLite's parameter limit."""
    query = normalize_name(text)
    if not has_letter_or_digit(query):
        return []
    if has_cjk(query):
        matched = adapters.document_substring_match(query)
    else:
        matched = adapters.document_words_match(query)
    entries = Entry.objects.filter(pk__in=matched)
    if module is not None:
        entries = entries.filter(kind__startswith=f"{module}.")
    entries = _having_tags(visible(entries, mode=mode, only_nsfw=only_nsfw), tag_ids, mode=mode)
    names: dict[UUID, list[str]] = {}
    rows = EntryName.objects.filter(entry__in=entries.values("pk"))
    for entry_id, normalized in rows.values_list("entry_id", "normalized"):
        names.setdefault(entry_id, []).append(normalized)
    keys = {
        entry_id: _search_rank(query, names.get(entry_id, []), updated_at, entry_id)
        for entry_id, updated_at in entries.values_list("pk", "updated_at")
    }
    return sorted(keys, key=keys.__getitem__)


def _load_in_order(entry_ids: list[UUID], *, mode: PrivacyMode, only_nsfw: bool) -> list[Entry]:
    """The kept entries (at most a cap's worth), with the fields `EntryOut` reads.

    Filtered again: ranking and loading are two statements in autocommit, and an entry
    marked or unmarked, trashed or purged in between (another tab, sync) must simply drop out.
    """
    kept = entry_rows(Entry.objects.filter(pk__in=entry_ids), mode=mode, only_nsfw=only_nsfw)
    by_id = {entry.pk: entry for entry in kept}
    return [by_id[entry_id] for entry_id in entry_ids if entry_id in by_id]


def _module_of(entry: Entry) -> str:
    return entry.kind.partition(".")[0]


def _module_label(module: str) -> str:
    try:
        return str(django_apps.get_app_config(module).verbose_name)
    except LookupError:  # a kind with no installed app (tests, or newer synced data)
        return module


def search_global(
    text: str, *, mode: PrivacyMode, tag_ids: Sequence[UUID], only_nsfw: bool = False
) -> GlobalResults:
    """The best 50 over every module, grouped by module in the order of each group's
    best result (docs/modules/vault.md → Slice 7)."""
    ranked = _search_ranked_ids(text, mode=mode, only_nsfw=only_nsfw, tag_ids=tag_ids, module=None)
    by_module: dict[str, list[Entry]] = {}
    for entry in _load_in_order(ranked[:GLOBAL_SEARCH_MAX], mode=mode, only_nsfw=only_nsfw):
        by_module.setdefault(_module_of(entry), []).append(entry)
    groups = [SearchGroup(m, _module_label(m), items) for m, items in by_module.items()]
    return GlobalResults(groups=groups, more=len(ranked) > GLOBAL_SEARCH_MAX)


def search_module(
    text: str,
    *,
    mode: PrivacyMode,
    module: str,
    tag_ids: Sequence[UUID],
    limit: int,
    offset: int = 0,
    only_nsfw: bool = False,
) -> SearchPage:
    """One page of the best 100 results within one module."""
    ranked = _search_ranked_ids(
        text, mode=mode, only_nsfw=only_nsfw, tag_ids=tag_ids, module=module
    )
    kept = ranked[:MODULE_SEARCH_MAX]
    return SearchPage(
        items=_load_in_order(kept[offset : offset + limit], mode=mode, only_nsfw=only_nsfw),
        count=len(kept),
        more=len(ranked) > MODULE_SEARCH_MAX,
    )
