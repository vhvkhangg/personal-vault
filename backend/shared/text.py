"""Text helpers (pure functions, no Django)."""

from __future__ import annotations

import unicodedata
from html.parser import HTMLParser


def grouped_integer(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def counted_number(value: int) -> str:
    """How many of something, as the app's sentences write it: "1.200 ảnh"."""
    return f"{value:,}".replace(",", ".")


# Han, Hiragana, Katakana, Hangul (syllables and jamo), CJK punctuation and full-width
# forms: scripts written without spaces between words.
_CJK_RANGES = (
    (0x1100, 0x11FF),
    (0x3000, 0x30FF),
    (0x3130, 0x318F),
    (0x31F0, 0x31FF),
    (0xA960, 0xA97F),
    (0xD7B0, 0xD7FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xAC00, 0xD7AF),
    (0xF900, 0xFAFF),
    (0xFF00, 0xFFEF),
    (0x20000, 0x2FA1F),
    (0x30000, 0x323AF),
)


def clean_multiline(text: str) -> str:
    """Store paragraph text in NFC with LF line endings and no outer whitespace."""
    return unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n").strip()


_BLOCK_TAGS = frozenset(
    {"address", "article", "aside", "blockquote", "br", "div", "dl", "dt", "dd", "footer",
     "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "ol", "p", "pre",
     "section", "table", "td", "th", "tr", "ul"}
)  # fmt: skip
_DROPPED_TAGS = frozenset({"script", "style"})


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROPPED_TAGS:
            self.hidden = tag
        elif tag in _BLOCK_TAGS and self.hidden is None:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == self.hidden:
            self.hidden = None
        elif tag in _BLOCK_TAGS and self.hidden is None:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self.hidden is None:
            self.parts.append(data)


def html_to_text(text: str) -> str:
    parser = _PlainText()
    parser.feed(text)
    parser.close()
    return " ".join(unicodedata.normalize("NFC", "".join(parser.parts)).split())


def normalize_name(text: str) -> str:
    """The form used to compare names (docs/modules/vault.md → Normalisation).

    NFC, case-folded, invisible characters (Unicode C*: zero-width spaces, soft hyphens,
    control characters) removed, punctuation and symbols (P*, S*) turned into spaces,
    whitespace collapsed. Vietnamese diacritics are kept on purpose.
    """
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())
    kept = []
    for char in folded:
        group = unicodedata.category(char)[0]
        if group in "PS" or char.isspace():
            kept.append(" ")
        elif group != "C":
            kept.append(char)
    # NFC again: removing an invisible character can bring a base letter and its accent
    # together.
    return unicodedata.normalize("NFC", " ".join("".join(kept).split()))


def has_letter_or_digit(text: str) -> bool:
    return any(unicodedata.category(char)[0] in "LN" for char in text)


def has_cjk(text: str) -> bool:
    return any(low <= ord(char) <= high for char in text for low, high in _CJK_RANGES)


def capitalize_words(text: str) -> str:
    """First letter of every word in capitals, the rest as typed ("cổ trang" → "Cổ Trang",
    "HE" → "HE", "1v1" → "1v1")."""
    words = unicodedata.normalize("NFC", text).split()
    return " ".join(word[:1].upper() + word[1:] for word in words)


# Vietnamese alphabet: a letter with a breve, circumflex or horn, and đ, is a letter of
# its own that sorts after its base; tone marks only break ties, in the order of
# Vietnamese dictionaries: ngang, huyền, hỏi, ngã, sắc, nặng (owner, 2026-11-26).
_VI_ALPHABET = "aăâbcdđeêfghijklmnoôơpqrstuưvwxyz"
_VI_RANK = {letter: rank for rank, letter in enumerate(_VI_ALPHABET)}
_LETTER_MARKS = {"̆", "̂", "̛"}  # breve, circumflex, horn
_TONE_RANK = {
    "\u0300": 1,
    "\u0309": 2,
    "\u0303": 3,
    "\u0301": 4,
    "\u0323": 5,
}  # huyền hỏi ngã sắc nặng


def vietnamese_sort_key(text: str) -> tuple[tuple[tuple[int, int], ...], tuple[int, ...]]:
    """Sort key for Vietnamese alphabet order: "Dominica" < "Đức" < "Ecuador".

    Primary: letters (with their letter marks) by the Vietnamese alphabet, spaces first,
    digits before letters, anything else after. Secondary: the tone of each letter.
    """
    primary: list[tuple[int, int]] = []
    tones: list[int] = []
    for char in unicodedata.normalize("NFC", text).casefold():
        decomposed = unicodedata.normalize("NFD", char)
        base, marks = decomposed[0], decomposed[1:]
        letter = unicodedata.normalize(
            "NFC", base + "".join(m for m in marks if m in _LETTER_MARKS)
        )
        if letter in _VI_RANK:
            primary.append((2, _VI_RANK[letter]))
            tones.append(max((_TONE_RANK.get(m, 0) for m in marks), default=0))
        elif char.isspace():
            primary.append((0, 0))
        elif char.isdigit():
            primary.append((1, ord(char)))
        else:
            primary.append((3, ord(char)))
    return tuple(primary), tuple(tones)
