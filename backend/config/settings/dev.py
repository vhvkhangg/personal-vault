"""Development settings (default for `manage.py`).

Uses a separate data dir so development never touches the owner's real data.
"""

from __future__ import annotations

from pathlib import Path

from config import env
from config.settings.base import *  # noqa: F403
from config.settings.base import sqlite_database

DEBUG = True

DATA_DIR = Path(env.get("PV_DEV_DATA_DIR") or env.default_data_dir("PersonalVault-dev"))
SECRET_KEY = env.load_or_create_secret_key(DATA_DIR)
DATABASES = {"default": sqlite_database(DATA_DIR / "vault.sqlite3")}
