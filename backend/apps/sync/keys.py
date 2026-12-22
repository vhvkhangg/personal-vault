"""Pure helpers for generated sync keys, key files and the key ring (no Django).

Docs: docs/modules/sync.md → The key (S5a).
Never include a key (or any part of one) in an exception message.
"""

from __future__ import annotations

import base64
import re
import secrets
import unicodedata
from collections.abc import Iterable
from datetime import UTC, datetime

KEY = re.compile(r"pv1-([0-9]{14})-([A-Z2-7]{52})")
KEY_LINE_PREFIX = "Chìa khóa: "
KEY_FILE_PREFIX = "PV-Chia-khoa"
KEY_FILE_SUFFIX = ".txt"
MAX_RING_KEYS = 15

_KEY_FILE_HEADER = (
    "Đây là chìa khóa của Personal Vault. Nó mở các gói đồng bộ, bản sao lưu và ảnh "
    "trong thư mục này.\n"
    "Đừng xóa hay sửa file này. Ai có file này thì đọc được dữ liệu của bạn.\n"
    "Máy mới hoặc máy hỏng: cài Personal Vault, bật đồng bộ với thư mục này; app tự lấy "
    "chìa khóa ở đây.\n"
    "Có thể có vài file chìa khóa (hai máy bật đồng bộ cùng lúc): giữ tất cả.\n"
    "Không có app: mỗi file .age mở được bằng chương trình age (age-encryption.org), dùng "
    "chìa khóa làm passphrase. Bên trong là gzip: gói đồng bộ là JSON, bản sao lưu là "
    "SQLite. Ảnh trong PV-Media mở bằng khóa ảnh trong PV-Media/keys (cũng mở bằng chìa "
    "khóa này).\n\n"
)


def is_generated(key: str) -> bool:
    return KEY.fullmatch(key) is not None


def has_generated(lines: Iterable[str]) -> bool:
    """Whether any line is a generated key (an old passphrase line does not count)."""
    return any(is_generated(line) for line in lines)


def make_key(now: datetime) -> str:
    """Create a generated sync key with UTC timestamp and 256 random bits (base32, no padding)."""
    stamp = now.astimezone(UTC).strftime("%Y%m%d%H%M%S")
    token = base64.b32encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    return f"pv1-{stamp}-{token}"


def _sort_key(key: str) -> tuple[int, str, str]:
    match = KEY.fullmatch(key)
    if match is None:
        return (0, "", key)
    return (1, match.group(1), key)


def ordered(keys: Iterable[str]) -> list[str]:
    """Deduplicate and order keys: non-generated lines first, then by embedded time, then text."""
    unique = {key for key in keys if key}
    return sorted(unique, key=_sort_key)


def keys_in_file(text: str) -> list[str]:
    """Return every well-formed generated key from 'Chìa khóa: <key>' lines, ordered."""
    found: list[str] = []
    for raw in text.lstrip("\ufeff").splitlines():
        line = unicodedata.normalize("NFC", raw)
        if not line.startswith(KEY_LINE_PREFIX):
            continue
        candidate = line.removeprefix(KEY_LINE_PREFIX).strip()
        if KEY.fullmatch(candidate):
            found.append(candidate)
    return ordered(found)


def key_file_name(key: str, *, long: bool = False) -> str:
    """Filename for one generated key: date + first 8 random chars (or all 52 when `long`)."""
    match = KEY.fullmatch(key)
    if match is None:
        raise ValueError("Not a generated sync key.")
    day = match.group(1)[:8]
    token = match.group(2) if long else match.group(2)[:8]
    return f"{KEY_FILE_PREFIX}-{day}-{token}{KEY_FILE_SUFFIX}"


def key_file_text(key: str) -> str:
    """UTF-8 content for a generated key file: fixed Vietnamese instructions then the key."""
    if KEY.fullmatch(key) is None:
        raise ValueError("Not a generated sync key.")
    return f"{_KEY_FILE_HEADER}{KEY_LINE_PREFIX}{key}\n"


def ring_lines(text: str) -> list[str]:
    """Split a stored ring into its non-empty lines without altering spaces on any line."""
    return [line for line in text.replace("\r\n", "\n").split("\n") if line]


def ring_text(keys: Iterable[str]) -> str:
    """Join keys into a newline-separated ring, keeping each line verbatim."""
    return "\n".join(key for key in keys if key)
