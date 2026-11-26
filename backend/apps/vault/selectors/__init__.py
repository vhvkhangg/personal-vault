"""Reads for `vault`, and the visibility filter every module's selectors start from.

A package, split by topic; other apps import from here only (`from apps.vault import
selectors`), never from a submodule. Every function takes the privacy mode keyword-only
(docs/privacy.md → Where filtering happens).
"""

from apps.vault.selectors.entries import get_trashed_entry, list_entries, list_trash
from apps.vault.selectors.names import (
    MAX_SIMILAR,
    PRIVATE_EXACT_MESSAGE,
    PRIVATE_SIMILAR_MESSAGE,
    Duplicates,
    NameMatch,
    find_duplicates,
    get_name,
    list_names,
)
from apps.vault.selectors.reference import (
    REFERENCE_MODELS,
    ReferenceList,
    ReferenceNotFound,
    get_reference,
    list_reference,
)
from apps.vault.selectors.search import (
    GLOBAL_SEARCH_MAX,
    MODULE_SEARCH_MAX,
    GlobalResults,
    SearchGroup,
    SearchPage,
    search_global,
    search_module,
)
from apps.vault.selectors.tags import (
    TagGroupView,
    TagNotFound,
    TagView,
    get_tag,
    having_tags,
    list_entry_tags,
    list_tag_groups,
)
from apps.vault.selectors.visibility import (
    PRIMARY_NAME,
    EntryNotFound,
    NotFoundError,
    VaultError,
    entry_rows,
    get_entry,
    in_trash,
    visible,
    visible_children,
)

__all__ = [
    "GLOBAL_SEARCH_MAX",
    "MAX_SIMILAR",
    "MODULE_SEARCH_MAX",
    "PRIMARY_NAME",
    "PRIVATE_EXACT_MESSAGE",
    "PRIVATE_SIMILAR_MESSAGE",
    "REFERENCE_MODELS",
    "Duplicates",
    "EntryNotFound",
    "GlobalResults",
    "NameMatch",
    "NotFoundError",
    "ReferenceList",
    "ReferenceNotFound",
    "SearchGroup",
    "SearchPage",
    "TagGroupView",
    "TagNotFound",
    "TagView",
    "VaultError",
    "entry_rows",
    "find_duplicates",
    "get_entry",
    "get_name",
    "get_reference",
    "get_tag",
    "get_trashed_entry",
    "having_tags",
    "in_trash",
    "list_entries",
    "list_entry_tags",
    "list_names",
    "list_reference",
    "list_tag_groups",
    "list_trash",
    "search_global",
    "search_module",
    "visible",
    "visible_children",
]
