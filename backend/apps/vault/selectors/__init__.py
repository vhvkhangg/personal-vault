"""Reads for `vault`, and the visibility filter every module's selectors start from.

A package, split by topic; other apps import from here only (`from apps.vault import
selectors`), never from a submodule. Every function takes the privacy mode keyword-only
(docs/privacy.md → Where filtering happens).
"""

from apps.vault.selectors.entries import (
    get_trashed_entry,
    kind_label,
    list_entries,
    list_trash,
    picker_entries,
)
from apps.vault.selectors.names import (
    MAX_SIMILAR,
    PRIVATE_EXACT_MESSAGE,
    PRIVATE_SIMILAR_MESSAGE,
    Duplicates,
    NameMatch,
    dedup_primary_names,
    find_duplicates,
    find_live_entries,
    get_name,
    list_names,
    other_names_by_entry,
)
from apps.vault.selectors.outbox import RECORD_LABELS, list_changes, record_label
from apps.vault.selectors.reference import (
    REFERENCE_MODELS,
    ReferenceCache,
    ReferenceList,
    ReferenceNotFound,
    find_reference,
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
    find_tags,
    get_tag,
    list_entry_tags,
    list_tag_groups,
    tags_by_entry,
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
    visible_entry_ids,
    visible_links,
)
from apps.vault.selectors.works import work_lines
from apps.vault.sensitivity import annotated_sensitivity  # the row's flag, fail-closed

__all__ = [
    "GLOBAL_SEARCH_MAX",
    "MAX_SIMILAR",
    "MODULE_SEARCH_MAX",
    "PRIMARY_NAME",
    "PRIVATE_EXACT_MESSAGE",
    "PRIVATE_SIMILAR_MESSAGE",
    "RECORD_LABELS",
    "REFERENCE_MODELS",
    "Duplicates",
    "EntryNotFound",
    "GlobalResults",
    "NameMatch",
    "NotFoundError",
    "ReferenceCache",
    "ReferenceList",
    "ReferenceNotFound",
    "SearchGroup",
    "SearchPage",
    "TagGroupView",
    "TagNotFound",
    "TagView",
    "VaultError",
    "annotated_sensitivity",
    "dedup_primary_names",
    "entry_rows",
    "find_duplicates",
    "find_live_entries",
    "find_reference",
    "find_tags",
    "get_entry",
    "get_name",
    "get_reference",
    "get_tag",
    "get_trashed_entry",
    "in_trash",
    "kind_label",
    "list_changes",
    "list_entries",
    "list_entry_tags",
    "list_names",
    "list_reference",
    "list_tag_groups",
    "list_trash",
    "other_names_by_entry",
    "picker_entries",
    "record_label",
    "search_global",
    "search_module",
    "tags_by_entry",
    "visible",
    "visible_children",
    "visible_entry_ids",
    "visible_links",
    "work_lines",
]
