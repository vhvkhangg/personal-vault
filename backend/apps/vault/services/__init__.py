"""Writes for `vault`: every write goes through here (CLAUDE.md hard rule 4).

A package, split by topic; other apps import from here only (`from apps.vault import
services`), never from a submodule.
"""

from apps.vault.services.core import (
    clock,
    create_entry,
    normalized_if_valid,
    rebuild_search_index,
    save_with_stamp,
)
from apps.vault.services.entries import (
    InvalidRating,
    empty_trash,
    purge_entry,
    restore_entry,
    set_favorite,
    set_rating,
    set_sensitivity,
    trash_entry,
)
from apps.vault.services.names import (
    DuplicateName,
    InvalidName,
    add_name,
    remove_name,
    set_primary_name,
)
from apps.vault.services.reference import (
    InvalidReferenceName,
    clean_reference_name,
    load_reference_data,
    rename_reference,
    set_reference_common,
)
from apps.vault.services.tags import (
    DuplicateTagName,
    GroupHasMultiTagEntries,
    GroupNotEmpty,
    GroupNotFound,
    InvalidTagName,
    PrivateModeRequired,
    clean_group_name,
    clean_tag_name,
    create_group,
    create_tag,
    delete_group,
    delete_tag,
    group_has_multi_tag_entries,
    rename_tag,
    tag_entry,
    untag_entry,
    update_group,
)

__all__ = [
    "DuplicateName",
    "DuplicateTagName",
    "GroupHasMultiTagEntries",
    "GroupNotEmpty",
    "GroupNotFound",
    "InvalidName",
    "InvalidRating",
    "InvalidReferenceName",
    "InvalidTagName",
    "PrivateModeRequired",
    "add_name",
    "clean_group_name",
    "clean_reference_name",
    "clean_tag_name",
    "clock",
    "create_entry",
    "create_group",
    "create_tag",
    "delete_group",
    "delete_tag",
    "empty_trash",
    "group_has_multi_tag_entries",
    "load_reference_data",
    "normalized_if_valid",
    "purge_entry",
    "rebuild_search_index",
    "remove_name",
    "rename_reference",
    "rename_tag",
    "restore_entry",
    "save_with_stamp",
    "set_favorite",
    "set_primary_name",
    "set_rating",
    "set_reference_common",
    "set_sensitivity",
    "tag_entry",
    "trash_entry",
    "untag_entry",
    "update_group",
]
