"""Image uploads, changes and reading, and the copies kept here.

A package, split by topic; other code imports from here only (`from apps.media import
services`), never from a submodule.
"""

from apps.media.adapters import original_path, small_path
from apps.media.services.copies import keep_pictures
from apps.media.services.pictures import (
    MAX_FILE_SIZE,
    MAX_UPLOAD_FILES,
    MAX_UPLOAD_SIZE,
    Picture,
    add_media,
    check_upload_size,
    delete_media,
    picture_problem,
    read_picture,
    set_primary,
)

__all__ = [
    "MAX_FILE_SIZE",
    "MAX_UPLOAD_FILES",
    "MAX_UPLOAD_SIZE",
    "Picture",
    "add_media",
    "check_upload_size",
    "delete_media",
    "keep_pictures",
    "original_path",
    "picture_problem",
    "read_picture",
    "set_primary",
    "small_path",
]
