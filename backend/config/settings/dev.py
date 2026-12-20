"""Development settings (default for `manage.py`).

Uses a separate data dir so development never touches the owner's real data.
"""

from __future__ import annotations

from config import env
from config.settings.base import *  # noqa: F403
from config.settings.base import ANSWER_MODEL, EMBED_MODEL, sqlite_database

DEBUG = True

DATA_DIR = env.dev_data_dir()
REAL_DATA_DIR = env.prod_data_dir()
SECRET_KEY = env.load_or_create_secret_key(DATA_DIR)
DATABASES = {"default": sqlite_database(DATA_DIR / "vault.sqlite3")}
SYNC_KEY_SERVICE = "PersonalVault-dev"  # never the real passphrase
SYNC_DIR = env.dev_sync_dir()  # never the real Drive folder
IDEAVERSE_DIR = env.ideaverse_path()
OLLAMA_URL = "http://127.0.0.1:11434"
EMBED_MODEL = env.get("PV_EMBED_MODEL", EMBED_MODEL)
ANSWER_MODEL = env.get("PV_ANSWER_MODEL", ANSWER_MODEL)
