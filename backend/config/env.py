"""Read machine settings from `.env` and the environment.

A tiny parser instead of a dependency: the file only holds `KEY=value` lines.
Real environment variables win over `.env`, so CI and tests can override values.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2]
SIGNING_KEY_FILENAME = "secret_key.txt"


def read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip().strip("'\"")
    return values


_DOTENV = read_dotenv(REPO_DIR / ".env")


def get(key: str, default: str = "") -> str:
    value = os.environ.get(key) or _DOTENV.get(key) or default
    return os.path.expandvars(value)


def default_data_dir(name: str) -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / name


def load_or_create_secret_key(data_dir: Path) -> str:
    """Return the machine's Django secret key, creating it on first start.

    Each machine has its own key; it only signs local sessions, so it is never synced.
    """
    from_env = get("PV_SECRET_KEY")
    if from_env:
        return from_env
    key_file = data_dir / SIGNING_KEY_FILENAME
    if key_file.is_file():
        return key_file.read_text(encoding="utf-8").strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(50)
    key_file.write_text(key, encoding="utf-8")
    return key
