"""Pure helpers for sync keys, key files and the key ring.

Docs: docs/modules/sync.md → The key (S5a).
Never include a key (or any part of one) in an exception message.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import UTC, datetime
from hashlib import sha256

from shared import sealing

KEY = re.compile(r"pv2-[0-9]{14}-(AGE-SECRET-KEY-1[0-9A-Z]{58})")
KEY_LINE_PREFIX = "Chìa khóa: "
KEY_FILE_PREFIX = "PV-Chia-khoa"
KEY_FILE_SUFFIX = ".txt"
# As many as fit in the 2,560 bytes (UTF-16) that Windows gives one Credential Manager entry.
MAX_RING_KEYS = 13

_KEY_FILE_HEADER = (
    "Đây là chìa khóa của Personal Vault. Nó mở các gói đồng bộ, bản sao lưu và ảnh "
    "trong thư mục này.\n"
    "Đừng xóa hay sửa file này. Ai có file này thì đọc được dữ liệu của bạn.\n"
    "Máy mới hoặc máy hỏng: cài Personal Vault, bật đồng bộ với thư mục này; app tự lấy "
    "chìa khóa ở đây.\n"
    "Có thể có vài file chìa khóa (hai máy bật đồng bộ cùng lúc): giữ tất cả.\n"
    "Không có app: mỗi file .age mở được bằng chương trình age (age-encryption.org). Chép "
    "phần bắt đầu bằng AGE-SECRET-KEY-1 ở dòng cuối vào một file riêng, rồi chạy: age -d -i "
    "<file đó> -o <file mới> <file .age>. Bên trong là gzip: gói đồng bộ là JSON, bản sao lưu "
    "là SQLite. Ảnh trong PV-Media mở bằng khóa ảnh trong PV-Media/keys (cũng mở bằng chìa "
    "khóa này).\n\n"
)


def is_key(text: str) -> bool:
    """The form, and age's own checksum: a letter changed by hand makes it no key."""
    match = KEY.fullmatch(text)
    return match is not None and sealing.is_identity(match[1])


def identity_of(key: str) -> str:
    """The age identity in a key (`is_key`)."""
    return key.split("-", 2)[2]


def make_key(now: datetime) -> str:
    """A new sync key: the UTC time, for the order, and an age identity."""
    return f"pv2-{now.astimezone(UTC):%Y%m%d%H%M%S}-{sealing.new_identity()}"


def ordered(keys: Iterable[str]) -> list[str]:
    """Deduplicate and order keys by their time, then by text."""
    return sorted(set(keys))


def keys_in_file(text: str) -> list[str]:
    """Return every key from 'Chìa khóa: <key>' lines, ordered."""
    found: list[str] = []
    for raw in text.lstrip("\ufeff").splitlines():
        line = unicodedata.normalize("NFC", raw)
        if not line.startswith(KEY_LINE_PREFIX):
            continue
        candidate = line.removeprefix(KEY_LINE_PREFIX).strip()
        if is_key(candidate):
            found.append(candidate)
    return ordered(found)


def key_file_name(key: str, *, long: bool = False) -> str:
    """The day of the key and the first 8 digits of its SHA-256 (all 64 when `long`), which
    give nothing of the key away."""
    if not is_key(key):
        raise ValueError("Not a sync key.")
    day = key.split("-", 2)[1][:8]
    digest = sha256(key.encode("ascii")).hexdigest()
    return f"{KEY_FILE_PREFIX}-{day}-{digest if long else digest[:8]}{KEY_FILE_SUFFIX}"


def key_file_text(key: str) -> str:
    """The content of a key file: fixed Vietnamese instructions, then the key."""
    if not is_key(key):
        raise ValueError("Not a sync key.")
    return f"{_KEY_FILE_HEADER}{KEY_LINE_PREFIX}{key}\n"


def ring_lines(text: str) -> list[str]:
    """The keys of a stored ring; any other line is ignored."""
    return [line for line in text.splitlines() if is_key(line)]


def ring_text(keys: Iterable[str]) -> str:
    """Join keys into a newline-separated ring."""
    return "\n".join(keys)
