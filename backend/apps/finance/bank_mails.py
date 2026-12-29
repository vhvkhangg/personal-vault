"""Pure bank e-mail reader (no models beyond choices, no DB, no network)."""

from __future__ import annotations

import email
import email.policy
import logging
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from email.headerregistry import AddressHeader
from email.message import EmailMessage
from html.parser import HTMLParser
from itertools import islice
from typing import Protocol
from zoneinfo import ZoneInfo

from apps.finance.models import NOTE_MAX_LENGTH, BankMailKind, MailProblem
from shared.money import AmountOutOfRange, InvalidAmount, parse_amount

logger = logging.getLogger(__name__)

VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SUBJECT_MAX_LENGTH = 200
PAYEE_MAX_LENGTH = 200
CONTENT_MAX_LENGTH = 500
REFERENCE_MAX_LENGTH = 64
PAID_FROM_MAX_LENGTH = 100

_MAX_RAW_BYTES = 5 * 1024 * 1024
_MAX_HEADER_BYTES = 8 * 1024
_MAX_BOUNDARY_LINES = 200
_LABEL_MAX_LENGTH = 200
_MIN_MAIL_YEAR = 2000
_GOOGLE_AUTHSERV = "mx.google.com"
_SUCCESS_STATUS = "giao dịch thành công"
_OPTIONAL_SUCCESS_STATUSES = frozenset({_SUCCESS_STATUS, "thành công"})
_MB_BILL_PAYEE_NAME = "Thanh toán hóa đơn"
_BILL_GENERIC_CONTENT = "thanh toan hoa don"
_MOMO_WALLET_SOURCE = "ví momo"
_MOMO_TRANSFER_PHRASE = "chuyển tiền"
_ALLOWED_CTE = frozenset({"", "7bit", "8bit", "binary", "quoted-printable", "base64"})
_ALLOWED_CHARSETS = frozenset({"utf-8", "us-ascii", "iso-8859-1", "windows-1252", "windows-1258"})
_BLOCK_TAGS = frozenset({"td", "th", "div", "p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"})
_CELL_TAGS = frozenset({"td", "th", "div"})
_SKIP_TAGS = frozenset({"script", "style", "title"})

_WATCHED_HEADER = re.compile(
    rb"(?:^|(?<=\n)|(?<=\r))"
    rb"(?:content-type|content-disposition|content-transfer-encoding"
    rb"|from|subject|authentication-results)[ \t]*+:"
    rb"[^\r\n]*+(?:(?:\r\n|\r|\n)[ \t][^\r\n]*+)*+",
    re.IGNORECASE,
)
_BOUNDARY_LINE = re.compile(rb"(?:^|[\r\n])--(?!>)")
_HEADER_FOLD = re.compile(r"(?:\r\n|\r|\n)(?=[ \t])")
_EQUALS_SPACE = re.compile(r"\s*=\s*")
_DATE_DMY = re.compile(
    r"(?P<day>[0-9]{2})-(?P<month>[0-9]{2})-(?P<year>[0-9]{4}) "
    r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
)
_DATE_YMD = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2}) "
    r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
)
_COMMA_INT = r"(?:0|[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)"
_DOT_INT = r"(?:[1-9][0-9]{0,2}(?:\.[0-9]{3})+|[1-9][0-9]*)"
_MB_TRANSFER_AMOUNT = re.compile(rf"\(([A-Z]{{3}})\) ({_COMMA_INT})(?:\.([0-9]+))?")
_MB_TRANSFER_ACCOUNT = re.compile(r".+ - ([0-9]{4,}) \(([A-Z]{3})\)")
_MB_ACCOUNT_CODE = r"[A-Za-z]*[0-9][A-Za-z0-9]*"
_MB_BILL_CODE = re.compile(_MB_ACCOUNT_CODE)
_MB_TRANSFER_PAYEE = re.compile(rf"(.+) - {_MB_ACCOUNT_CODE}(?: \([^()\s](?:[^()]*[^()\s])?\))?")
_MB_CARD_AMOUNT = re.compile(rf"-({_COMMA_INT})(?:\.([0-9]+))? ([A-Z]{{3}})")
_MB_CARD_NUMBER = re.compile(r"[0-9]{6}[.*]+([0-9]{4})")
_MOMO_AMOUNT = re.compile(_DOT_INT)


@dataclass(frozen=True)
class ReadMail:
    kind: BankMailKind
    problem: MailProblem = MailProblem.NONE
    is_other: bool = False
    subject: str = field(default="", repr=False)
    occurred_at: datetime | None = None
    amount_text: str = field(default="", repr=False)
    currency_code: str = ""
    payee: str = field(default="", repr=False)
    content: str = field(default="", repr=False)
    reference: str = field(default="", repr=False)
    tail: str = ""
    paid_from: str = field(default="", repr=False)
    payee_name: str = field(default="", repr=False)


def _clean_text(text: str) -> str:
    """Remove format/control characters and surrogates, normalise to NFC and collapse spaces."""
    filtered = "".join(
        ch
        for ch in text
        if unicodedata.category(ch) not in {"Cf", "Cs"}
        and (ch.isspace() or unicodedata.category(ch) != "Cc")
    )
    return " ".join(unicodedata.normalize("NFC", filtered).split())


def payee_key(payee: str) -> str:
    """Canonical form used to compare payees: NFC, casefold, single spaces (keeps signs)."""
    return unicodedata.normalize("NFC", " ".join(_clean_text(payee).casefold().split()))


def payee_name(kind: BankMailKind | str, payee: str) -> str:
    """Owner-facing payee name: for MB transfers, strips the trailing account number."""
    cleaned = _clean_text(payee)
    if kind == BankMailKind.MB_TRANSFER:
        match = _MB_TRANSFER_PAYEE.fullmatch(cleaned)
        return match.group(1).strip() if match is not None else ""
    return cleaned


def mail_note(kind: BankMailKind | str, payee: str, content: str) -> str:
    """Transaction note derived from a mail: 'Nơi nhận · nội dung', at most 200 characters."""
    parts = [part for part in (payee_name(kind, payee), _clean_text(content)) if part]
    return " · ".join(parts)[:NOTE_MAX_LENGTH].strip()


def is_momo_transfer(kind: BankMailKind | str, payee: str) -> bool:
    """Whether a MoMo mail is a person-to-person transfer that must always wait."""
    return kind == BankMailKind.MOMO and _MOMO_TRANSFER_PHRASE in payee_key(payee)


def _label_key(text: str) -> str:
    return unicodedata.normalize("NFC", _clean_text(text).casefold())


def _unaccented_key(text: str) -> str:
    """Fold case, spaces, accents and đ/Đ so generic bill content can be recognised."""
    decomposed = unicodedata.normalize("NFD", _clean_text(text).casefold())
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d")


_STATUS_LABEL = _label_key("Tình trạng")
_PAYEE_LABEL = _label_key("Người thụ hưởng")
_BILL_TRANSACTION_TYPE = _label_key(_MB_BILL_PAYEE_NAME)


def _stripped_label_key(text: str) -> str:
    """Normalised label key with at most one trailing colon removed."""
    # Pieces come out of _PieceParser cleaned, so no real label exceeds _LABEL_MAX_LENGTH.
    if len(text) > _LABEL_MAX_LENGTH:
        return ""
    key = _label_key(text)
    return key[:-1].rstrip() if key.endswith(":") else key


def _piece_matches_label(piece: str, target: str) -> bool:
    return (
        _stripped_label_key(piece) == target
        or _stripped_label_key(piece.partition("\n")[0]) == target
    )


def _labelled_index(pieces: Sequence[str], label: str) -> int | None:
    target = _label_key(label)
    matches = [idx for idx, piece in enumerate(pieces) if _piece_matches_label(piece, target)]
    if len(matches) != 1 or "\n" in pieces[matches[0]] or matches[0] + 1 >= len(pieces):
        return None
    return matches[0] + 1


def labelled(pieces: Sequence[str], label: str) -> str | None:
    """Return the piece right after `label` when `label` appears once without line breaks."""
    idx = _labelled_index(pieces, label)
    return None if idx is None else pieces[idx]


def _next_non_empty(pieces: Sequence[str], after: int) -> str:
    for piece in pieces[after + 1 :]:
        if piece:
            return piece
    return ""


def _required_value(pieces: Sequence[str], label: str, *, labels: frozenset[str]) -> str | None:
    idx = _labelled_index(pieces, label)
    if idx is None:
        return None
    value = pieces[idx]
    if not value or "\n" in value or _stripped_label_key(value) in labels:
        return None
    if _next_non_empty(pieces, idx)[:1] in {".", ","}:
        return None
    return value


def _optional_content(pieces: Sequence[str], label: str, *, labels: frozenset[str]) -> str | None:
    value = labelled(pieces, label)
    if value is None:
        return None
    cleaned = _clean_text(value)
    if cleaned and _stripped_label_key(cleaned) in labels:
        return None
    return cleaned


def _optional_status_ok(pieces: Sequence[str], *, labels: frozenset[str]) -> bool:
    """When 'Tình trạng' is present on a card or MoMo mail, it must appear once and be success."""
    matches = [
        idx for idx, piece in enumerate(pieces) if _piece_matches_label(piece, _STATUS_LABEL)
    ]
    if not matches:
        return True
    if len(matches) != 1 or "\n" in pieces[matches[0]] or matches[0] + 1 >= len(pieces):
        return False
    value_idx = matches[0] + 1
    value = pieces[value_idx]
    if not value or "\n" in value or _stripped_label_key(value) in labels:
        return False
    if _next_non_empty(pieces, value_idx)[:1] in {".", ","}:
        return False
    return _label_key(value) in _OPTIONAL_SUCCESS_STATUSES


class _PieceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pieces: list[str] = []
        self._segments: list[str] = []
        self._current: list[str] = []
        self._hidden: str | None = None
        self._open_cell: str | None = None

    def _push_segment(self) -> None:
        if not self._current:
            return
        cleaned = _clean_text("".join(self._current))
        self._current.clear()
        if cleaned:
            self._segments.append(cleaned)

    def _flush(self) -> None:
        self._push_segment()
        if not self._segments:
            return
        self.pieces.append("\n".join(self._segments))
        self._segments.clear()
        self._open_cell = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._hidden is not None:
            return
        if tag in _SKIP_TAGS:
            self._flush()
            self._hidden = tag
        elif tag == "br":
            self._push_segment()
        elif tag in _BLOCK_TAGS:
            self._flush()
            if tag in _CELL_TAGS:
                self._open_cell = tag

    def handle_endtag(self, tag: str) -> None:
        if self._hidden is not None:
            if tag == self._hidden:
                self._hidden = None
            return
        if tag == "br":
            self._push_segment()
        elif tag in _BLOCK_TAGS:
            self._flush()
            if tag in _CELL_TAGS:
                if self._open_cell == tag:
                    self.pieces.append("")
                self._open_cell = None

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._hidden is not None:
            return
        if tag == "br":
            self._push_segment()
        elif tag in _BLOCK_TAGS:
            self._flush()
            if tag in _CELL_TAGS:
                self.pieces.append("")
                self._open_cell = None
        elif tag in _SKIP_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._hidden is None:
            self._current.append(data)

    def finish(self) -> list[str]:
        self._flush()
        return self.pieces


def _html_pieces(raw_html: str) -> list[str]:
    parser = _PieceParser()
    parser.feed(raw_html)
    parser.close()
    return parser.finish()


def _parse_datetime(text: str, pattern: re.Pattern[str]) -> datetime | None:
    match = pattern.fullmatch(text)
    if match is None:
        return None
    year = int(match.group("year"))
    if year < _MIN_MAIL_YEAR:
        return None
    try:
        return datetime(
            year,
            int(match.group("month")),
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            int(match.group("second")),
            tzinfo=VIETNAM_TZ,
        )
    except ValueError:
        return None


def _normalize_amount(
    whole: str,
    fraction: str,
    *,
    currency: str,
    minor_units: Mapping[str, int],
) -> str | None:
    decimals = minor_units.get(currency)
    if decimals is None:
        return None
    if len(fraction) > max(decimals, 2):
        return None
    if fraction and all(ch == "0" for ch in fraction):
        fraction = ""
    if len(fraction) > decimals:
        return None
    if fraction:
        fraction = fraction.ljust(decimals, "0")
    plain = f"{whole}.{fraction}" if fraction else whole
    try:
        minor_value = parse_amount(plain, minor_units=decimals)
    except InvalidAmount, AmountOutOfRange:
        return None
    return plain if minor_value > 0 else None


# Pattern: Strategy / Registry — one MailReader per (sender address, normalized subject).
class MailReader(Protocol):
    kind: BankMailKind

    def parse(
        self,
        pieces: Sequence[str],
        *,
        minor_units: Mapping[str, int],
    ) -> ReadMail | None: ...


def _bill_content(code: str, mail_content: str) -> str:
    base = f"Mã khách hàng {code}"
    if mail_content and _unaccented_key(mail_content) != _BILL_GENERIC_CONTENT:
        return f"{base} · {mail_content}"
    return base


class _MbTransferReader:
    kind = BankMailKind.MB_TRANSFER
    _LABELS = frozenset(
        _label_key(name)
        for name in (
            "Tình trạng",
            "Ngày, giờ giao dịch",
            "Số tiền giao dịch",
            "Người thụ hưởng",
            "Loại giao dịch",
            "Mã khách hàng",
            "Nội dung chuyển tiền",
            "Cách thức lệnh",
            "Ngày nhập lệnh",
            "Thời gian",
            "Số tham chiếu",
            "Tài khoản trích nợ",
        )
    )

    def _read_payee(self, pieces: Sequence[str]) -> tuple[str, str | None] | None:
        if any(_piece_matches_label(piece, _PAYEE_LABEL) for piece in pieces):
            payee = _required_value(pieces, "Người thụ hưởng", labels=self._LABELS)
            return None if payee is None else (payee, None)
        tx_type = _required_value(pieces, "Loại giao dịch", labels=self._LABELS)
        if tx_type is None or _label_key(tx_type) != _BILL_TRANSACTION_TYPE:
            return None
        code = _required_value(pieces, "Mã khách hàng", labels=self._LABELS)
        if code is None or _MB_BILL_CODE.fullmatch(code) is None:
            return None
        return f"{_MB_BILL_PAYEE_NAME} - {code}", code

    def parse(self, pieces: Sequence[str], *, minor_units: Mapping[str, int]) -> ReadMail | None:
        status = _required_value(pieces, "Tình trạng", labels=self._LABELS)
        if status is None or _label_key(status) != _SUCCESS_STATUS:
            return None
        raw_date = _required_value(pieces, "Ngày, giờ giao dịch", labels=self._LABELS)
        raw_amount = _required_value(pieces, "Số tiền giao dịch", labels=self._LABELS)
        payee_info = self._read_payee(pieces)
        content = _optional_content(pieces, "Nội dung chuyển tiền", labels=self._LABELS)
        reference = _required_value(pieces, "Số tham chiếu", labels=self._LABELS)
        raw_account = _required_value(pieces, "Tài khoản trích nợ", labels=self._LABELS)
        if (
            raw_date is None
            or raw_amount is None
            or payee_info is None
            or content is None
            or reference is None
            or raw_account is None
        ):
            return None
        payee, bill_code = payee_info
        if len(payee) > PAYEE_MAX_LENGTH or len(reference) > REFERENCE_MAX_LENGTH:
            return None

        occurred_at = _parse_datetime(raw_date, _DATE_DMY)
        amount_match = _MB_TRANSFER_AMOUNT.fullmatch(raw_amount)
        account_match = _MB_TRANSFER_ACCOUNT.fullmatch(raw_account)
        payee_match = _MB_TRANSFER_PAYEE.fullmatch(payee)
        if not (occurred_at and amount_match and account_match and payee_match):
            return None

        currency_code = amount_match.group(1)
        if account_match.group(2) != currency_code:
            return None
        amount_text = _normalize_amount(
            amount_match.group(2).replace(",", ""),
            amount_match.group(3) or "",
            currency=currency_code,
            minor_units=minor_units,
        )
        short_payee = payee_name(self.kind, payee)
        if amount_text is None or not short_payee:
            return None

        if bill_code is not None:
            content = _bill_content(bill_code, content)

        return ReadMail(
            kind=self.kind,
            occurred_at=occurred_at,
            amount_text=amount_text,
            currency_code=currency_code,
            payee=payee,
            content=content[:CONTENT_MAX_LENGTH],
            reference=reference,
            tail=account_match.group(1)[-4:],
            payee_name=short_payee,
        )


class _MbCardReader:
    kind = BankMailKind.MB_CARD
    _LABELS = frozenset(
        _label_key(name)
        for name in (
            "Tình trạng",
            "Ngày, giờ giao dịch",
            "Giao dịch gần nhất",
            "Nội dung",
            "Thông tin thẻ",
        )
    )

    def parse(self, pieces: Sequence[str], *, minor_units: Mapping[str, int]) -> ReadMail | None:
        if not _optional_status_ok(pieces, labels=self._LABELS):
            return None
        raw_date = _required_value(pieces, "Ngày, giờ giao dịch", labels=self._LABELS)
        raw_amount = _required_value(pieces, "Giao dịch gần nhất", labels=self._LABELS)
        payee = _required_value(pieces, "Nội dung", labels=self._LABELS)
        raw_card = _required_value(pieces, "Thông tin thẻ", labels=self._LABELS)
        if raw_date is None or raw_amount is None or payee is None or raw_card is None:
            return None
        if len(payee) > PAYEE_MAX_LENGTH:
            return None

        occurred_at = _parse_datetime(raw_date, _DATE_YMD)
        amount_match = _MB_CARD_AMOUNT.fullmatch(raw_amount)
        card_match = _MB_CARD_NUMBER.fullmatch(raw_card)
        if not (occurred_at and amount_match and card_match):
            return None

        currency_code = amount_match.group(3)
        amount_text = _normalize_amount(
            amount_match.group(1).replace(",", ""),
            amount_match.group(2) or "",
            currency=currency_code,
            minor_units=minor_units,
        )
        if amount_text is None:
            return None

        return ReadMail(
            kind=self.kind,
            occurred_at=occurred_at,
            amount_text=amount_text,
            currency_code=currency_code,
            payee=payee,
            tail=card_match.group(1),
            payee_name=payee_name(self.kind, payee),
        )


class _MomoReader:
    kind = BankMailKind.MOMO
    _LABELS = frozenset(
        _label_key(name)
        for name in (
            "Tình trạng",
            "Thời gian",
            "Tổng cộng",
            "Dịch vụ",
            "Mã giao dịch",
            "Nguồn tiền",
        )
    )

    def parse(self, pieces: Sequence[str], *, minor_units: Mapping[str, int]) -> ReadMail | None:
        if not _optional_status_ok(pieces, labels=self._LABELS):
            return None
        raw_date = _required_value(pieces, "Thời gian", labels=self._LABELS)
        raw_amount = _required_value(pieces, "Tổng cộng", labels=self._LABELS)
        payee = _required_value(pieces, "Dịch vụ", labels=self._LABELS)
        reference = _required_value(pieces, "Mã giao dịch", labels=self._LABELS)
        paid_from = _required_value(pieces, "Nguồn tiền", labels=self._LABELS)
        if (
            raw_date is None
            or raw_amount is None
            or payee is None
            or reference is None
            or paid_from is None
        ):
            return None
        if (
            len(payee) > PAYEE_MAX_LENGTH
            or len(reference) > REFERENCE_MAX_LENGTH
            or len(paid_from) > PAID_FROM_MAX_LENGTH
        ):
            return None

        occurred_at = _parse_datetime(raw_date, _DATE_YMD)
        if occurred_at is None or _MOMO_AMOUNT.fullmatch(raw_amount) is None:
            return None

        amount_text = _normalize_amount(
            raw_amount.replace(".", ""), "", currency="VND", minor_units=minor_units
        )
        if amount_text is None:
            return None

        return ReadMail(
            kind=self.kind,
            occurred_at=occurred_at,
            amount_text=amount_text,
            currency_code="VND",
            payee=payee,
            reference=reference,
            tail="momo" if _label_key(paid_from) == _MOMO_WALLET_SOURCE else "",
            paid_from=paid_from,
            payee_name=payee_name(self.kind, payee),
        )


_READERS: dict[tuple[str, str], MailReader] = {
    ("mbebanking@mbbank.com.vn", _label_key("Thong bao giao dich thanh cong")): _MbTransferReader(),
    ("mbcard@mbbank.com.vn", _label_key("Thông báo thông tin giao dịch thẻ")): _MbCardReader(),
    ("no-reply@momo.vn", _label_key("Giao dịch thành công")): _MomoReader(),
}
_SENDER_KINDS: dict[str, BankMailKind] = {
    address: reader.kind for (address, _), reader in _READERS.items()
}
_KNOWN_SUBJECTS: frozenset[str] = frozenset(subject for _, subject in _READERS)


def _exceeds_size_limits(raw: bytes) -> bool:
    if len(raw) > _MAX_RAW_BYTES:
        return True
    if any(
        match.end() - match.start() > _MAX_HEADER_BYTES for match in _WATCHED_HEADER.finditer(raw)
    ):
        return True
    return next(islice(_BOUNDARY_LINE.finditer(raw), _MAX_BOUNDARY_LINES, None), None) is not None


def _raw_header_values(message: EmailMessage, name: str) -> list[str]:
    target = name.lower()
    return [value for key, value in message.raw_items() if key.lower() == target]


def _read_sender(message: EmailMessage) -> tuple[str | None, BankMailKind]:
    raw_froms = _raw_header_values(message, "from")
    from_headers = message.get_all("from")
    if len(raw_froms) != 1 or not from_headers or len(from_headers) != 1:
        return None, BankMailKind.UNKNOWN
    header = from_headers[0]
    if not isinstance(header, AddressHeader):
        return None, BankMailKind.UNKNOWN
    if len(header.groups) != 1 or header.groups[0].display_name is not None:
        return None, BankMailKind.UNKNOWN
    if len(header.addresses) != 1:
        return None, BankMailKind.UNKNOWN
    address = header.addresses[0]
    if not address.username or not address.domain:
        return None, BankMailKind.UNKNOWN
    addr_spec = address.addr_spec.lower()
    kind = _SENDER_KINDS.get(addr_spec)
    if kind is None:
        return None, BankMailKind.UNKNOWN
    unfolded = _HEADER_FOLD.sub("", raw_froms[0]).strip().lower()
    if unfolded != addr_spec and not unfolded.endswith(f"<{addr_spec}>"):
        return None, BankMailKind.UNKNOWN
    return addr_spec, kind


def _read_subject(message: EmailMessage) -> tuple[bool, str, str]:
    subjects = message.get_all("subject")
    if not subjects:
        return True, "", ""
    if len(subjects) != 1:
        return False, "", ""
    display = _clean_text(str(subjects[0]))
    return True, display, unicodedata.normalize("NFC", display.casefold())


def _strip_comments_and_quotes(header: str) -> str | None:
    """Remove RFC 5322 comments and quoted text in one left-to-right scan; None if unbalanced."""
    out: list[str] = []
    comment_depth = 0
    in_quote = False
    i = 0
    length = len(header)
    while i < length:
        ch = header[i]
        if in_quote or comment_depth > 0:
            if ch == "\\":
                if i + 1 >= length:
                    return None
                i += 2
                continue
            if in_quote and ch == '"':
                in_quote = False
            elif not in_quote and ch == "(":
                comment_depth += 1
            elif not in_quote and ch == ")":
                comment_depth -= 1
            i += 1
            continue
        if ch == "(":
            comment_depth = 1
            out.append(" ")
        elif ch == ")":
            return None
        elif ch == '"':
            in_quote = True
            # Placeholder preserves property=value shape without letting quoted text match.
            out.append(' "" ')
        else:
            out.append(ch)
        i += 1
    return None if (comment_depth != 0 or in_quote) else "".join(out)


def _is_dmarc_key(key: str) -> bool:
    return key == "dmarc" or (key.startswith("dmarc/") and key[6:].isascii() and key[6:].isdigit())


def _check_dmarc(message: EmailMessage, *, expected_domain: str) -> bool:
    raw_auths = _raw_header_values(message, "authentication-results")
    if not raw_auths:
        return False
    stripped = _strip_comments_and_quotes(raw_auths[0])
    if stripped is None:
        return False
    parts = stripped.split(";")
    if len(parts) < 2:
        return False

    serv_tokens = parts[0].strip().split()
    valid_serv = (len(serv_tokens) == 1 and serv_tokens[0].lower() == _GOOGLE_AUTHSERV) or (
        len(serv_tokens) == 2
        and serv_tokens[0].lower() == _GOOGLE_AUTHSERV
        and serv_tokens[1].isascii()
        and serv_tokens[1].isdigit()
    )
    if not valid_serv:
        return False

    dmarc_hits: list[tuple[list[str], int, str]] = []
    for part in parts[1:]:
        tokens = _EQUALS_SPACE.sub("=", part.strip()).split()
        if not tokens:
            continue
        for idx, token in enumerate(tokens):
            key, sep, value = token.partition("=")
            if sep == "=" and _is_dmarc_key(key.lower()):
                dmarc_hits.append((tokens, idx, value.lower()))

    if len(dmarc_hits) != 1:
        return False
    tokens, dmarc_idx, result = dmarc_hits[0]
    if dmarc_idx != 0 or result != "pass":
        return False

    header_froms: list[str] = []
    for token in tokens[1:]:
        key, sep, value = token.partition("=")
        if sep != "=":
            return False
        if key.lower() == "header.from":
            header_froms.append(value.lower())
    return len(header_froms) == 1 and header_froms[0] == expected_domain


def _extract_html(message: EmailMessage) -> str | None:
    if message.defects:
        return None
    body = message.get_body(preferencelist=("html",))
    if body is None or body.get_content_type() != "text/html" or body.defects:
        return None
    cte = (body.get("content-transfer-encoding") or "").strip().lower()
    if cte not in _ALLOWED_CTE:
        return None
    payload = body.get_payload(decode=True)
    if body.defects or not isinstance(payload, bytes):
        return None
    charset = (body.get_content_charset() or "utf-8").strip().lower()
    if charset not in _ALLOWED_CHARSETS:
        return None
    return payload.decode(charset)


def read_mail(raw: bytes, *, minor_units: Mapping[str, int]) -> ReadMail:
    """Parse raw RFC 5322 bytes of a bank mail into structured fields or a problem."""
    kind = BankMailKind.UNKNOWN
    failure_problem = MailProblem.CHECK_FAILED
    try:
        if not raw or _exceeds_size_limits(raw):
            return ReadMail(kind=BankMailKind.UNKNOWN, problem=MailProblem.CHECK_FAILED)
        message = email.message_from_bytes(raw, policy=email.policy.default)
        sender_address, kind = _read_sender(message)
        subject_ok, display_subject, subject_key = _read_subject(message)
        if not subject_ok:
            return ReadMail(kind=kind, problem=MailProblem.CHECK_FAILED)
        reader = _READERS.get((sender_address, subject_key)) if sender_address else None
        if sender_address is None or reader is None:
            if subject_key in _KNOWN_SUBJECTS and kind is BankMailKind.UNKNOWN:
                return ReadMail(kind=BankMailKind.UNKNOWN, problem=MailProblem.CHECK_FAILED)
            return ReadMail(
                kind=kind,
                problem=MailProblem.NONE,
                is_other=True,
                subject=display_subject[:SUBJECT_MAX_LENGTH],
            )
        auth_ok = _check_dmarc(message, expected_domain=sender_address.rsplit("@", 1)[1])
        header_problem = MailProblem.NONE if auth_ok else MailProblem.CHECK_FAILED
        if auth_ok:
            failure_problem = MailProblem.NOT_READ
        raw_html = _extract_html(message)
        if raw_html is None:
            return ReadMail(kind=kind, problem=failure_problem)
        parsed = reader.parse(_html_pieces(raw_html), minor_units=minor_units)
        if parsed is None:
            return ReadMail(kind=kind, problem=failure_problem)
        return replace(parsed, kind=kind, problem=header_problem)
    except Exception as exc:
        logger.warning("bank mail read failed: %s", type(exc).__name__)
        return ReadMail(kind=kind, problem=failure_problem)
