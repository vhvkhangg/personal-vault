"""Synthetic raw bank e-mails for tests (all names, accounts and references invented)."""

from __future__ import annotations

import html
from collections.abc import Sequence
from email.message import EmailMessage
from typing import Literal

Encoding = Literal["utf-8", "base64", "quoted-printable"]
Layout = Literal["table", "divs"]

MB_TRANSFER_SENDER = "mbebanking@mbbank.com.vn"
MB_CARD_SENDER = "mbcard@mbbank.com.vn"
MOMO_SENDER = "no-reply@momo.vn"

MB_TRANSFER_SUBJECT = "Thong bao giao dich thanh cong"
MB_CARD_SUBJECT = "Thông báo thông tin giao dịch thẻ"
MOMO_SUBJECT = "Giao dịch thành công"

DEFAULT_MINOR_UNITS: dict[str, int] = {"VND": 0, "USD": 2, "EUR": 2}


class _DefaultAuth:
    pass


_DEFAULT_AUTH = _DefaultAuth()
AuthArg = str | Sequence[str] | None | _DefaultAuth


def dmarc_pass(domain: str) -> str:
    return (
        f"mx.google.com; dkim=pass header.i=@{domain}; "
        f"spf=pass (google.com: domain of mail@{domain} designates 192.0.2.1 as permitted sender) "
        f"smtp.mailfrom=mail@{domain}; "
        f"dmarc=pass (p=NONE sp=NONE dis=NONE) header.from={domain}"
    )


def momo_dmarc_pass(domain: str = "momo.vn") -> str:
    return (
        f"mx.google.com; dkim=fail header.i=@{domain}; dkim=pass header.i=@{domain}; "
        f"spf=pass (google.com: domain of no-reply@{domain} designates 192.0.2.1 as permitted "
        f"sender) smtp.mailfrom=no-reply@{domain}; "
        f"dmarc=pass (p=NONE sp=NONE dis=NONE) header.from={domain}"
    )


def render_rows(
    rows: Sequence[tuple[str, str]],
    *,
    layout: Layout = "table",
    escape: bool = True,
) -> str:
    """Render `(label, value)` rows either as a two-cell table or as sibling `div` pairs."""
    body_parts: list[str] = []
    for label, value in rows:
        left = html.escape(label) if escape else label
        right = html.escape(value) if escape else value
        if layout == "table":
            body_parts.append(f"<tr><td>{left}</td><td>{right}</td></tr>")
        else:
            body_parts.append(f"<div><div>{left}</div><div>{right}</div></div>")
    inner = f"<table>{''.join(body_parts)}</table>" if layout == "table" else "".join(body_parts)
    return (
        "<html><head><title>Thông báo</title>"
        "<style>td { font-size: 14px; }</style>"
        "</head><body>"
        f"{inner}"
        "<script>var ignored = 'Ngày, giờ giao dịch';</script>"
        "</body></html>"
    )


def _header_block(name: str, value: str) -> bytes:
    """Format one header line through `EmailMessage` so non-ASCII values encode cleanly."""
    helper = EmailMessage()
    helper[name] = value
    return helper.as_bytes().split(b"\n\n", 1)[0] + b"\n"


def build_raw_mail(
    *,
    sender: str | Sequence[str] | None,
    subject: str | Sequence[str] | None,
    html_body: str | None = None,
    plain_body: str | None = None,
    auth_results: str | Sequence[str] | None = None,
    encoding: Encoding = "utf-8",
    extra_headers: Sequence[tuple[str, str]] = (),
) -> bytes:
    """Build raw RFC 5322 bytes with controllable headers, MIME layout and transfer encoding."""
    prefix: list[bytes] = []
    message = EmailMessage()
    if isinstance(auth_results, str):
        prefix.append(_header_block("Authentication-Results", auth_results))
    elif auth_results is not None:
        for value in auth_results:
            prefix.append(_header_block("Authentication-Results", value))

    if isinstance(sender, str):
        prefix.append(_header_block("From", sender))
    elif sender is not None:
        for value in sender:
            prefix.append(_header_block("From", value))

    if isinstance(subject, str):
        prefix.append(_header_block("Subject", subject))
    elif subject is not None:
        for value in subject:
            prefix.append(_header_block("Subject", value))

    for name, value in extra_headers:
        prefix.append(_header_block(name, value))

    cte = "8bit" if encoding == "utf-8" else encoding
    if plain_body is not None and html_body is not None:
        message.set_content(plain_body, subtype="plain", charset="utf-8", cte=cte)
        message.add_alternative(html_body, subtype="html", charset="utf-8", cte=cte)
    elif html_body is not None:
        message.set_content(html_body, subtype="html", charset="utf-8", cte=cte)
    elif plain_body is not None:
        message.set_content(plain_body, subtype="plain", charset="utf-8", cte=cte)
    else:
        message.set_content("", subtype="plain", charset="utf-8", cte="7bit")
    return b"".join(prefix) + message.as_bytes()


def mb_transfer_mail(
    *,
    occurred: str = "25-12-2026 09:15:00",
    amount: str = "(VND) 150,000.00",
    payee: str = "NGUYEN VAN TEST - 0000111122",
    content: str = "chuyen tien an trua",
    reference: str = "FT26359000001",
    account: str = "MB - 0000996789 (VND)",
    status: str = "Giao dịch thành công",
    rows: Sequence[tuple[str, str]] | None = None,
    layout: Layout = "table",
    encoding: Encoding = "utf-8",
    escape: bool = True,
    sender: str | Sequence[str] | None = MB_TRANSFER_SENDER,
    subject: str | Sequence[str] | None = MB_TRANSFER_SUBJECT,
    auth_results: AuthArg = _DEFAULT_AUTH,
    plain_body: str | None = None,
) -> bytes:
    """Build a synthetic MB transfer confirmation mail."""
    resolved_auth: str | Sequence[str] | None = (
        dmarc_pass("mbbank.com.vn") if isinstance(auth_results, _DefaultAuth) else auth_results
    )
    resolved_rows = (
        rows
        if rows is not None
        else [
            ("Ngày, giờ giao dịch", occurred),
            ("Số tham chiếu", reference),
            ("Tài khoản trích nợ", account),
            ("Người thụ hưởng", payee),
            ("Số tiền giao dịch", amount),
            ("Nội dung chuyển tiền", content),
            ("Tình trạng", status),
        ]
    )
    return build_raw_mail(
        sender=sender,
        subject=subject,
        html_body=render_rows(resolved_rows, layout=layout, escape=escape),
        plain_body=plain_body,
        auth_results=resolved_auth,
        encoding=encoding,
    )


MB_BILL_ROWS: tuple[tuple[str, str], ...] = (
    ("Ngày, giờ giao dịch", "22-12-2026 09:15:00"),
    ("Loại giao dịch", "Thanh toán hóa đơn"),
    ("Số tham chiếu", "26356000000000001"),
    ("Tài khoản trích nợ", "TK THANH TOAN THU - 0000996789 (VND)"),
    ("Mã khách hàng", "0000111122"),
    ("Số tiền giao dịch", "(VND) 150,000.00"),
    ("Nội dung chuyển tiền", "THANH TOAN HOA DON"),
    ("Cách thức lệnh", "Thanh toán ngay"),
    ("Ngày nhập lệnh", "22-12-2026"),
    ("Thời gian", "22-12-2026 09:15:00"),
    ("Tình trạng", "Giao dịch thành công"),
)


def mb_bill_mail(
    *,
    occurred: str | None = None,
    transaction_type: str | None = None,
    reference: str | None = None,
    customer_code: str | None = None,
    amount: str | None = None,
    content: str | None = None,
    status: str | None = None,
    rows: Sequence[tuple[str, str]] | None = None,
    layout: Layout = "table",
    encoding: Encoding = "utf-8",
    escape: bool = True,
    auth_results: AuthArg = _DEFAULT_AUTH,
) -> bytes:
    """Build a synthetic MB bill payment confirmation mail."""
    resolved_auth: str | Sequence[str] | None = (
        dmarc_pass("mbbank.com.vn") if isinstance(auth_results, _DefaultAuth) else auth_results
    )
    overrides = {
        label: value
        for label, value in (
            ("Ngày, giờ giao dịch", occurred),
            ("Loại giao dịch", transaction_type),
            ("Số tham chiếu", reference),
            ("Mã khách hàng", customer_code),
            ("Số tiền giao dịch", amount),
            ("Nội dung chuyển tiền", content),
            ("Tình trạng", status),
        )
        if value is not None
    }
    resolved_rows = (
        rows
        if rows is not None
        else [(label, overrides.get(label, value)) for label, value in MB_BILL_ROWS]
    )
    return build_raw_mail(
        sender=MB_TRANSFER_SENDER,
        subject=MB_TRANSFER_SUBJECT,
        html_body=render_rows(resolved_rows, layout=layout, escape=escape),
        auth_results=resolved_auth,
        encoding=encoding,
    )


def mb_card_mail(
    *,
    occurred: str = "2026-12-25 08:30:00",
    amount: str = "-45,000 VND",
    payee: str = "TIEM CA PHE THU",
    card: str = "400000....4321",
    rows: Sequence[tuple[str, str]] | None = None,
    layout: Layout = "table",
    encoding: Encoding = "utf-8",
    escape: bool = True,
    sender: str | Sequence[str] | None = MB_CARD_SENDER,
    subject: str | Sequence[str] | None = MB_CARD_SUBJECT,
    auth_results: AuthArg = _DEFAULT_AUTH,
    plain_body: str | None = None,
) -> bytes:
    """Build a synthetic MB card transaction mail."""
    resolved_auth: str | Sequence[str] | None = (
        dmarc_pass("mbbank.com.vn") if isinstance(auth_results, _DefaultAuth) else auth_results
    )
    resolved_rows = (
        rows
        if rows is not None
        else [
            ("Thông tin thẻ", card),
            ("Ngày, giờ giao dịch", occurred),
            ("Giao dịch gần nhất", amount),
            ("Nội dung", payee),
        ]
    )
    return build_raw_mail(
        sender=sender,
        subject=subject,
        html_body=render_rows(resolved_rows, layout=layout, escape=escape),
        plain_body=plain_body,
        auth_results=resolved_auth,
        encoding=encoding,
    )


def momo_mail(
    *,
    occurred: str = "2026-12-25 14:20:00",
    amount: str = "65.000",
    payee: str = "Cửa hàng thử nghiệm",
    reference: str = "99000111222",
    paid_from: str = "Ví MoMo",
    rows: Sequence[tuple[str, str]] | None = None,
    layout: Layout = "table",
    encoding: Encoding = "utf-8",
    escape: bool = True,
    sender: str | Sequence[str] | None = MOMO_SENDER,
    subject: str | Sequence[str] | None = MOMO_SUBJECT,
    auth_results: AuthArg = _DEFAULT_AUTH,
    plain_body: str | None = "Giao dịch thành công",
) -> bytes:
    """Build a synthetic MoMo transaction mail (real MoMo mails have no Tình trạng row)."""
    resolved_auth: str | Sequence[str] | None = (
        momo_dmarc_pass("momo.vn") if isinstance(auth_results, _DefaultAuth) else auth_results
    )
    resolved_rows = (
        rows
        if rows is not None
        else [
            ("Thời gian", occurred),
            ("Mã giao dịch", reference),
            ("Dịch vụ", payee),
            ("Nguồn tiền", paid_from),
            ("Tổng cộng", amount),
        ]
    )
    return build_raw_mail(
        sender=sender,
        subject=subject,
        html_body=render_rows(resolved_rows, layout=layout, escape=escape),
        plain_body=plain_body,
        auth_results=resolved_auth,
        encoding=encoding,
    )


def advertising_mail(
    *,
    sender: str | Sequence[str] | None = MB_TRANSFER_SENDER,
    subject: str = "Ưu đãi hoàn tiền tháng 12",
    auth_results: AuthArg = _DEFAULT_AUTH,
) -> bytes:
    """Build a synthetic non-transaction notice or promotion mail."""
    resolved_auth: str | Sequence[str] | None = (
        dmarc_pass("mbbank.com.vn") if isinstance(auth_results, _DefaultAuth) else auth_results
    )
    return build_raw_mail(
        sender=sender,
        subject=subject,
        html_body="<html><body><p>Chương trình khuyến mãi mới.</p></body></html>",
        auth_results=resolved_auth,
    )
