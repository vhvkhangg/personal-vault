"""Settings shared by every environment. Has no side effects.

Each leaf module (`prod`, `dev`, `test`) sets `DATA_DIR`, `SECRET_KEY` and `DATABASES`,
so importing this file never touches a data dir. Data lives outside the repo (ADR-0006).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[2]

DEBUG = False
# The app is reachable from this machine only (brief §12).
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

# Plaintext uploads must stay in memory. The media guard rejects oversized requests
# before the upload handler can silently drop their files.
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]
FILE_UPLOAD_MAX_MEMORY_SIZE = 200 * 1024 * 1024
# Pasting an oversized AI summary (> 2 MB) must reach the view's own Vietnamese error
# instead of Django's bare 400 RequestDataTooBig (default is 2.5 MB).
DATA_UPLOAD_MAX_MEMORY_SIZE = 8 * 1024 * 1024
# A full confirmation posts up to 1,000 checkboxes, CSRF, action, confirmation and pv_state
# (one field more than Django's for 1,000 rows).
DATA_UPLOAD_MAX_NUMBER_FIELDS = 1004
DATA_UPLOAD_MAX_NUMBER_FILES = 1000

INSTALLED_APPS = [
    # Before django.contrib.admin so their admin templates are used: users
    # admin/base_site.html (lock button), portability admin/index.html (export box).
    "apps.users",
    "apps.portability",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "ninja",
    "apps.vault",
    "apps.fiction",
    "apps.film",
    "apps.people",
    "apps.finance",
    "apps.knowledge",
    "apps.location",
    "apps.feed",
    "apps.collection",
    "apps.media",
    "apps.sync",
    "apps.reader",
    "apps.assistant",
]

IDEAVERSE_DIR: Path | None = None

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "apps.media.middleware.MediaUploadLimitMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.users.middleware.PrivacyModeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]


def sqlite_database(path: Path) -> dict[str, Any]:
    return {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": path,
        "OPTIONS": {
            # WAL lets reads continue during a write; IMMEDIATE avoids "database is
            # locked" upgrades inside transactions.
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
            "transaction_mode": "IMMEDIATE",
            "timeout": 20,
        },
    }


AUTH_USER_MODEL = "users.User"
OLLAMA_URL: str | None = None
EMBED_MODEL = "bge-m3"
ANSWER_MODEL = "qwen3.5:4b"
LOGIN_URL = "admin:login"
# Every login (admin and API) goes through the login limit (docs/modules/users.md).
AUTHENTICATION_BACKENDS = ["apps.users.auth.ThrottledModelBackend"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
# A message made with the PIN shows only with the PIN (docs/privacy.md → Mode of a request).
MESSAGE_STORAGE = "apps.users.message_storage.PinFallbackStorage"

LANGUAGE_CODE = "vi"
LOCALE_PATHS = [BACKEND_DIR / "locale"]
FORMAT_MODULE_PATH = "config.formats"
TIME_ZONE = "Asia/Ho_Chi_Minh"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
# Serve static files straight from app folders: nothing is collected into the repo or
# the data dir.
WHITENOISE_USE_FINDERS = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "strip_callback_query": {"()": "config.logging.StripCallbackQueryFilter"},
    },
    "formatters": {
        "django.server": {
            "()": "django.utils.log.ServerFormatter",
            "format": "[{server_time}] {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
        "django.server": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "django.server",
        },
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    # SQL logging would print parameters (titles of NSFW records); keep it off.
    "loggers": {
        "django.db.backends": {"level": "WARNING"},
        "django.server": {
            "handlers": ["django.server"],
            "level": "INFO",
            "propagate": False,
            "filters": ["strip_callback_query"],
        },
    },
}

# The Windows Credential Manager entry that holds the sync keys
# (docs/modules/sync.md → Slice 2). Only `prod` names the real one; any other settings
# module that forgets to set it gets an entry of its own, never the real sync keys.
SYNC_KEY_SERVICE = "PersonalVault-unset"

# A fixed folder that holds `PV-Sync` (docs/modules/sync.md → Turning on from the page).
# None, as in `prod`: the app keeps the folder the owner chose in the data dir. `dev` has
# its own fixed one; tests set a temp dir where they need one.
SYNC_DIR: Path | None = None

# Set by `prod` in a try run (`scripts/try.cmd`): the only place looked at for Google Drive.
STAND_IN_DRIVE: Path | None = None

# Sync by itself at start and every 15 minutes (docs/modules/sync.md → Slice 4): only
# `prod` turns it on; development and tests sync on the button or the command.
SYNC_AUTOMATIC = False
