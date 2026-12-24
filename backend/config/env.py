"""Read machine settings from `.env` and the environment.

A tiny parser instead of a dependency: the file only holds `KEY=value` lines.
Real environment variables win over `.env`, so CI and tests can override values.
Stdlib only (`shared.sync_folder` included): the `guard_paths` hook imports this module to
find the protected dirs, so the app and the hook always agree on where the real data lives.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from shared.sync_folder import folders_overlap, read_sync_folder

REPO_DIR = Path(__file__).resolve().parents[2]
SIGNING_KEY_FILENAME = "secret_key.txt"
FOLDERS_OVERLAP_MESSAGE = (
    "Thư mục đồng bộ (trong file sync-folder.txt) và thư mục dữ liệu (PV_DATA_DIR) không được "
    "trùng hay nằm trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Xóa file "
    "sync-folder.txt trong thư mục dữ liệu, hoặc sửa PV_DATA_DIR trong file .env, rồi mở lại app."
)
SYNC_FOLDER_UNREADABLE_MESSAGE = (
    "Không đọc được file sync-folder.txt trong thư mục dữ liệu. Đóng chương trình đang mở file "
    "đó rồi mở lại app."
)


def check_folders_apart(data_dir: Path, sync_dir: Path | None) -> None:
    """Refuse equal or nested data and sync folders (resolved, case ignored)."""
    if sync_dir is not None and folders_overlap(data_dir, sync_dir):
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


def is_try_run() -> bool:
    """Whether `scripts/try.cmd` started this process: the real app on data of its own."""
    # The environment only: a line left in `.env` would move the owner's app to an empty vault.
    return os.environ.get("PV_TRY") == "1"


def get(key: str, default: str = "") -> str:
    """The setting `key` of this machine; in a try run always `default`, so that none of the
    owner's settings, secrets included, reaches it."""
    value = default if is_try_run() else os.environ.get(key) or _DOTENV.get(key) or default
    return os.path.expandvars(value)


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def prod_data_dir() -> Path:
    """Where the owner's real data lives (database, media cache, signing key); in a try run, a
    folder of its own, whatever `PV_DATA_DIR` says."""
    if is_try_run():
        return _local_app_data() / "PersonalVault-try"
    return Path(get("PV_DATA_DIR") or _local_app_data() / "PersonalVault")


def prod_key_service() -> str:
    """The key store entry of the sync keys for `prod`."""
    return "PersonalVault-try" if is_try_run() else "PersonalVault"


def stand_in_drive() -> Path | None:
    """The folder a try run takes for Google Drive, so it never looks at a real one."""
    return _local_app_data() / "PersonalVault-try-drive" if is_try_run() else None


def dev_data_dir() -> Path:
    """Data dir for development; never holds real data."""
    return Path(get("PV_DEV_DATA_DIR") or _local_app_data() / "PersonalVault-dev")


def prod_sync_dir() -> Path | None:
    """The real sync folder inside Google Drive for desktop, as the app keeps it; None until
    the owner turns sync on."""
    return read_sync_folder(prod_data_dir())


def dev_sync_dir() -> Path:
    """Sync folder for development; never the real one."""
    return Path(get("PV_DEV_SYNC_DIR") or dev_data_dir() / "sync-folder")


def ideaverse_path() -> Path:
    """The Obsidian vault read by Reader and RAG (read only)."""
    return Path(get("IDEAVERSE_PATH") or Path.home() / "Downloads" / "Ideaverse")


def prod_ideaverse_dir() -> Path | None:
    """The vault `prod` reads; none in a try run, which holds synthetic data only."""
    return None if is_try_run() else ideaverse_path()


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
