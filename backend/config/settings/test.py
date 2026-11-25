"""Test settings: temporary data dir, fast hashing, no real data reachable."""

from __future__ import annotations

import tempfile
from pathlib import Path

from config.settings.base import *  # noqa: F403
from config.settings.base import sqlite_database

DATA_DIR = Path(tempfile.mkdtemp(prefix="pv-test-"))
SECRET_KEY = "test-only-secret-key-not-used-anywhere-else"  # noqa: S105
DATABASES = {"default": sqlite_database(DATA_DIR / "test.sqlite3")}
# Argon2 is slow by design; tests use a fast hasher. Real hashing is set in base.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
