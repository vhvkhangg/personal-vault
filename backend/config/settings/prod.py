"""Settings for real use, started by `scripts/start.cmd`. Owner data lives here."""

from __future__ import annotations

from pathlib import Path

from config import env
from config.settings.base import *  # noqa: F403
from config.settings.base import sqlite_database

DATA_DIR = Path(env.get("PV_DATA_DIR") or env.default_data_dir("PersonalVault"))
SECRET_KEY = env.load_or_create_secret_key(DATA_DIR)
DATABASES = {"default": sqlite_database(DATA_DIR / "vault.sqlite3")}
