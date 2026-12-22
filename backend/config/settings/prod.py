"""Settings for real use, started by `scripts/start.cmd`. Owner data lives here."""

from __future__ import annotations

from config import env
from config.settings.base import *  # noqa: F403
from config.settings.base import ANSWER_MODEL, EMBED_MODEL, sqlite_database

DATA_DIR = env.prod_data_dir()
REAL_DATA_DIR = DATA_DIR
# `SYNC_DIR` stays None: the app keeps the real Drive folder itself (sync-folder.txt).
try:
    env.check_folders_apart(DATA_DIR, env.prod_sync_dir())
except OSError:
    raise SystemExit(env.SYNC_FOLDER_UNREADABLE_MESSAGE) from None
except ValueError as error:
    raise SystemExit(str(error)) from None
SECRET_KEY = env.load_or_create_secret_key(DATA_DIR)
DATABASES = {"default": sqlite_database(DATA_DIR / "vault.sqlite3")}
SYNC_KEY_SERVICE = "PersonalVault"  # the real sync keys
SYNC_AUTOMATIC = True  # the real app syncs by itself
IDEAVERSE_DIR = env.ideaverse_path()
OLLAMA_URL = "http://127.0.0.1:11434"
EMBED_MODEL = env.get("PV_EMBED_MODEL", EMBED_MODEL)
ANSWER_MODEL = env.get("PV_ANSWER_MODEL", ANSWER_MODEL)
