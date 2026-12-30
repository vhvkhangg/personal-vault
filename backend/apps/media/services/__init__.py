"""Image uploads, changes and reading, and the copies kept here.

A package, split by topic; other code imports from here only (`from apps.media import
services`), never from a submodule.
"""

from apps.media.adapters import original_path, small_path
from apps.media.services.box import main_pictures, picture_box
from apps.media.services.copies import delete_files_of_deleted, keep_pictures
from apps.media.services.in_text import pictures_in_text, register_in_text
from apps.media.services.pictures import (
    MAX_FILE_SIZE,
    MAX_UPLOAD_FILES,
    MAX_UPLOAD_SIZE,
    Picture,
    add_media,
    check_upload_size,
    clean_caption,
    empty_media_trash,
    picture_problem,
    purge_media,
    read_picture,
    restore_media,
    set_primary,
    trash_media,
    update_media,
)

__all__ = [
    "MAX_FILE_SIZE",
    "MAX_UPLOAD_FILES",
    "MAX_UPLOAD_SIZE",
    "Picture",
    "add_media",
    "check_upload_size",
    "clean_caption",
    "delete_files_of_deleted",
    "empty_media_trash",
    "keep_pictures",
    "main_pictures",
    "original_path",
    "picture_box",
    "picture_problem",
    "pictures_in_text",
    "purge_media",
    "read_picture",
    "register_in_text",
    "restore_media",
    "set_primary",
    "small_path",
    "trash_media",
    "update_media",
]
