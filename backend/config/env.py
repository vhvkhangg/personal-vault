"""Read machine settings from `.env` and the environment.

A tiny parser instead of a dependency: the file only holds `KEY=value` lines.
Real environment variables win over `.env`, so CI and tests can override values.
Stdlib only: the `guard_paths` hook imports this module to find the protected dirs, so
the app and the hook always agree on where the real data lives.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2]
SIGNING_KEY_FILENAME = "secret_key.txt"
FOLDERS_OVERLAP_MESSAGE = (
    "Thư mục đồng bộ (PV_SYNC_DIR) và thư mục dữ liệu (PV_DATA_DIR) không được trùng hay nằm "
    "trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Sửa file .env rồi mở lại app."
)


def _folder_parts(path: Path) -> tuple[str, ...]:
    resolved = path.resolve(strict=False)
    return tuple(part.casefold() for part in resolved.parts)


def check_folders_apart(data_dir: Path, sync_dir: Path | None) -> None:
    """Refuse equal or nested data and sync folders (resolved, case ignored)."""
    if sync_dir is None:
        return
    data_parts = _folder_parts(data_dir)
    sync_parts = _folder_parts(sync_dir)
    if (
        data_parts == sync_parts
        or data_parts[: len(sync_parts)] == sync_parts
        or sync_parts[: len(data_parts)] == data_parts
    ):
        raise ValueError(FOLDERS_OVERLAP_MESSAGE)


def read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    # utf-8-sig: Notepad may save a BOM, which would otherwise hide the first key.
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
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


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def prod_data_dir() -> Path:
    """Where the owner's real data lives (database, media cache, signing key)."""
    return Path(get("PV_DATA_DIR") or _local_app_data() / "PersonalVault")


def dev_data_dir() -> Path:
    """Data dir for development; never holds real data."""
    return Path(get("PV_DEV_DATA_DIR") or _local_app_data() / "PersonalVault-dev")


def prod_sync_dir() -> Path | None:
    """The real sync folder inside Google Drive for desktop; None until the owner sets it."""
    value = get("PV_SYNC_DIR")
    return Path(value) if value else None


def dev_sync_dir() -> Path:
    """Sync folder for development; never the real one."""
    return Path(get("PV_DEV_SYNC_DIR") or dev_data_dir() / "sync-folder")


def ideaverse_path() -> Path:
    """The Obsidian vault read by Reader and RAG (read only)."""
    return Path(get("IDEAVERSE_PATH") or Path.home() / "Downloads" / "Ideaverse")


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
