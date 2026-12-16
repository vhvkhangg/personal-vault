"""Settings for real use, started by `scripts/start.cmd`. Owner data lives here."""

from __future__ import annotations

from config import env
from config.settings.base import *  # noqa: F403
from config.settings.base import sqlite_database

DATA_DIR = env.prod_data_dir()
SECRET_KEY = env.load_or_create_secret_key(DATA_DIR)
DATABASES = {"default": sqlite_database(DATA_DIR / "vault.sqlite3")}
SYNC_KEY_SERVICE = "PersonalVault"  # the real passphrase
SYNC_DIR = env.prod_sync_dir()  # the real Drive folder, from the owner settings
SYNC_AUTOMATIC = True  # the real app syncs by itself
IDEAVERSE_DIR = env.ideaverse_path()
OLLAMA_URL = "http://127.0.0.1:11434"
