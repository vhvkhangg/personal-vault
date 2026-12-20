"""Test settings: temporary data dir, fast hashing, no real data reachable."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from config.settings.base import *  # noqa: F403
from config.settings.base import sqlite_database

# Fixed path, not created here: settings are imported by many tools and must not
# leave a new temp dir behind each time. The test database itself is in memory.
DATA_DIR = Path(tempfile.gettempdir()) / "pv-test"
REAL_DATA_DIR = DATA_DIR / "real-data-placeholder"
SECRET_KEY = "test-only-secret-key-not-used-anywhere-else"  # noqa: S105
DATABASES = {"default": sqlite_database(Path(":memory:"))}
# Argon2 is slow by design; tests use a fast hasher. Real hashing is set in base.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Test-only app: entries with text fields and endpoints for the canary scan
# (backend/tests/canary). Never installed outside tests.
INSTALLED_APPS = [*INSTALLED_APPS, "tests.canary.testapp"]  # noqa: F405

# Tests never reach the real Windows Credential Manager: any use outside a fake key store
# fails loudly (keyring reads this when it first picks a backend).
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
SYNC_KEY_SERVICE = "PersonalVault-test"
