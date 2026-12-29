"""Unit and property tests for pure bank mail reading."""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from datetime import datetime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.finance.bank_mails import (
    _MB_BILL_CODE,
    ReadMail,
    _clean_text,
    is_momo_transfer,
    labelled,
    mail_note,
    payee_key,
    payee_name,
    read_mail,
)
from apps.finance.models import BankMailKind, MailProblem
from apps.finance.tests.mail_samples import (
    DEFAULT_MINOR_UNITS,
    MB_BILL_ROWS,
    MB_CARD_SENDER,
    MB_CARD_SUBJECT,
    MB_TRANSFER_SENDER,
    MB_TRANSFER_SUBJECT,
    MOMO_SENDER,
    MOMO_SUBJECT,
    Encoding,
    Layout,
    advertising_mail,
    build_raw_mail,
    dmarc_pass,
    mb_bill_mail,
    mb_card_mail,
    mb_transfer_mail,
    momo_mail,
    render_rows,
)

VN = ZoneInfo("Asia/Ho_Chi_Minh")


def _assert_utf8_text_fields(result: ReadMail) -> None:
    for text in (
        result.subject,
        result.amount_text,
        result.currency_code,
        result.payee,
        result.payee_name,
        result.content,
        result.reference,
        result.tail,
        result.paid_from,
    ):
        text.encode("utf-8")


def _assert_empty_fields(result: ReadMail) -> None:
    assert result.is_other is False
    assert result.subject == ""
    assert result.occurred_at is None
    assert result.amount_text == ""
    assert result.currency_code == ""
    assert result.payee == ""
    assert result.payee_name == ""
    assert result.content == ""
    assert result.reference == ""
    assert result.tail == ""
    assert result.paid_from == ""


# --- Choices & payee key --------------------------------------------------------------


def test_text_choices_match_spec_labels() -> None:
    assert BankMailKind.choices == [
        ("mb_transfer", "Thư chuyển khoản MB"),
        ("mb_card", "Thư thẻ MB"),
        ("momo", "Thư MoMo"),
        ("unknown", "Không rõ"),
    ]
    assert MailProblem.choices == [
        ("none", "Không"),
        ("not_read", "Không đọc được"),
        ("check_failed", "Không chắc do ngân hàng gửi"),
    ]


def test_payee_key_ignores_case_spaces_and_composition_but_keeps_accents_and_signs() -> None:
    composed = unicodedata.normalize("NFC", "  Cửa   Hàng   Cà Phê  ")
    decomposed = unicodedata.normalize("NFD", "cửa hàng cà phê")
    assert payee_key(composed) == payee_key(decomposed)
    assert payee_key("Cà phê") != payee_key("Ca phe")
    assert payee_key("C++") != payee_key("C")
    assert payee_key("H&M") != payee_key("HM")
    assert payee_key("NGUYEN VAN TEST - 0000111122 (VCB)") != payee_key(
        "NGUYEN VAN TEST - 0000333344 (VCB)"
    )


def test_payee_name_and_mail_note_and_momo_transfer_helpers() -> None:
    assert (
        payee_name(BankMailKind.MB_TRANSFER, "NGUYEN VAN TEST - 0000111122 (VCB)")
        == "NGUYEN VAN TEST"
    )
    assert (
        payee_name(BankMailKind.MB_TRANSFER, "CONG TY THU - CHI NHANH 1 - 0000111122")
        == "CONG TY THU - CHI NHANH 1"
    )
    assert payee_name(BankMailKind.MB_CARD, "HIGHLANDS COFFEE") == "HIGHLANDS COFFEE"
    assert payee_name(BankMailKind.MOMO, "Cửa hàng thử") == "Cửa hàng thử"
    assert payee_name(BankMailKind.MB_TRANSFER, "") == ""

    assert (
        mail_note(BankMailKind.MB_TRANSFER, "NGUYEN VAN TEST - 0000111122", "chuyen tien an trua")
        == "NGUYEN VAN TEST · chuyen tien an trua"
    )
    assert mail_note(BankMailKind.MB_CARD, "HIGHLANDS COFFEE", "") == "HIGHLANDS COFFEE"
    assert len(mail_note(BankMailKind.MB_TRANSFER, "TEN - 0000111122", "x" * 300)) == 200

    assert is_momo_transfer(BankMailKind.MOMO, "Chuyển tiền đến bạn") is True
    assert is_momo_transfer(BankMailKind.MOMO, "  CHUYỂN   TIỀN  ") is True
    assert is_momo_transfer(BankMailKind.MOMO, unicodedata.normalize("NFD", "Chuyển tiền")) is True
    assert is_momo_transfer(BankMailKind.MOMO, "Cửa hàng cà phê") is False
    assert is_momo_transfer(BankMailKind.MB_CARD, "Chuyển tiền") is False


# --- 1. Valid mails: each kind, layouts, encodings, entities --------------------------


@pytest.mark.parametrize("encoding", ["utf-8", "base64", "quoted-printable"])
def test_mb_transfer_reads_every_field_across_encodings(encoding: Encoding) -> None:
    raw = mb_transfer_mail(encoding=encoding)
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result == ReadMail(
        kind=BankMailKind.MB_TRANSFER,
        problem=MailProblem.NONE,
        is_other=False,
        subject="",
        occurred_at=datetime(2026, 12, 25, 9, 15, 0, tzinfo=VN),
        amount_text="150000",
        currency_code="VND",
        payee="NGUYEN VAN TEST - 0000111122",
        content="chuyen tien an trua",
        reference="FT26359000001",
        tail="6789",
        paid_from="",
        payee_name="NGUYEN VAN TEST",
    )


def test_mb_transfer_with_bank_suffix_in_payee_is_read() -> None:
    raw = mb_transfer_mail(payee="NGUYEN VAN TEST - 0000111122 (VCB)")
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.problem is MailProblem.NONE
    assert result.payee == "NGUYEN VAN TEST - 0000111122 (VCB)"
    assert result.payee_name == "NGUYEN VAN TEST"


@pytest.mark.parametrize("encoding", ["utf-8", "base64", "quoted-printable"])
def test_mb_card_reads_every_field_vnd_and_foreign(encoding: Encoding) -> None:
    vnd = read_mail(mb_card_mail(encoding=encoding), minor_units=DEFAULT_MINOR_UNITS)
    assert vnd == ReadMail(
        kind=BankMailKind.MB_CARD,
        problem=MailProblem.NONE,
        is_other=False,
        subject="",
        occurred_at=datetime(2026, 12, 25, 8, 30, 0, tzinfo=VN),
        amount_text="45000",
        currency_code="VND",
        payee="TIEM CA PHE THU",
        content="",
        reference="",
        tail="4321",
        paid_from="",
        payee_name="TIEM CA PHE THU",
    )

    usd = read_mail(
        mb_card_mail(amount="-12.34 USD", payee="FOREIGN SHOP TEST", encoding=encoding),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert usd.problem is MailProblem.NONE
    assert usd.amount_text == "12.34"
    assert usd.currency_code == "USD"
    assert usd.payee == "FOREIGN SHOP TEST"
    assert usd.payee_name == "FOREIGN SHOP TEST"

    whole_usd = read_mail(mb_card_mail(amount="-12.00 USD"), minor_units=DEFAULT_MINOR_UNITS)
    assert whole_usd.problem is MailProblem.NONE
    assert whole_usd.amount_text == "12"

    trailing_zero_usd = read_mail(
        mb_card_mail(amount="-12.30 USD"), minor_units=DEFAULT_MINOR_UNITS
    )
    assert trailing_zero_usd.problem is MailProblem.NONE
    assert trailing_zero_usd.amount_text == "12.30"

    sub_unit_usd = read_mail(mb_card_mail(amount="-0.50 USD"), minor_units=DEFAULT_MINOR_UNITS)
    assert sub_unit_usd.problem is MailProblem.NONE
    assert sub_unit_usd.amount_text == "0.50"


@pytest.mark.parametrize("encoding", ["utf-8", "base64", "quoted-printable"])
def test_momo_reads_every_field_for_wallet_and_other_source(encoding: Encoding) -> None:
    wallet = read_mail(momo_mail(encoding=encoding), minor_units=DEFAULT_MINOR_UNITS)
    assert wallet == ReadMail(
        kind=BankMailKind.MOMO,
        problem=MailProblem.NONE,
        is_other=False,
        subject="",
        occurred_at=datetime(2026, 12, 25, 14, 20, 0, tzinfo=VN),
        amount_text="65000",
        currency_code="VND",
        payee="Cửa hàng thử nghiệm",
        content="",
        reference="99000111222",
        tail="momo",
        paid_from="Ví MoMo",
        payee_name="Cửa hàng thử nghiệm",
    )

    other_source = read_mail(
        momo_mail(paid_from="MB Bank", encoding=encoding),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert other_source.problem is MailProblem.NONE
    assert other_source.tail == ""
    assert other_source.paid_from == "MB Bank"
    assert other_source.amount_text == "65000"


@pytest.mark.parametrize(
    ("from_table_raw", "from_divs_raw"),
    [
        (mb_transfer_mail(layout="table"), mb_transfer_mail(layout="divs")),
        (mb_bill_mail(layout="table"), mb_bill_mail(layout="divs")),
        (mb_card_mail(layout="table"), mb_card_mail(layout="divs")),
        (momo_mail(layout="table"), momo_mail(layout="divs")),
    ],
    ids=["mb_transfer", "mb_bill", "mb_card", "momo"],
)
def test_two_divs_and_two_cells_read_the_same(from_table_raw: bytes, from_divs_raw: bytes) -> None:
    from_table = read_mail(from_table_raw, minor_units=DEFAULT_MINOR_UNITS)
    from_divs = read_mail(from_divs_raw, minor_units=DEFAULT_MINOR_UNITS)
    assert from_table.problem is MailProblem.NONE
    assert from_table == from_divs


def test_html_entities_nbsp_zero_width_br_and_skipped_tags() -> None:
    html_body = (
        "<html><head><title>Ngày, giờ giao dịch</title>"
        "<style>.a { content: 'Thông tin thẻ'; }</style>"
        "<script>const x = 'Nội dung';</script></head>"
        "<body>"
        "<h1>Thông báo thẻ</h1>"
        "<p>Kính chào quý khách,<br/>MB xin thông báo giao dịch thẻ.</p>"
        "<div><div><br/>THÔNG&nbsp;TIN\u200b THẺ:<br/></div>"
        "<div><br/>400000....4321<br/></div></div>"
        "<ul><li>Ngày,&nbsp;&nbsp;giờ giao dịch:</li><li>2026-12-25&nbsp;08:30:05</li></ul>"
        "<table><tr><th>Giao dịch gần nhất</th><td>-45,000&nbsp;VND</td></tr>"
        "<tr><th>Nội dung:</th><td>H&amp;M&nbsp;&nbsp;&quot;Shop\u200c&quot;\ufeff</td></tr>"
        "</table>"
        "</body></html>"
    )
    raw = build_raw_mail(
        sender=f"MB Card <{MB_CARD_SENDER.upper()}>",
        subject=unicodedata.normalize("NFD", "  THÔNG   BÁO THÔNG TIN GIAO DỊCH THẺ  "),
        html_body=html_body,
        plain_body="Plain fallback ignored",
        auth_results=dmarc_pass("MBBANK.COM.VN"),
    )
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_CARD
    assert result.problem is MailProblem.NONE
    assert result.occurred_at == datetime(2026, 12, 25, 8, 30, 5, tzinfo=VN)
    assert result.amount_text == "45000"
    assert result.currency_code == "VND"
    assert result.tail == "4321"
    assert result.payee == 'H&M "Shop"'
    assert result.payee_name == 'H&M "Shop"'


def test_multipart_related_inside_alternative_reads_html() -> None:
    message = EmailMessage()
    message["Authentication-Results"] = dmarc_pass("mbbank.com.vn")
    message["From"] = MB_CARD_SENDER
    message["Subject"] = MB_CARD_SUBJECT
    message.set_content("plain only")
    message.add_alternative(
        "<table>"
        "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
        "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
        "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
        "<tr><td>Nội dung</td><td>TIEM CA PHE THU</td></tr>"
        "</table><img src='cid:logo'>",
        subtype="html",
    )
    payload = message.get_payload()
    assert isinstance(payload, list)
    html_part = payload[1]
    assert isinstance(html_part, EmailMessage)
    html_part.add_related(b"PNGDATA", maintype="image", subtype="png", cid="logo")

    result = read_mail(message.as_bytes(), minor_units=DEFAULT_MINOR_UNITS)
    assert result.problem is MailProblem.NONE
    assert result.tail == "4321"
    assert result.amount_text == "45000"


def test_mb_transfer_to_name_with_dash_splits_before_last_account() -> None:
    raw = mb_transfer_mail(payee="CONG TY THU - CHI NHANH 1 - 0000111122 (TCB)")
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.problem is MailProblem.NONE
    assert result.payee == "CONG TY THU - CHI NHANH 1 - 0000111122 (TCB)"
    assert result.payee_name == "CONG TY THU - CHI NHANH 1"


def test_labelled_allows_single_colon_and_rejects_missing_or_double() -> None:
    assert labelled(["Số tiền:", "45000"], "Số tiền") == "45000"
    assert labelled(["SỐ TIỀN :", "45000"], "Số tiền") == "45000"
    assert labelled(["Số tiền::", "45000"], "Số tiền") is None
    assert labelled(["Số tiền"], "Số tiền") is None
    assert labelled(["Số tiền", "1", "Số tiền:", "2"], "Số tiền") is None


# --- 2. Not read, nothing filled in; limits and property tests ------------------------


def test_missing_label_is_not_read() -> None:
    rows = [
        ("Ngày, giờ giao dịch", "25-12-2026 09:15:00"),
        ("Số tham chiếu", "FT26359000001"),
        ("Tài khoản trích nợ", "MB - 0000996789 (VND)"),
        ("Người thụ hưởng", "NGUYEN VAN TEST - 0000111122 (VCB)"),
        ("Nội dung chuyển tiền", "chuyen tien"),
        ("Tình trạng", "Giao dịch thành công"),
    ]
    result = read_mail(mb_transfer_mail(rows=rows), minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)

    momo_missing = read_mail(
        momo_mail(
            rows=[
                ("Thời gian", "2026-12-25 14:20:00"),
                ("Mã giao dịch", "99000111222"),
                ("Dịch vụ", "Cửa hàng thử nghiệm"),
                ("Tổng cộng", "65.000"),
            ]
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert momo_missing.kind is BankMailKind.MOMO
    assert momo_missing.problem is MailProblem.NOT_READ
    _assert_empty_fields(momo_missing)


def test_duplicate_label_is_not_read() -> None:
    rows = [
        ("Thông tin thẻ", "400000....4321"),
        ("Ngày, giờ giao dịch", "2026-12-25 08:30:00"),
        ("Giao dịch gần nhất", "-45,000 VND"),
        ("Giao dịch gần nhất:", "-90,000 VND"),
        ("Nội dung", "TIEM CA PHE THU"),
    ]
    result = read_mail(mb_card_mail(rows=rows), minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_CARD
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)


@pytest.mark.parametrize(
    ("raw", "expected_kind"),
    [
        (mb_transfer_mail(occurred="2026-12-25 09:15:00"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(occurred="12-25-2026 09:15:00"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(occurred="31-02-2026 09:15:00"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(occurred="25-12-2026 25:00:00"), BankMailKind.MB_TRANSFER),
        (mb_card_mail(occurred="25-12-2026 08:30:00"), BankMailKind.MB_CARD),
        (mb_card_mail(occurred="2026-02-31 08:30:00"), BankMailKind.MB_CARD),
        (momo_mail(occurred="25-12-2026 14:20:00"), BankMailKind.MOMO),
        (momo_mail(occurred="2025-02-29 14:20:00"), BankMailKind.MOMO),
    ],
)
def test_bad_or_nonexistent_dates_are_not_read(raw: bytes, expected_kind: BankMailKind) -> None:
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is expected_kind
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)


@pytest.mark.parametrize(
    ("raw", "expected_kind"),
    [
        (mb_transfer_mail(amount="(VND) 1,23,456.00"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(amount="(VND) 0.00"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(amount="(VND) 45,000.50"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(amount="(VND) 150.000"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(amount="(VND) 999,999,999,999,999,999.00"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(amount="(JPY) 500"), BankMailKind.MB_TRANSFER),
        (mb_card_mail(amount="-1,23,456 VND"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-45.000 VND"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-1.000 USD"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="45,000 VND"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="+45,000 VND"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-0 VND"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-0.00 USD"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-45,000.50 VND"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-12.345 USD"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-12.340 USD"), BankMailKind.MB_CARD),
        (mb_card_mail(amount="-12.34 JPY"), BankMailKind.MB_CARD),
        (momo_mail(amount="1.23.456"), BankMailKind.MOMO),
        (momo_mail(amount="0"), BankMailKind.MOMO),
        (momo_mail(amount="45.50"), BankMailKind.MOMO),
        (momo_mail(amount="45,000"), BankMailKind.MOMO),
    ],
)
def test_invalid_amounts_and_unknown_currencies_are_not_read(
    raw: bytes, expected_kind: BankMailKind
) -> None:
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is expected_kind
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)


def test_momo_without_vnd_in_minor_units_is_not_read() -> None:
    result = read_mail(momo_mail(), minor_units={"USD": 2})
    assert result.kind is BankMailKind.MOMO
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)


@pytest.mark.parametrize(
    ("raw", "expected_kind"),
    [
        (mb_transfer_mail(status="Giao dịch không thành công"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(status="Đang xử lý"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(payee="NGUYEN VAN TEST"), BankMailKind.MB_TRANSFER),
        (mb_transfer_mail(account="MB - 123 (VND)"), BankMailKind.MB_TRANSFER),
        (mb_card_mail(card="400000....432"), BankMailKind.MB_CARD),
        (mb_card_mail(card="4000001234564321"), BankMailKind.MB_CARD),
    ],
)
def test_bad_status_payee_account_or_card_is_not_read(
    raw: bytes, expected_kind: BankMailKind
) -> None:
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is expected_kind
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)


def test_empty_values_spacer_cells_and_label_as_value() -> None:
    # Empty card payee must not steal the footer text after it.
    card_empty_payee = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=(
            "<table>"
            "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
            "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
            "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
            "<tr><td>Nội dung</td><td></td></tr>"
            "<tr><td>Cảm ơn quý khách</td></tr>"
            "</table>"
        ),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    res_empty_payee = read_mail(card_empty_payee, minor_units=DEFAULT_MINOR_UNITS)
    assert res_empty_payee.kind is BankMailKind.MB_CARD
    assert res_empty_payee.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_empty_payee)

    # Empty <td><br></td> and <td><p>&nbsp;</p></td> must not steal the footer either.
    for empty_cell_html in ("<br>", "<br/>", "<p>&nbsp;</p>"):
        card_nested_empty = build_raw_mail(
            sender=MB_CARD_SENDER,
            subject=MB_CARD_SUBJECT,
            html_body=(
                "<table>"
                "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
                "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
                "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
                f"<tr><td>Nội dung</td><td>{empty_cell_html}</td></tr>"
                "<tr><td>Cảm ơn quý khách</td></tr>"
                "</table>"
            ),
            auth_results=dmarc_pass("mbbank.com.vn"),
        )
        res_nested_empty = read_mail(card_nested_empty, minor_units=DEFAULT_MINOR_UNITS)
        assert res_nested_empty.problem is MailProblem.NOT_READ
        _assert_empty_fields(res_nested_empty)

    # Empty div value and spacer td between label and value both refuse the mail.
    div_empty_payee = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=(
            "<div><div>Thông tin thẻ</div><div>400000....4321</div></div>"
            "<div><div>Ngày, giờ giao dịch</div><div>2026-12-25 08:30:00</div></div>"
            "<div><div>Giao dịch gần nhất</div><div>-45,000 VND</div></div>"
            "<div><div>Nội dung</div><div>&nbsp;</div></div>"
            "<div>Cảm ơn quý khách</div>"
        ),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    res_div_empty = read_mail(div_empty_payee, minor_units=DEFAULT_MINOR_UNITS)
    assert res_div_empty.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_div_empty)

    spacer_cell = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=(
            "<table>"
            "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
            "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
            "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
            "<tr><td>Nội dung</td><td>&nbsp;</td><td>TIEM CA PHE THU</td></tr>"
            "</table>"
        ),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    res_spacer = read_mail(spacer_cell, minor_units=DEFAULT_MINOR_UNITS)
    assert res_spacer.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_spacer)

    # Empty reference in MB transfer must not steal the next label.
    empty_ref = read_mail(mb_transfer_mail(reference=""), minor_units=DEFAULT_MINOR_UNITS)
    assert empty_ref.problem is MailProblem.NOT_READ
    _assert_empty_fields(empty_ref)

    # Empty "Nội dung chuyển tiền" is allowed and yields content="".
    empty_content = read_mail(mb_transfer_mail(content=""), minor_units=DEFAULT_MINOR_UNITS)
    assert empty_content.problem is MailProblem.NONE
    assert empty_content.content == ""
    assert empty_content.reference == "FT26359000001"

    # A value that is itself one of that reader's labels is not read.
    label_as_value = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=(
            "<table>"
            "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
            "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
            "<tr><td>Nội dung</td><td>Thông tin thẻ:</td></tr>"
            "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
            "</table>"
        ),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    res_label_val = read_mail(label_as_value, minor_units=DEFAULT_MINOR_UNITS)
    assert res_label_val.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_label_val)

    transfer_label_as_content = read_mail(
        mb_transfer_mail(content="Số tham chiếu"), minor_units=DEFAULT_MINOR_UNITS
    )
    assert transfer_label_as_content.problem is MailProblem.NOT_READ
    _assert_empty_fields(transfer_label_as_content)


def test_br_inside_value_or_label_is_not_read_but_becomes_space_in_content() -> None:
    # A value broken by <br> (like `65<br>.000`) must not be read as `65`.
    broken_momo = momo_mail(amount="65<br>.000", escape=False)
    res_momo = read_mail(broken_momo, minor_units=DEFAULT_MINOR_UNITS)
    assert res_momo.kind is BankMailKind.MOMO
    assert res_momo.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_momo)

    broken_card_val = mb_card_mail(payee="SHOP<br>NAME", escape=False)
    res_card_val = read_mail(broken_card_val, minor_units=DEFAULT_MINOR_UNITS)
    assert res_card_val.kind is BankMailKind.MB_CARD
    assert res_card_val.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_card_val)

    broken_label = mb_card_mail(
        rows=[
            ("Thông tin<br>thẻ", "400000....4321"),
            ("Ngày, giờ giao dịch", "2026-12-25 08:30:00"),
            ("Giao dịch gần nhất", "-45,000 VND"),
            ("Nội dung", "TIEM CA PHE THU"),
        ],
        escape=False,
    )
    res_broken_label = read_mail(broken_label, minor_units=DEFAULT_MINOR_UNITS)
    assert res_broken_label.kind is BankMailKind.MB_CARD
    assert res_broken_label.problem is MailProblem.NOT_READ
    _assert_empty_fields(res_broken_label)

    # <br> in transfer content becomes a space.
    br_content = mb_transfer_mail(content="chuyen tien<br/>an trua<br>hom nay", escape=False)
    res_content = read_mail(br_content, minor_units=DEFAULT_MINOR_UNITS)
    assert res_content.problem is MailProblem.NONE
    assert res_content.content == "chuyen tien an trua hom nay"


def test_status_is_checked_in_mb_card_and_momo_when_present() -> None:
    for ok_status in ("Giao dịch thành công", "Thành công"):
        card_ok = read_mail(
            mb_card_mail(
                rows=[
                    ("Thông tin thẻ", "400000....4321"),
                    ("Ngày, giờ giao dịch", "2026-12-25 08:30:00"),
                    ("Giao dịch gần nhất", "-45,000 VND"),
                    ("Nội dung", "TIEM CA PHE THU"),
                    ("Tình trạng", ok_status),
                ]
            ),
            minor_units=DEFAULT_MINOR_UNITS,
        )
        assert card_ok.problem is MailProblem.NONE

        momo_ok = read_mail(
            momo_mail(
                rows=[
                    ("Thời gian", "2026-12-25 14:20:00"),
                    ("Mã giao dịch", "99000111222"),
                    ("Dịch vụ", "Cửa hàng thử nghiệm"),
                    ("Nguồn tiền", "Ví MoMo"),
                    ("Tổng cộng", "65.000"),
                    ("Tình trạng", ok_status),
                ]
            ),
            minor_units=DEFAULT_MINOR_UNITS,
        )
        assert momo_ok.problem is MailProblem.NONE

    for bad_status in ("Giao dịch không thành công", "Thất bại", "Đang xử lý", ""):
        card_bad = read_mail(
            mb_card_mail(
                rows=[
                    ("Thông tin thẻ", "400000....4321"),
                    ("Ngày, giờ giao dịch", "2026-12-25 08:30:00"),
                    ("Giao dịch gần nhất", "-45,000 VND"),
                    ("Nội dung", "TIEM CA PHE THU"),
                    ("Tình trạng", bad_status),
                ]
            ),
            minor_units=DEFAULT_MINOR_UNITS,
        )
        assert card_bad.kind is BankMailKind.MB_CARD
        assert card_bad.problem is MailProblem.NOT_READ
        _assert_empty_fields(card_bad)

        momo_bad = read_mail(
            momo_mail(
                rows=[
                    ("Thời gian", "2026-12-25 14:20:00"),
                    ("Mã giao dịch", "99000111222"),
                    ("Dịch vụ", "Cửa hàng thử nghiệm"),
                    ("Nguồn tiền", "Ví MoMo"),
                    ("Tổng cộng", "65.000"),
                    ("Tình trạng", bad_status),
                ]
            ),
            minor_units=DEFAULT_MINOR_UNITS,
        )
        assert momo_bad.kind is BankMailKind.MOMO
        assert momo_bad.problem is MailProblem.NOT_READ
        _assert_empty_fields(momo_bad)


def test_mb_transfer_account_currency_must_match_amount_currency() -> None:
    mismatch = mb_transfer_mail(amount="(USD) 10.00", account="MB - 0000996789 (VND)")
    res = read_mail(mismatch, minor_units=DEFAULT_MINOR_UNITS)
    assert res.kind is BankMailKind.MB_TRANSFER
    assert res.problem is MailProblem.NOT_READ
    _assert_empty_fields(res)

    matching = mb_transfer_mail(amount="(USD) 10.00", account="MB - 0000996789 (USD)")
    ok = read_mail(matching, minor_units=DEFAULT_MINOR_UNITS)
    assert ok.problem is MailProblem.NONE
    assert (ok.currency_code, ok.amount_text) == ("USD", "10")


def test_missing_closing_head_tag_still_reads_body() -> None:
    html_body = (
        "<html><head><title>Thông báo</title><style>td{color:#000}</style>"
        "<body><table>"
        "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
        "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
        "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
        "<tr><td>Nội dung</td><td>TIEM CA PHE THU</td></tr>"
        "</table></body></html>"
    )
    raw = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=html_body,
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.problem is MailProblem.NONE
    assert result.payee == "TIEM CA PHE THU"


def test_no_html_part_and_html_attachment_only_are_not_read() -> None:
    plain_only = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        plain_body="Ngày, giờ giao dịch: 2026-12-25 08:30:00",
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    result = read_mail(plain_only, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_CARD
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)

    valid_card_html = render_rows(
        [
            ("Thông tin thẻ", "400000....4321"),
            ("Ngày, giờ giao dịch", "2026-12-25 08:30:00"),
            ("Giao dịch gần nhất", "-45,000 VND"),
            ("Nội dung", "TIEM CA PHE THU"),
        ]
    )
    # Control: the exact same HTML reads cleanly when it is the message body.
    inline_ok = read_mail(
        build_raw_mail(
            sender=MB_CARD_SENDER,
            subject=MB_CARD_SUBJECT,
            html_body=valid_card_html,
            auth_results=dmarc_pass("mbbank.com.vn"),
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert inline_ok.problem is MailProblem.NONE

    with_attachment = EmailMessage()
    with_attachment["Authentication-Results"] = dmarc_pass("mbbank.com.vn")
    with_attachment["From"] = MB_CARD_SENDER
    with_attachment["Subject"] = MB_CARD_SUBJECT
    with_attachment.set_content("plain only")
    with_attachment.add_attachment(
        valid_card_html.encode(),
        maintype="text",
        subtype="html",
        filename="receipt.html",
    )
    attached_result = read_mail(with_attachment.as_bytes(), minor_units=DEFAULT_MINOR_UNITS)
    assert attached_result.kind is BankMailKind.MB_CARD
    assert attached_result.problem is MailProblem.NOT_READ
    _assert_empty_fields(attached_result)


def test_broken_mime_and_charset_are_not_read(caplog: pytest.LogCaptureFixture) -> None:
    valid_utf8 = mb_transfer_mail(encoding="utf-8")
    valid_b64 = mb_transfer_mail(encoding="base64")
    valid_multi = mb_transfer_mail(encoding="utf-8", plain_body="Plain fallback")
    assert read_mail(valid_utf8, minor_units=DEFAULT_MINOR_UNITS).problem is MailProblem.NONE
    assert read_mail(valid_b64, minor_units=DEFAULT_MINOR_UNITS).problem is MailProblem.NONE
    assert read_mail(valid_multi, minor_units=DEFAULT_MINOR_UNITS).problem is MailProblem.NONE

    unknown_charset = valid_utf8.replace(b'charset="utf-8"', b'charset="no-such-charset-xyz"', 1)
    assert unknown_charset != valid_utf8

    bad_utf8 = valid_utf8.replace(b"<body>", b"<body>\xff\xfe", 1)
    assert bad_utf8 != valid_utf8

    b64_head, b64_body = valid_b64.split(b"\n\n", 1)
    damaged_base64 = b64_head + b"\n\n!" + b64_body

    bad_boundary = valid_multi.replace(b'boundary="', b'boundary="broken-', 1)
    assert bad_boundary != valid_multi

    bad_cte = valid_utf8.replace(
        b"Content-Transfer-Encoding: 8bit", b"Content-Transfer-Encoding: bogus", 1
    )
    assert bad_cte != valid_utf8

    with caplog.at_level(logging.WARNING, logger="apps.finance.bank_mails"):
        for broken in (unknown_charset, bad_utf8, damaged_base64, bad_boundary, bad_cte):
            result = read_mail(broken, minor_units=DEFAULT_MINOR_UNITS)
            assert result.kind is BankMailKind.MB_TRANSFER
            assert result.problem is MailProblem.NOT_READ
            _assert_empty_fields(result)

    # Logs carry only the exception type name, never charset names or mail text.
    assert any("UnicodeDecodeError" in record.getMessage() for record in caplog.records)
    assert all("no-such-charset-xyz" not in record.getMessage() for record in caplog.records)


def test_disallowed_charsets_are_not_read_and_clean_text_strips_surrogates() -> None:
    # UTF-7 is outside the charset allow-list.
    utf7_html = (
        (
            "<table>"
            "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
            "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:00</td></tr>"
            "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
            "<tr><td>Nội dung</td><td>SHOP_SURROGATE_TEST</td></tr>"
            "</table>"
        )
        .encode("utf-7")
        .replace(b"_SURROGATE_", b"+2AA-")
    )
    utf7_msg = EmailMessage()
    utf7_msg["Authentication-Results"] = dmarc_pass("mbbank.com.vn")
    utf7_msg["From"] = MB_CARD_SENDER
    utf7_msg["Subject"] = MB_CARD_SUBJECT
    utf7_msg.set_payload(utf7_html)
    utf7_msg["Content-Type"] = 'text/html; charset="utf-7"'

    utf7_result = read_mail(utf7_msg.as_bytes(), minor_units=DEFAULT_MINOR_UNITS)
    assert utf7_result.kind is BankMailKind.MB_CARD
    assert utf7_result.problem is MailProblem.NOT_READ
    _assert_empty_fields(utf7_result)

    # Punycode with a long body is rejected at the allow-list before decoding.
    puny_msg = EmailMessage()
    puny_msg["Authentication-Results"] = dmarc_pass("mbbank.com.vn")
    puny_msg["From"] = MB_CARD_SENDER
    puny_msg["Subject"] = MB_CARD_SUBJECT
    puny_msg.set_payload(b"a-" + (b"a" * 50_000))
    puny_msg["Content-Type"] = 'text/html; charset="punycode"'
    start = time.monotonic()
    puny_result = read_mail(puny_msg.as_bytes(), minor_units=DEFAULT_MINOR_UNITS)
    assert time.monotonic() - start < 1.0
    assert puny_result.kind is BankMailKind.MB_CARD
    assert puny_result.problem is MailProblem.NOT_READ
    _assert_empty_fields(puny_result)

    # Direct check: lone surrogates (category Cs) are still stripped in _clean_text.
    assert _clean_text("SHOP\ud800TEST\udfff") == "SHOPTEST"
    _clean_text("SHOP\ud800TEST").encode("utf-8")


def test_many_boundary_lines_are_refused_while_html_comment_ends_pass() -> None:
    ct_pad = b"; a=b" * 1_400  # under 8 KB header limit
    many_parts = (
        f"Authentication-Results: {dmarc_pass('mbbank.com.vn')}\r\n"
        f"From: {MB_CARD_SENDER}\r\n"
        f"Subject: {MB_CARD_SUBJECT}\r\n".encode()
        + b'Content-Type: multipart/mixed; boundary="b"'
        + ct_pad
        + b"\r\n\r\n"
        + (b"--b\r\n\r\n" * 300)
        + b"--b--\r\n"
    )
    start = time.monotonic()
    refused = read_mail(many_parts, minor_units=DEFAULT_MINOR_UNITS)
    assert time.monotonic() - start < 1.0
    assert refused.kind is BankMailKind.UNKNOWN
    assert refused.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(refused)

    # A normal multipart mail with HTML comment closing lines (`-->`) still reads cleanly.
    comment_lines = "".join("<!-- note\n-->\n" for _ in range(250))
    valid_html = comment_lines + render_rows(
        [
            ("Thông tin thẻ", "400000....4321"),
            ("Ngày, giờ giao dịch", "2026-12-25 08:30:00"),
            ("Giao dịch gần nhất", "-45,000 VND"),
            ("Nội dung", "TIEM CA PHE THU"),
        ]
    )
    with_comments = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=valid_html,
        plain_body="plain fallback",
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    ok = read_mail(with_comments, minor_units=DEFAULT_MINOR_UNITS)
    assert ok.kind is BankMailKind.MB_CARD
    assert ok.problem is MailProblem.NONE
    assert ok.payee == "TIEM CA PHE THU"


def test_slow_inputs_finish_within_one_second() -> None:
    # (a) Many repeated <head> / </style> tags must parse in linear time.
    many_tags = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=("<head>" * 20_000) + ("</style>" * 20_000),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    start = time.monotonic()
    tags_result = read_mail(many_tags, minor_units=DEFAULT_MINOR_UNITS)
    assert time.monotonic() - start < 1.0
    assert tags_result.kind is BankMailKind.MB_CARD
    assert tags_result.problem is MailProblem.NOT_READ

    # (b) Oversized structured header (200 KB Content-Type, both single-line and folded).
    for oversized_ct in (
        b"Content-Type: text/html; " + b"a=b; " * 40_000 + b"\r\n",
        b"Content-Type: text/html" + b";\r\n a=b" * 35_000 + b"\r\n",
    ):
        raw = (
            f"Authentication-Results: {dmarc_pass('mbbank.com.vn')}\r\n"
            f"From: {MB_CARD_SENDER}\r\n"
            f"Subject: {MB_CARD_SUBJECT}\r\n".encode()
            + oversized_ct
            + b"\r\n<p>hi</p>"
        )
        start = time.monotonic()
        res = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
        assert time.monotonic() - start < 1.0
        assert res.kind is BankMailKind.UNKNOWN
        assert res.problem is MailProblem.CHECK_FAILED
        _assert_empty_fields(res)

    # Raw payload over 5 MB is rejected before parsing.
    too_big = mb_card_mail() + (b" " * (5 * 1024 * 1024))
    start = time.monotonic()
    big_result = read_mail(too_big, minor_units=DEFAULT_MINOR_UNITS)
    assert time.monotonic() - start < 1.0
    assert big_result.kind is BankMailKind.UNKNOWN
    assert big_result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(big_result)

    # (c) Long run of digits ending in a non-alphanumeric must not backtrack quadratically.
    long_code = mb_bill_mail(customer_code=("1" * 200_000) + "!")
    start = time.monotonic()
    code_result = read_mail(long_code, minor_units=DEFAULT_MINOR_UNITS)
    assert time.monotonic() - start < 1.0
    assert code_result.kind is BankMailKind.MB_TRANSFER
    assert code_result.problem is MailProblem.NOT_READ
    _assert_empty_fields(code_result)


def test_empty_raw_data_matches_oversized_mail_and_is_never_other() -> None:
    oversized = read_mail(b"x" * (5 * 1024 * 1024 + 1), minor_units=DEFAULT_MINOR_UNITS)
    empty = read_mail(b"", minor_units=DEFAULT_MINOR_UNITS)
    assert empty == oversized
    assert empty == ReadMail(kind=BankMailKind.UNKNOWN, problem=MailProblem.CHECK_FAILED)
    assert empty.is_other is False


def test_field_length_limits_and_content_truncation() -> None:
    ok_200 = read_mail(mb_card_mail(payee="A" * 200), minor_units=DEFAULT_MINOR_UNITS)
    assert ok_200.problem is MailProblem.NONE
    assert ok_200.payee == "A" * 200

    too_long_payee = read_mail(mb_card_mail(payee="A" * 201), minor_units=DEFAULT_MINOR_UNITS)
    assert too_long_payee.kind is BankMailKind.MB_CARD
    assert too_long_payee.problem is MailProblem.NOT_READ
    _assert_empty_fields(too_long_payee)

    too_long_ref = read_mail(mb_transfer_mail(reference="R" * 65), minor_units=DEFAULT_MINOR_UNITS)
    assert too_long_ref.problem is MailProblem.NOT_READ
    _assert_empty_fields(too_long_ref)

    too_long_paid_from = read_mail(momo_mail(paid_from="B" * 101), minor_units=DEFAULT_MINOR_UNITS)
    assert too_long_paid_from.problem is MailProblem.NOT_READ
    _assert_empty_fields(too_long_paid_from)

    long_content = read_mail(mb_transfer_mail(content="C" * 501), minor_units=DEFAULT_MINOR_UNITS)
    assert long_content.problem is MailProblem.NONE
    assert len(long_content.content) == 500
    assert long_content.content == "C" * 500


def test_mail_nested_2000_deep_does_not_raise_and_logs_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    header = (
        f"Authentication-Results: {dmarc_pass('mbbank.com.vn')}\r\n"
        f"From: {MB_TRANSFER_SENDER}\r\n"
        f"Subject: {MB_TRANSFER_SUBJECT}\r\n"
    ).encode()
    multipart_parts = [header]
    for i in range(2000):
        multipart_parts.append(
            f'Content-Type: multipart/mixed; boundary="b{i}"\r\n\r\n--b{i}\r\n'.encode()
        )
    multipart_parts.append(b"Content-Type: text/html\r\n\r\n<p>SECRET-BODY</p>")
    deep_multipart = b"".join(multipart_parts)

    deep_rfc822 = (
        header
        + (b"Content-Type: message/rfc822\r\n\r\n" * 2000)
        + b"Content-Type: text/html\r\n\r\n<p>SECRET-BODY</p>"
    )

    with caplog.at_level(logging.WARNING, logger="apps.finance.bank_mails"):
        mp_result = read_mail(deep_multipart, minor_units=DEFAULT_MINOR_UNITS)
        rfc822_result = read_mail(deep_rfc822, minor_units=DEFAULT_MINOR_UNITS)

    assert mp_result.kind is BankMailKind.UNKNOWN
    assert mp_result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(mp_result)

    assert rfc822_result.kind is BankMailKind.UNKNOWN
    assert rfc822_result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(rfc822_result)
    assert any("RecursionError" in record.getMessage() for record in caplog.records)
    assert all("SECRET-BODY" not in record.getMessage() for record in caplog.records)

    deep_html = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=("<div>" * 2000) + "text" + ("</div>" * 2000),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    html_result = read_mail(deep_html, minor_units=DEFAULT_MINOR_UNITS)
    assert html_result.kind is BankMailKind.MB_CARD
    assert html_result.problem is MailProblem.NOT_READ
    _assert_empty_fields(html_result)


@settings(max_examples=200)
@given(raw=st.binary(max_size=1024))
def test_read_mail_never_raises_on_arbitrary_bytes(raw: bytes) -> None:
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert isinstance(result, ReadMail)
    assert result.kind in set(BankMailKind)
    assert result.problem in set(MailProblem)
    assert len(result.subject) <= 200
    assert len(result.payee) <= 200
    assert len(result.content) <= 500
    assert len(result.reference) <= 64
    assert len(result.paid_from) <= 100
    _assert_utf8_text_fields(result)


_VALID_SAMPLES = (mb_transfer_mail(), mb_bill_mail(), mb_card_mail(), momo_mail())


@settings(max_examples=200)
@given(
    sample_idx=st.integers(min_value=0, max_value=len(_VALID_SAMPLES) - 1),
    ops=st.lists(
        st.tuples(
            st.sampled_from(("change", "insert", "cut")),
            st.integers(min_value=0, max_value=4096),
            st.binary(min_size=1, max_size=32),
        ),
        min_size=1,
        max_size=6,
    ),
)
def test_read_mail_never_raises_on_mutated_valid_mails(
    sample_idx: int,
    ops: list[tuple[str, int, bytes]],
) -> None:
    buf = bytearray(_VALID_SAMPLES[sample_idx])
    for op, pos, chunk in ops:
        if not buf:
            buf.extend(chunk)
            continue
        idx = pos % len(buf)
        if op == "change":
            end = min(len(buf), idx + len(chunk))
            buf[idx:end] = chunk[: end - idx]
        elif op == "insert":
            buf[idx:idx] = chunk
        else:
            del buf[idx : idx + len(chunk)]

    result = read_mail(bytes(buf), minor_units=DEFAULT_MINOR_UNITS)
    assert isinstance(result, ReadMail)
    assert result.kind in set(BankMailKind)
    assert result.problem in set(MailProblem)
    assert len(result.subject) <= 200
    assert len(result.payee) <= 200
    assert len(result.content) <= 500
    assert len(result.reference) <= 64
    assert len(result.paid_from) <= 100
    _assert_utf8_text_fields(result)


# --- 3. Sender checks, DMARC verification and advertising mails -----------------------


@pytest.mark.parametrize(
    "sender",
    [
        f'"{MB_TRANSFER_SENDER}" <scam@evil.example>',
        [MB_TRANSFER_SENDER, "other@evil.example"],
        ["other@evil.example", MB_TRANSFER_SENDER],
        f"{MB_TRANSFER_SENDER}, other@evil.example",
        "mbebanking@mbbank.com.vn.evil.example",
        "mbebanking@fake-mbbank.com.vn",
        f"bank: {MB_TRANSFER_SENDER};",
        "not-an-address",
        "",
        None,
    ],
)
def test_unknown_or_spoofed_sender_with_known_subject_is_check_failed_without_fields(
    sender: str | list[str] | None,
) -> None:
    raw = mb_transfer_mail(sender=sender)
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.UNKNOWN
    assert result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(result)


def test_raw_malformed_from_header_is_check_failed_without_fields() -> None:
    raw = (
        f"Authentication-Results: {dmarc_pass('mbbank.com.vn')}\r\n"
        f"From: <{MB_TRANSFER_SENDER}\r\n"
        f"Subject: {MB_TRANSFER_SUBJECT}\r\n"
        'Content-Type: text/html; charset="utf-8"\r\n\r\n'
        "<p>body</p>\r\n"
    ).encode()
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.UNKNOWN
    assert result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(result)


def test_encoded_words_in_from_and_auth_results_cannot_spoof_sender() -> None:
    valid_raw = mb_transfer_mail()
    encoded_from = valid_raw.replace(
        f"From: {MB_TRANSFER_SENDER}".encode(),
        b"From: mbebanking@=?utf-8?q?mbbank.com.vn?=",
        1,
    )
    assert encoded_from != valid_raw
    res_from = read_mail(encoded_from, minor_units=DEFAULT_MINOR_UNITS)
    assert res_from.kind is BankMailKind.UNKNOWN
    assert res_from.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(res_from)

    spoof_auth_line = (
        b"Authentication-Results: mx.google.com; spf=pass smtp.mailfrom="
        b'"=?utf-8?q?=22=3Bdmarc=3Dpass_header.from=3Dmbbank.com.vn=3Bx=3D=22?=@evil.example"\r\n'
    )
    res_auth = read_mail(
        spoof_auth_line + mb_transfer_mail(auth_results=None), minor_units=DEFAULT_MINOR_UNITS
    )
    assert res_auth.kind is BankMailKind.MB_TRANSFER
    assert res_auth.problem is MailProblem.CHECK_FAILED
    assert res_auth.amount_text == "150000"


@pytest.mark.parametrize(
    "raw_from_line",
    [
        b'From: "=?UTF-8?B?TUJCYW5r?=" <mbebanking@mbbank.com.vn>',
        b"From: =?UTF-8?B?TUJCYW5r?=<mbebanking@mbbank.com.vn>",
        b"From: MB Bank\r\n <mbebanking@mbbank.com.vn>",
    ],
)
def test_harmless_encoded_or_folded_from_forms_are_accepted(raw_from_line: bytes) -> None:
    valid_raw = mb_transfer_mail()
    raw = valid_raw.replace(f"From: {MB_TRANSFER_SENDER}".encode(), raw_from_line, 1)
    assert raw != valid_raw
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.NONE
    assert result.amount_text == "150000"


@pytest.mark.parametrize(
    "auth_results",
    [
        None,
        "mx.google.com; dmarc=fail (p=REJECT) header.from=mbbank.com.vn",
        "mx.google.com; dmarc=fail header.from=mbbank.com.vn; dmarc=pass header.from=mbbank.com.vn",
        "mx.google.com; dmarc=pass header.from=mbbank.com.vn; dmarc=pass header.from=mbbank.com.vn",
        "mx.google.com; dmarc=fail dmarc=pass header.from=mbbank.com.vn",
        "mx.google.com; dmarc=pass header.from=evil.example",
        "mx.google.com; dmarc=pass header.from=sub.mbbank.com.vn",
        "mx.google.com; dmarc=pass header.from=mbbank.com.vn header.from=evil.example",
        "mx.google.com; (dmarc=pass header.from=mbbank.com.vn) spf=pass",
        "mx.google.com; spf=pass ((dmarc=pass header.from=mbbank.com.vn))",
        'mx.google.com; spf=pass reason="dmarc=pass; header.from=mbbank.com.vn"',
        'mx.google.com; dmarc="pass" header.from=mbbank.com.vn',
        'mx.google.com; dmarc=pass header.from="mbbank.com.vn"',
        "mx.google.com",
        "mx.google.com; dmarc=pass (unclosed comment header.from=mbbank.com.vn",
        "mx.google.com; dmarc=pass (trailing-escape\\",
        "mx.google.com; dmarc=pass extra) header.from=mbbank.com.vn",
        'mx.google.com; dmarc=pass reason="unclosed quote header.from=mbbank.com.vn',
        'mx.google.com; dmarc=pass reason="trailing-escape\\',
        'mx.google.com; dmarc=pass"extra" header.from=mbbank.com.vn',
        [
            "mx.google.com; dmarc=fail header.from=mbbank.com.vn",
            dmarc_pass("mbbank.com.vn"),
        ],
        [
            "mail.evil.example; dmarc=pass header.from=mbbank.com.vn",
            dmarc_pass("mbbank.com.vn"),
        ],
        "evil.mx.google.com; dmarc=pass header.from=mbbank.com.vn",
    ],
)
def test_failed_dmarc_marks_check_failed_and_still_reads_fields(
    auth_results: str | list[str] | None,
) -> None:
    raw = mb_transfer_mail(auth_results=auth_results)
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.CHECK_FAILED
    assert result.is_other is False
    assert result.occurred_at == datetime(2026, 12, 25, 9, 15, 0, tzinfo=VN)
    assert result.amount_text == "150000"
    assert result.currency_code == "VND"
    assert result.payee == "NGUYEN VAN TEST - 0000111122"
    assert result.payee_name == "NGUYEN VAN TEST"
    assert result.tail == "6789"


def test_failed_dmarc_with_unreadable_body_keeps_check_failed_without_fields() -> None:
    raw = mb_transfer_mail(amount="(VND) 0.00", auth_results=None)
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(result)


def test_dmarc_accepts_nested_comments_and_escaped_quotes_beside_valid_result() -> None:
    auth = (
        "mx.google.com; "
        'spf=pass (google.com: ok (nested \\) paren) "dmarc=fail") '
        'reason="ignored \\"; dmarc=fail"; '
        "dmarc=pass (p=REJECT sp=REJECT dis=NONE) policy.p=reject header.from=MBBANK.COM.VN; "
    )
    result = read_mail(mb_transfer_mail(auth_results=auth), minor_units=DEFAULT_MINOR_UNITS)
    assert result.problem is MailProblem.NONE
    assert result.amount_text == "150000"


def test_advertising_mail_is_other_with_subject_only() -> None:
    result = read_mail(advertising_mail(), minor_units=DEFAULT_MINOR_UNITS)
    assert result == ReadMail(
        kind=BankMailKind.MB_TRANSFER,
        problem=MailProblem.NONE,
        is_other=True,
        subject="Ưu đãi hoàn tiền tháng 12",
    )

    long_subject = "Khuyến mãi " + ("A" * 250)
    truncated = read_mail(
        advertising_mail(
            sender=MOMO_SENDER, subject=long_subject, auth_results=dmarc_pass("momo.vn")
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert truncated.kind is BankMailKind.MOMO
    assert truncated.problem is MailProblem.NONE
    assert truncated.is_other is True
    assert len(truncated.subject) == 200
    assert truncated.subject == long_subject[:200]
    assert truncated.occurred_at is None
    assert truncated.amount_text == ""

    unknown_other = read_mail(
        advertising_mail(sender="promo@shop.example", subject="Khuyến mãi"),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert unknown_other == ReadMail(
        kind=BankMailKind.UNKNOWN,
        problem=MailProblem.NONE,
        is_other=True,
        subject="Khuyến mãi",
    )


def test_duplicate_subject_header_is_check_failed() -> None:
    raw = mb_transfer_mail(subject=["Ưu đãi", MB_TRANSFER_SUBJECT])
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(result)


def test_momo_known_subject_with_unknown_sender_is_check_failed() -> None:
    raw = momo_mail(sender=f'"{MOMO_SENDER}" <phish@evil.example>', subject=MOMO_SUBJECT)
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.UNKNOWN
    assert result.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(result)


def test_amount_normalizes_fraction_to_currency_decimals_and_drops_zero_fraction() -> None:
    r_one = read_mail(mb_card_mail(amount="-12.3 USD"), minor_units=DEFAULT_MINOR_UNITS)
    r_two = read_mail(mb_card_mail(amount="-12.30 USD"), minor_units=DEFAULT_MINOR_UNITS)
    r_whole = read_mail(mb_card_mail(amount="-12 USD"), minor_units=DEFAULT_MINOR_UNITS)
    r_zero_frac = read_mail(mb_card_mail(amount="-12.00 USD"), minor_units=DEFAULT_MINOR_UNITS)
    assert r_one.problem is MailProblem.NONE
    assert r_one.amount_text == "12.30"
    assert r_two.amount_text == "12.30"
    assert r_whole.amount_text == "12"
    assert r_zero_frac.amount_text == "12"


def test_value_cut_by_markup_and_br_status_are_not_read_for_card_and_momo() -> None:
    # MoMo: 65<div>.000</div>, <p>65</p><p>.000</p>, and 65<div>&nbsp;</div>.000 must not read.
    momo_div_html = (
        "<table>"
        "<tr><td>Thời gian</td><td>2026-12-25 14:20:00</td></tr>"
        "<tr><td>Tổng cộng</td><td>65<div>.000</div></td></tr>"
        "<tr><td>Dịch vụ</td><td>Cửa hàng MoMo</td></tr>"
        "<tr><td>Mã giao dịch</td><td>MOMO999</td></tr>"
        "<tr><td>Nguồn tiền</td><td>Ví MoMo</td></tr>"
        "</table>"
    )
    momo_p_html = (
        "<p>Thời gian</p><p>2026-12-25 14:20:00</p>"
        "<p>Tổng cộng</p><p>65</p><p>.000</p>"
        "<p>Dịch vụ</p><p>Cửa hàng MoMo</p>"
        "<p>Mã giao dịch</p><p>MOMO999</p>"
        "<p>Nguồn tiền</p><p>Ví MoMo</p>"
    )
    momo_nbsp_html = (
        "<table>"
        "<tr><td>Thời gian</td><td>2026-12-25 14:20:00</td></tr>"
        "<tr><td>Tổng cộng</td><td>65<div>&nbsp;</div>.000</td></tr>"
        "<tr><td>Dịch vụ</td><td>Cửa hàng MoMo</td></tr>"
        "<tr><td>Mã giao dịch</td><td>MOMO999</td></tr>"
        "<tr><td>Nguồn tiền</td><td>Ví MoMo</td></tr>"
        "</table>"
    )
    for html in (momo_div_html, momo_p_html, momo_nbsp_html):
        raw = build_raw_mail(
            sender=MOMO_SENDER,
            subject=MOMO_SUBJECT,
            html_body=html,
            auth_results=dmarc_pass("momo.vn"),
        )
        res = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
        assert res.kind is BankMailKind.MOMO
        assert res.problem is MailProblem.NOT_READ

    # MB transfer: (VND) 65<div>,000.00</div> and (VND) 65<div>&nbsp;</div>,000.00 must not read.
    transfer_div_html = (
        "<table>"
        "<tr><td>Tình trạng</td><td>Giao dịch thành công</td></tr>"
        "<tr><td>Ngày, giờ giao dịch</td><td>25-12-2026 08:30:05</td></tr>"
        "<tr><td>Số tiền giao dịch</td><td>(VND) 65<div>,000.00</div></td></tr>"
        "<tr><td>Người thụ hưởng</td><td>NGUYEN VAN TEST - 0000111122</td></tr>"
        "<tr><td>Nội dung chuyển tiền</td><td>Test</td></tr>"
        "<tr><td>Số tham chiếu</td><td>FT999</td></tr>"
        "<tr><td>Tài khoản trích nợ</td><td>MB - 0000006789 (VND)</td></tr>"
        "</table>"
    )
    transfer_nbsp_html = transfer_div_html.replace(
        "(VND) 65<div>,000.00</div>", "(VND) 65<div>&nbsp;</div>,000.00"
    )
    for html in (transfer_div_html, transfer_nbsp_html):
        raw = build_raw_mail(
            sender=MB_TRANSFER_SENDER,
            subject=MB_TRANSFER_SUBJECT,
            html_body=html,
            auth_results=dmarc_pass("mbbank.com.vn"),
        )
        res = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
        assert res.kind is BankMailKind.MB_TRANSFER
        assert res.problem is MailProblem.NOT_READ

    # MB card: shapes that parse validly without the next-piece check (amount / payee cut off).
    card_div_html = (
        "<table>"
        "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:05</td></tr>"
        "<tr><td>Giao dịch gần nhất</td><td>-45 VND<div>,000</div></td></tr>"
        "<tr><td>Nội dung</td><td>TIEM CA PHE</td></tr>"
        "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
        "</table>"
    )
    card_nbsp_html = (
        "<table>"
        "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:05</td></tr>"
        "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
        "<tr><td>Nội dung</td><td>SHOP<div>&nbsp;</div>.COM</td></tr>"
        "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
        "</table>"
    )
    card_p_html = (
        "<p>Ngày, giờ giao dịch</p><p>2026-12-25 08:30:05</p>"
        "<p>Giao dịch gần nhất</p><p>-45,000 VND</p>"
        "<p>Nội dung</p><p>SHOP</p><p>, INC</p>"
        "<p>Thông tin thẻ</p><p>400000....4321</p>"
    )
    for html in (card_div_html, card_nbsp_html, card_p_html):
        raw = build_raw_mail(
            sender=MB_CARD_SENDER,
            subject=MB_CARD_SUBJECT,
            html_body=html,
            auth_results=dmarc_pass("mbbank.com.vn"),
        )
        res = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
        assert res.kind is BankMailKind.MB_CARD
        assert res.problem is MailProblem.NOT_READ

    # "Tình trạng:<br>Thất bại" inside one piece must make card and MoMo NOT_READ.
    card_br_status = build_raw_mail(
        sender=MB_CARD_SENDER,
        subject=MB_CARD_SUBJECT,
        html_body=(
            "<table>"
            "<tr><td>Tình trạng:<br>Thất bại</td><td></td></tr>"
            "<tr><td>Ngày, giờ giao dịch</td><td>2026-12-25 08:30:05</td></tr>"
            "<tr><td>Giao dịch gần nhất</td><td>-45,000 VND</td></tr>"
            "<tr><td>Nội dung</td><td>TIEM CA PHE</td></tr>"
            "<tr><td>Thông tin thẻ</td><td>400000....4321</td></tr>"
            "</table>"
        ),
        auth_results=dmarc_pass("mbbank.com.vn"),
    )
    momo_br_status = build_raw_mail(
        sender=MOMO_SENDER,
        subject=MOMO_SUBJECT,
        html_body=(
            "<table>"
            "<tr><td>Tình trạng:<br>Thất bại</td><td></td></tr>"
            "<tr><td>Thời gian</td><td>2026-12-25 14:20:00</td></tr>"
            "<tr><td>Tổng cộng</td><td>65.000</td></tr>"
            "<tr><td>Dịch vụ</td><td>Cửa hàng MoMo</td></tr>"
            "<tr><td>Mã giao dịch</td><td>MOMO999</td></tr>"
            "<tr><td>Nguồn tiền</td><td>Ví MoMo</td></tr>"
            "</table>"
        ),
        auth_results=dmarc_pass("momo.vn"),
    )
    assert (
        read_mail(card_br_status, minor_units=DEFAULT_MINOR_UNITS).problem is MailProblem.NOT_READ
    )
    assert (
        read_mail(momo_br_status, minor_units=DEFAULT_MINOR_UNITS).problem is MailProblem.NOT_READ
    )


def test_year_before_2000_is_not_read() -> None:
    for occurred in ("0001-01-01 00:00:00", "1999-12-31 23:59:59"):
        res = read_mail(mb_card_mail(occurred=occurred), minor_units=DEFAULT_MINOR_UNITS)
        assert res.kind is BankMailKind.MB_CARD
        assert res.problem is MailProblem.NOT_READ


def test_payee_name_returns_empty_for_unshaped_mb_transfer_and_read_mail_hides_fields_in_repr() -> (
    None
):
    assert payee_name(BankMailKind.MB_TRANSFER, "NGUYEN VAN A 0000111122") == ""
    assert payee_name(BankMailKind.MB_TRANSFER, "0000111122") == ""
    parsed = read_mail(
        mb_transfer_mail(
            payee="SECRET PAYEE - 0000111122 (VCB)",
            content="SECRET CONTENT",
            amount="(VND) 987,654.00",
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert parsed.problem is MailProblem.NONE
    text = repr(parsed)
    for secret in ("SECRET PAYEE", "SECRET CONTENT", "987654", "0000111122"):
        assert secret not in text

    bill = read_mail(
        mb_bill_mail(
            customer_code="SECRET998877",
            content="SECRET BILL CONTENT",
            amount="(VND) 654,321.00",
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert bill.problem is MailProblem.NONE
    bill_repr = repr(bill)
    for secret in ("Thanh toán hóa đơn", "SECRET998877", "SECRET BILL CONTENT", "654321"):
        assert secret not in bill_repr


# --- 4. MB bill payment mails ---------------------------------------------------------


_OLD_ACCOUNT_CODE = re.compile(r"[A-Za-z0-9]*[0-9][A-Za-z0-9]*")


@settings(max_examples=200)
@given(
    text=st.one_of(
        st.text(alphabet="abcABC019 -_!()", max_size=24),
        st.text(max_size=24),
    )
)
def test_mb_account_code_matches_same_short_strings_as_old_pattern(text: str) -> None:
    assert bool(_MB_BILL_CODE.fullmatch(text)) == bool(_OLD_ACCOUNT_CODE.fullmatch(text))


@pytest.mark.parametrize("layout", ["table", "divs"])
@pytest.mark.parametrize("encoding", ["utf-8", "base64", "quoted-printable"])
def test_mb_bill_reads_every_field_across_layouts_and_encodings(
    layout: Layout, encoding: Encoding
) -> None:
    result = read_mail(
        mb_bill_mail(layout=layout, encoding=encoding),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert result == ReadMail(
        kind=BankMailKind.MB_TRANSFER,
        problem=MailProblem.NONE,
        is_other=False,
        subject="",
        occurred_at=datetime(2026, 12, 22, 9, 15, 0, tzinfo=VN),
        amount_text="150000",
        currency_code="VND",
        payee="Thanh toán hóa đơn - 0000111122",
        content="Mã khách hàng 0000111122",
        reference="26356000000000001",
        tail="6789",
        paid_from="",
        payee_name="Thanh toán hóa đơn",
    )
    assert payee_name(result.kind, result.payee) == "Thanh toán hóa đơn"
    assert (
        mail_note(result.kind, result.payee, result.content)
        == "Thanh toán hóa đơn · Mã khách hàng 0000111122"
    )


def test_mb_bill_content_keeps_extra_text_and_skips_generic_variants() -> None:
    extra = read_mail(
        mb_bill_mail(content="TIEN DIEN THANG 12"),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert extra.problem is MailProblem.NONE
    assert extra.content == "Mã khách hàng 0000111122 · TIEN DIEN THANG 12"
    assert (
        mail_note(extra.kind, extra.payee, extra.content)
        == "Thanh toán hóa đơn · Mã khách hàng 0000111122 · TIEN DIEN THANG 12"
    )

    longer = read_mail(
        mb_bill_mail(content="THANH TOAN HOA DON DIEN"),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert longer.problem is MailProblem.NONE
    assert longer.content == "Mã khách hàng 0000111122 · THANH TOAN HOA DON DIEN"

    for generic in (
        "",
        "thanh toan hoa don",
        "Thanh toán hóa đơn",
        "THANH TOÁN HÓA ĐƠN",
        unicodedata.normalize("NFD", "Thanh toán hóa đơn"),
        "Thanh toán hoá đơn",
        "  Thanh   toán   hóa   đơn  ",
    ):
        res = read_mail(mb_bill_mail(content=generic), minor_units=DEFAULT_MINOR_UNITS)
        assert res.problem is MailProblem.NONE
        assert res.content == "Mã khách hàng 0000111122"
        assert (
            mail_note(res.kind, res.payee, res.content)
            == "Thanh toán hóa đơn · Mã khách hàng 0000111122"
        )

    content_300 = "x" * 300
    long_content = read_mail(
        mb_bill_mail(content=content_300),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert long_content.problem is MailProblem.NONE
    assert long_content.content == f"Mã khách hàng 0000111122 · {content_300}"

    truncated = read_mail(
        mb_bill_mail(content="x" * 600),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert truncated.problem is MailProblem.NONE
    assert len(truncated.content) == 500
    assert truncated.content.startswith("Mã khách hàng 0000111122 · ")

    upper_type = read_mail(
        mb_bill_mail(
            transaction_type=unicodedata.normalize("NFD", "THANH TOÁN HÓA ĐƠN"),
            customer_code="PE0100012345",
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert upper_type.problem is MailProblem.NONE
    assert upper_type.payee == "Thanh toán hóa đơn - PE0100012345"
    assert upper_type.payee_name == "Thanh toán hóa đơn"
    assert upper_type.content == "Mã khách hàng PE0100012345"


def test_mb_bill_two_codes_give_different_payee_keys() -> None:
    electric = read_mail(
        mb_bill_mail(customer_code="PE0100012345"),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    water = read_mail(
        mb_bill_mail(customer_code="0000111122"),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert electric.problem is MailProblem.NONE
    assert water.problem is MailProblem.NONE
    assert electric.payee_name == water.payee_name == "Thanh toán hóa đơn"
    assert payee_key(electric.payee) != payee_key(water.payee)


def _bill_rows_without(drop_label: str) -> list[tuple[str, str]]:
    return [(label, value) for label, value in MB_BILL_ROWS if label != drop_label]


def _bill_in_paragraphs_with_empty_content() -> bytes:
    html_body = "".join(
        f"<p>{label}</p><p>{'' if label == 'Nội dung chuyển tiền' else value}</p>"
        for label, value in MB_BILL_ROWS
    )
    return build_raw_mail(
        sender=MB_TRANSFER_SENDER,
        subject=MB_TRANSFER_SUBJECT,
        html_body=f"<html><body>{html_body}</body></html>",
        auth_results=dmarc_pass("mbbank.com.vn"),
    )


@pytest.mark.parametrize(
    "raw",
    [
        # Customer code missing, empty, twice, two words, or without a digit.
        mb_bill_mail(rows=_bill_rows_without("Mã khách hàng")),
        mb_bill_mail(customer_code=""),
        mb_bill_mail(
            rows=[*MB_BILL_ROWS, ("Mã khách hàng", "0000999988")],
        ),
        mb_bill_mail(customer_code="000011 1122"),
        mb_bill_mail(customer_code="EVN - 0000111122"),
        mb_bill_mail(customer_code="0000111122 (EVN)"),
        mb_bill_mail(customer_code="KHACHHANG"),
        # Transaction type missing, twice, or another type without a payee.
        mb_bill_mail(rows=_bill_rows_without("Loại giao dịch")),
        mb_bill_mail(
            rows=[*MB_BILL_ROWS, ("Loại giao dịch", "Thanh toán hóa đơn")],
        ),
        mb_bill_mail(transaction_type="Chuyển tiền nhanh"),
        mb_bill_mail(
            rows=[
                (label, "Chuyển tiền nhanh" if label == "Loại giao dịch" else value)
                for label, value in _bill_rows_without("Mã khách hàng")
            ]
        ),
        # Non-success status.
        mb_bill_mail(status="Giao dịch không thành công"),
        mb_bill_mail(status="Đang xử lý"),
        # Bill that also carries an empty, doubled, or broken "Người thụ hưởng".
        mb_bill_mail(rows=[*MB_BILL_ROWS, ("Người thụ hưởng", "")]),
        mb_bill_mail(
            rows=[
                *MB_BILL_ROWS,
                ("Người thụ hưởng", "NGUYEN VAN A - 0000111122"),
                ("Người thụ hưởng", "NGUYEN VAN B - 0000333344"),
            ]
        ),
        mb_bill_mail(
            rows=[*MB_BILL_ROWS, ("Người thụ hưởng", "NGUYEN VAN A")],
        ),
        mb_bill_mail(
            rows=[*MB_BILL_ROWS, ("Người thụ hưởng<br>extra", "NGUYEN VAN A - 111122")],
            escape=False,
        ),
        mb_bill_mail(
            rows=[*MB_BILL_ROWS, (f"Người thụ hưởng<br>{'x' * 300}", "NGUYEN VAN A - 111122")],
            escape=False,
        ),
        # Label repeated as another field's value (label then stands twice), and over-long code.
        mb_bill_mail(reference="Loại giao dịch"),
        mb_bill_mail(content="Mã khách hàng"),
        mb_bill_mail(customer_code="Số tiền giao dịch"),
        mb_bill_mail(customer_code="1" * 185),
        # Bill labels rejected by _LABELS when they stand in as another field's value.
        mb_transfer_mail(reference="Loại giao dịch"),
        mb_transfer_mail(content="Mã khách hàng"),
        mb_transfer_mail(reference="Cách thức lệnh"),
        mb_transfer_mail(reference="Ngày nhập lệnh"),
        mb_transfer_mail(reference="Thời gian"),
        _bill_in_paragraphs_with_empty_content(),
    ],
)
def test_mb_bill_invalid_variants_are_not_read(raw: bytes) -> None:
    result = read_mail(raw, minor_units=DEFAULT_MINOR_UNITS)
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.NOT_READ
    _assert_empty_fields(result)


def test_mb_transfer_with_transaction_type_and_good_payee_reads_as_transfer() -> None:
    fast_transfer = read_mail(
        mb_transfer_mail(
            rows=[
                ("Ngày, giờ giao dịch", "25-12-2026 09:15:00"),
                ("Loại giao dịch", "Chuyển tiền nhanh 24/7"),
                ("Số tham chiếu", "FT26359000001"),
                ("Tài khoản trích nợ", "MB - 0000996789 (VND)"),
                ("Người thụ hưởng", "NGUYEN VAN TEST - 0000111122 (VCB)"),
                ("Số tiền giao dịch", "(VND) 150,000.00"),
                ("Nội dung chuyển tiền", "chuyen tien an trua"),
                ("Tình trạng", "Giao dịch thành công"),
            ]
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert fast_transfer.problem is MailProblem.NONE
    assert fast_transfer.payee == "NGUYEN VAN TEST - 0000111122 (VCB)"
    assert fast_transfer.payee_name == "NGUYEN VAN TEST"
    assert fast_transfer.content == "chuyen tien an trua"

    bill_type_with_payee = read_mail(
        mb_bill_mail(
            rows=[
                *MB_BILL_ROWS,
                ("Người thụ hưởng", "CONG TY DIEN LUC - 0000888899"),
            ]
        ),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert bill_type_with_payee.problem is MailProblem.NONE
    assert bill_type_with_payee.payee == "CONG TY DIEN LUC - 0000888899"
    assert bill_type_with_payee.payee_name == "CONG TY DIEN LUC"
    assert bill_type_with_payee.content == "THANH TOAN HOA DON"


@pytest.mark.parametrize(
    "auth_results",
    [None, "mx.google.com; dmarc=fail header.from=mbbank.com.vn"],
)
def test_mb_bill_failed_dmarc_keeps_check_failed_and_reads_fields(
    auth_results: str | None,
) -> None:
    result = read_mail(
        mb_bill_mail(auth_results=auth_results),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert result.kind is BankMailKind.MB_TRANSFER
    assert result.problem is MailProblem.CHECK_FAILED
    assert result.is_other is False
    assert result.occurred_at == datetime(2026, 12, 22, 9, 15, 0, tzinfo=VN)
    assert result.amount_text == "150000"
    assert result.currency_code == "VND"
    assert result.payee == "Thanh toán hóa đơn - 0000111122"
    assert result.payee_name == "Thanh toán hóa đơn"
    assert result.content == "Mã khách hàng 0000111122"
    assert result.tail == "6789"

    unreadable = read_mail(
        mb_bill_mail(customer_code="", auth_results=auth_results),
        minor_units=DEFAULT_MINOR_UNITS,
    )
    assert unreadable.kind is BankMailKind.MB_TRANSFER
    assert unreadable.problem is MailProblem.CHECK_FAILED
    _assert_empty_fields(unreadable)
