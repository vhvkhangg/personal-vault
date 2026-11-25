"""Text helpers (pure functions, no Django)."""

from __future__ import annotations

import unicodedata

# Han, Hiragana, Katakana, Hangul (syllables and jamo), CJK punctuation and full-width
# forms: scripts written without spaces between words.
_CJK_RANGES = (
    (0x1100, 0x11FF),
    (0x3000, 0x30FF),
    (0x3130, 0x318F),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
    (0xFF00, 0xFFEF),
    (0x20000, 0x2FA1F),
)


def normalize_name(text: str) -> str:
    """The form used to compare names (docs/modules/vault.md → Normalisation).

    NFC, case-folded, punctuation and symbols (Unicode P* and S*) turned into spaces,
    whitespace collapsed. Vietnamese diacritics are kept on purpose.
    """
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    spaced = "".join(" " if unicodedata.category(char)[0] in "PS" else char for char in folded)
    return " ".join(spaced.split())


def has_cjk(text: str) -> bool:
    return any(low <= ord(char) <= high for char in text for low, high in _CJK_RANGES)
