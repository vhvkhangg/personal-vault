"""Image uploads, changes and reading, the copies kept here, and the keys that seal them.

A package, split by topic; other code imports from here only (`from apps.media import
services`), never from a submodule.
"""

from apps.media.adapters import original_path, small_path
from apps.media.services.copies import keep_pictures
from apps.media.services.keys import keep_keys, key_path
from apps.media.services.pictures import (
    MAX_FILE_SIZE,
    MAX_UPLOAD_FILES,
    MAX_UPLOAD_SIZE,
    Picture,
    add_media,
    change_media,
    check_primary_and_private,
    check_upload_size,
    delete_media,
    picture_problem,
    read_picture,
    set_primary,
    set_private,
)

__all__ = [
    "MAX_FILE_SIZE",
    "MAX_UPLOAD_FILES",
    "MAX_UPLOAD_SIZE",
    "Picture",
    "add_media",
    "change_media",
    "check_primary_and_private",
    "check_upload_size",
    "delete_media",
    "keep_keys",
    "keep_pictures",
    "key_path",
    "original_path",
    "picture_problem",
    "read_picture",
    "set_primary",
    "set_private",
    "small_path",
]
