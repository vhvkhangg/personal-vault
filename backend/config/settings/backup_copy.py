"""Settings of the child process that reads one backup and ends (docs/modules/sync.md → Looking
into a backup (S9a)): its database is in memory, and it knows no data dir, folder, key or service.

Never import `config.env` here: it reads the owner's `.env` and knows where their data is."""

from __future__ import annotations

import secrets
from pathlib import Path

from config.settings.base import *  # noqa: F403

BACKUP_COPY = True  # only with it does `read_backup_copy` load a backup over its database

# Not a name Windows allows: nothing is there, and nothing can make it.
DATA_DIR = Path("<no data dir>")
REAL_DATA_DIR = DATA_DIR
SECRET_KEY = secrets.token_urlsafe(50)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
        # Large sorts and table rebuilds would go to plain files in the temp folder.
        "OPTIONS": {"init_command": "PRAGMA temp_store=MEMORY;"},
    }
}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": True,
    "handlers": {"nowhere": {"class": "logging.NullHandler"}},
    "root": {"handlers": ["nowhere"]},
}
