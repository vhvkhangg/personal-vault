"""A date is picked from a calendar, and typed and shown day first (docs/plans/gaps-12b-dates.md).

Django's Vietnamese locale names no input formats, so the American ones applied: "05/12/2026" was
stored as 12 May without a word. The pages are sent here as a browser sends them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
from django import forms
from django.contrib.admin.widgets import AdminSplitDateTime
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format, localize

from apps.feed import services as feed
from apps.feed.models import Article
from apps.feed.tests.factories import ARTICLE_URL, article
from apps.finance import mails, recurring
from apps.finance import services as finance
from apps.finance.adapters import RawMail
from apps.finance.models import BankMail, LedgerEntry, LedgerFlow, Recurring, Wallet
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.finance.tests.mail_samples import mb_card_mail
from apps.location.models import Place
from apps.location.tests.factories import make_place
from apps.people import services as people
from apps.people.models import Account, FollowDecision, FollowStatus
from apps.people.tests.factories import make_account, tiktok
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.money import display_amount
from shared.partial_date import INVALID_DATE_MESSAGE
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, make_owner_client
from tests.test_number_boxes import _admin_forms, _all_errors, _change_url, _read
from tests.test_owner_text import _app_classes

PRIVATE = PrivacyMode.PRIVATE
NOW = datetime(2026, 12, 25, 10, tzinfo=UTC)
START = date(2025, 1, 1)
DEC_1 = date(2026, 12, 1)
DEC_5 = date(2026, 12, 5)
DATE_MESSAGE = "Ngày viết như 29/12/2026 (ngày/tháng/năm)."
DATETIME_MESSAGE = "Ngày giờ viết như 29/12/2026 09:30."
READ = {
    "29/12/2026": date(2026, 12, 29),
    "5/12/2026": DEC_5,
    "05/12/2026": DEC_5,
    "05-12-2026": DEC_5,
    "2026-12-29": date(2026, 12, 29),
}
REFUSED = ("12/29/2026", "31/02/2026", "5/12/26", "5/12", "Dec 5 2026")


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(NOW))


# --- what a box reads and shows ------------------------------------------------------------


@pytest.mark.parametrize(("typed", "day"), READ.items())
def test_a_date_is_read_day_first(typed: str, day: date) -> None:
    assert forms.DateField().clean(typed) == day


@pytest.mark.parametrize("typed", REFUSED)
def test_a_date_written_otherwise_is_refused_and_never_guessed(typed: str) -> None:
    with pytest.raises(forms.ValidationError) as refused:
        forms.DateField().clean(typed)
    assert refused.value.messages == [DATE_MESSAGE]


@pytest.mark.parametrize(("typed", "day"), READ.items())
@pytest.mark.parametrize(
    ("clock", "hour", "minute", "second"),
    [("", 0, 0, 0), (" 09:30", 9, 30, 0), (" 09:30:15", 9, 30, 15)],
)
def test_a_moment_is_read_day_first(
    typed: str, day: date, clock: str, hour: int, minute: int, second: int
) -> None:
    read = forms.DateTimeField().clean(f"{typed}{clock}")
    assert timezone.localtime(read).replace(tzinfo=None) == datetime(
        day.year, day.month, day.day, hour, minute, second
    )


@pytest.mark.parametrize("clock", ["", " 09:30"])
@pytest.mark.parametrize("typed", REFUSED)
def test_a_moment_written_otherwise_is_refused(typed: str, clock: str) -> None:
    with pytest.raises(forms.ValidationError) as refused:
        forms.DateTimeField().clean(f"{typed}{clock}")
    assert refused.value.messages == [DATETIME_MESSAGE]


def _split() -> forms.SplitDateTimeField:
    return forms.SplitDateTimeField(widget=AdminSplitDateTime)


@pytest.mark.parametrize(("typed", "day"), READ.items())
def test_the_split_box_of_the_admin_reads_day_first(typed: str, day: date) -> None:
    read = timezone.localtime(_split().clean([typed, "09:30"]))
    assert (read.date(), read.hour, read.minute) == (day, 9, 30)


@pytest.mark.parametrize("typed", REFUSED)
def test_the_split_box_of_the_admin_refuses_the_rest(typed: str) -> None:
    with pytest.raises(forms.ValidationError) as refused:
        _split().clean([typed, "09:30"])
    assert refused.value.messages == [DATE_MESSAGE]


def test_dates_and_numbers_are_shown_as_before() -> None:
    assert localize(DEC_5) == date_format(DEC_5) == "Ngày 05 tháng 12 năm 2026"
    assert date_format(DEC_5, "SHORT_DATE_FORMAT") == "05-12-2026"
    assert localize(datetime(2026, 12, 5, 9, 30)) == "09:30 Ngày 05 tháng 12 năm 2026"
    assert localize(Decimal("1234.5")) == "1234,5"
    assert localize(1234567) == "1234567"
    assert display_amount(1234567, minor_units=0) == "1 234 567"


# --- each date box, sent as a browser sends it ---------------------------------------------


@dataclass(frozen=True)
class _Page:
    url: str
    box: str
    stored: Callable[[], date | None]  # the stored day, read again
    record: Callable[[], str]  # the page that shows the stored day
    shown_in: str  # its box there
    also: Mapping[str, str] = field(default_factory=dict)


def _only(rows: Any, column: str) -> Callable[[], date | None]:
    return lambda: cast("date | None", rows.objects.values_list(column, flat=True).first())


def _record(label: str, rows: Any) -> Callable[[], str]:
    return lambda: _change_url(label, rows.objects.get().pk)


def _page(
    label: str, rows: Any, box: str, *, pk: object = None, also: Mapping[str, str] | None = None
) -> _Page:
    url = reverse(f"admin:{label}_add") if pk is None else _change_url(label, pk)
    return _Page(url, box, _only(rows, box), _record(label, rows), box, also or {})


def _ledger_add() -> _Page:
    make_wallet(opened_on=START)
    also = {"amount": "45000", "category": str(make_category().pk)}
    return _page("finance_ledgerentry", LedgerEntry, "occurred_on", also=also)


def _ledger_change() -> _Page:
    entry = book(make_wallet(opened_on=START), make_category(), "45000", occurred_on=DEC_1)
    return _page("finance_ledgerentry", LedgerEntry, "occurred_on", pk=entry.pk)


def _wallet_add() -> _Page:
    also = {"name": "Ví mẫu", "wallet_type": "cash", "opening_balance_text": "1500000"}
    return _page("finance_wallet", Wallet, "opened_on", also=also)


def _wallet_change() -> _Page:
    return _page("finance_wallet", Wallet, "opened_on", pk=make_wallet(opened_on=START).pk)


def _repeat_add(box: str) -> _Page:
    make_wallet(opened_on=START)
    also = {
        "name": "Khoản mẫu", "amount": "1000", "category": str(make_category().pk),
        "first_on": "01/12/2026",
    }  # fmt: skip
    return _page("finance_recurring", Recurring, box, also=also)


def _a_repeat(first_on: date) -> Recurring:
    return finance.create_recurring(
        mode=PRIVATE,
        now=datetime(2026, 12, 1, 2, tzinfo=UTC),
        name="Khoản mẫu",
        flow=LedgerFlow.EXPENSE,
        wallet_id=make_wallet(opened_on=START).pk,
        category_id=make_category().pk,
        amount="1000",
        first_on=first_on,
    )


def _repeat_change(box: str) -> _Page:
    return _page("finance_recurring", Recurring, box, pk=_a_repeat(DEC_1).pk)


def _decision_page(url: str, also: Mapping[str, str]) -> _Page:
    return _Page(
        url,
        "new_decided_on",
        _only(FollowDecision, "decided_on"),
        _record("people_followdecision", FollowDecision),
        "decided_on",
        {"new_status": FollowStatus.FOLLOWED, **also},
    )


def _decision_with_a_new_account() -> _Page:
    also = {"name": "Tài khoản mẫu", "platform": str(tiktok().pk), "handle": "mau"}
    return _decision_page(reverse("admin:people_account_add"), also)


def _decision_of_an_account() -> _Page:
    return _decision_page(_change_url("people_account", make_account().pk), {})


def _decision_change() -> _Page:
    decision = people.add_decision(
        make_account().pk, mode=PRIVATE, now=NOW, status=FollowStatus.FOLLOWED, decided_on=DEC_1
    )
    return _page("people_followdecision", FollowDecision, "decided_on", pk=decision.pk)


def _published_day() -> date | None:
    saved = Article.objects.first()
    if saved is None or saved.published_at is None:
        return None
    return timezone.localtime(saved.published_at).date()


def _article_page(url: str, also: Mapping[str, str]) -> _Page:
    box = "published_at_0"
    also = {"published_at_1": "09:30", **also}
    return _Page(url, box, _published_day, _record("feed_article", Article), box, also)


def _article_add() -> _Page:
    also = {"name": "Bài mẫu", "url": ARTICLE_URL}
    return _article_page(reverse("admin:feed_article_add"), also)


def _article_change() -> _Page:
    pk = article().pk
    published = datetime(2026, 12, 1, 2, 30, tzinfo=UTC)
    feed.update_article(pk, mode=PRIVATE, now=NOW, changes={"published_at": published})
    return _article_page(_change_url("feed_article", pk), {})


PAGES: dict[str, Callable[[], _Page]] = {
    "new ledger entry": _ledger_add,
    "ledger entry": _ledger_change,
    "new wallet": _wallet_add,
    "wallet": _wallet_change,
    "new repeat, first day": lambda: _repeat_add("first_on"),
    "new repeat, last day": lambda: _repeat_add("last_on"),
    "repeat, first day": lambda: _repeat_change("first_on"),
    "repeat, last day": lambda: _repeat_change("last_on"),
    "decision with a new account": _decision_with_a_new_account,
    "decision of an account": _decision_of_an_account,
    "decision": _decision_change,
    "new article": _article_add,
    "article": _article_change,
}


def _save(client: Client, page: _Page, typed: str) -> Any:
    opened = client.get(page.url)
    assert opened.status_code == 200
    sent = _read(opened)
    for name, text in {**page.also, page.box: typed}.items():
        sent.type_into(name, text)
    return client.post(page.url, sent.data)


def _records() -> tuple[int, ...]:
    kinds: tuple[Any, ...] = (LedgerEntry, Wallet, Recurring, Account, FollowDecision, Article)
    return (*(kind.objects.count() for kind in kinds), SyncChange.objects.count())


@pytest.mark.django_db
@pytest.mark.parametrize("name", PAGES)
def test_a_typed_date_is_stored_and_shown_day_first(name: str) -> None:
    client = make_owner_client()
    page = PAGES[name]()

    response = _save(client, page, "05/12/2026")

    assert response.status_code == 302, _all_errors(response)
    assert page.stored() == DEC_5
    url = page.record()
    shown = _read(client.get(url))
    assert shown.data[page.shown_in] == ["05/12/2026"]
    changes = SyncChange.objects.count()
    assert client.post(url, shown.data).status_code == 302
    assert SyncChange.objects.count() == changes
    assert page.stored() == DEC_5


@pytest.mark.django_db
@pytest.mark.parametrize("name", PAGES)
def test_a_mistyped_date_is_refused_once_and_stays_in_the_box(name: str) -> None:
    client = make_owner_client()
    page = PAGES[name]()
    before = (page.stored(), _records())

    response = _save(client, page, "12/29/2026")

    assert response.status_code == 200
    assert _all_errors(response) == [DATE_MESSAGE]
    assert response.content.decode().count(DATE_MESSAGE) == 1
    assert _read(response).data[page.box] == ["12/29/2026"]
    assert (page.stored(), _records()) == before


@pytest.mark.django_db
@pytest.mark.parametrize("box", ["first_on", "last_on"])
@pytest.mark.parametrize("typed", ["31/12/1899", "01/01/2101"])
def test_a_repeat_outside_the_range_of_years_keeps_its_own_sentence(box: str, typed: str) -> None:
    client = make_owner_client()

    response = _save(client, _repeat_change(box), typed)

    assert _all_errors(response) == [finance.InvalidRecurringDateRange.public_message]


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["new article", "article"])
@pytest.mark.parametrize("time", ["", "9h30"], ids=["a day alone", "a mistyped time"])
def test_the_day_of_an_article_without_its_time_is_refused_with_what_to_do(
    name: str, time: str
) -> None:
    client = make_owner_client()
    page = PAGES[name]()
    before = (page.stored(), _records())

    response = _save(
        client, replace(page, also={**page.also, "published_at_1": time}), "05/12/2026"
    )

    assert response.status_code == 200
    assert _all_errors(response) == ["Cần cả giờ, ví dụ 09:30."]
    kept = _read(response).data
    assert (kept["published_at_0"], kept["published_at_1"]) == (["05/12/2026"], [time])
    assert (page.stored(), _records()) == before


# --- a day the app fills in ----------------------------------------------------------------


def _from_a_repeat() -> str:
    repeat = _a_repeat(DEC_5)
    row = recurring.review_row_for(repeat.pk, DEC_5, mode=PRIVATE, today=timezone.localdate(NOW))
    assert row is not None
    return f"repeat={repeat.pk}&due=2026-12-05&state={row.state}"


def _from_a_mail() -> str:
    make_wallet(opened_on=START, mail_tails="4321")
    raw = mb_card_mail(occurred="2026-12-05 08:30:00")
    sent = datetime(2026, 12, 5, 1, 31, tzinfo=UTC)
    finance.take_mails([RawMail("mau", sent, raw)], mailbox="a" * 64, now=NOW)
    mail = BankMail.objects.get()
    return f"mail={mail.pk}&state={mails.waiting_row_state(mail.pk, mode=PRIVATE)}"


def _from_a_wallet_check() -> str:
    wallet = make_wallet(opened_on=START)
    check = finance.create_wallet_check(
        wallet.pk, mode=PRIVATE, now=NOW, balance="1400000", checked_on=DEC_5
    )
    return f"check={check.pk}"


@pytest.mark.django_db
@pytest.mark.parametrize("source", [_from_a_repeat, _from_a_mail, _from_a_wallet_check])
def test_a_day_the_app_fills_in_is_shown_day_first_and_stored(source: Callable[[], str]) -> None:
    client = make_owner_client()
    url = f"{reverse('admin:finance_ledgerentry_add')}?{source()}"
    category = make_category("Danh mục khác")

    filled = _read(client.get(url))
    assert filled.data["occurred_on"] == ["05/12/2026"]
    filled.type_into("category", str(category.pk))
    response = client.post(url, filled.data)

    assert response.status_code == 302, _all_errors(response)
    assert LedgerEntry.objects.get().occurred_on == DEC_5


# --- Ghé gần nhất: a day, a month or a year --------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("typed", "stored", "shown"),
    [
        ("29/11/2026", "2026-11-29", "29/11/2026"),
        ("12/2026", "2026-12", "12/2026"),
        ("2026", "2026", "2026"),
        ("", "", ""),
    ],
)
def test_the_last_visit_still_takes_a_part_of_a_date(typed: str, stored: str, shown: str) -> None:
    client = make_owner_client()
    url = _change_url("location_place", make_place(last_visited_on="01/11/2026").pk)
    page = _read(client.get(url))
    assert page.data["last_visited_on"] == ["01/11/2026"]
    page.type_into("last_visited_on", typed)

    assert client.post(url, page.data).status_code == 302

    assert Place.objects.get().last_visited_on == stored
    assert (_read(client.get(url)).data.get("last_visited_on") or [""]) == [shown]


@pytest.mark.django_db
def test_the_last_visit_keeps_its_own_refusal() -> None:
    client = make_owner_client()
    url = _change_url("location_place", make_place().pk)
    page = _read(client.get(url))
    page.type_into("last_visited_on", "12/29/2026")

    response = client.post(url, page.data)

    assert _all_errors(response) == [INVALID_DATE_MESSAGE]
    assert _read(response).data["last_visited_on"] == ["12/29/2026"]


# --- the calendar is on every page with a date box -------------------------------------------

CALENDAR_FILES = (
    "admin/js/core.js",
    "admin/js/calendar.js",
    "admin/js/admin/DateTimeShortcuts.js",
    "vault/date-box.js",
)


def _last_visit() -> _Page:
    return _page("location_place", Place, "last_visited_on", pk=make_place().pk)


@pytest.mark.django_db
@pytest.mark.parametrize("name", [*PAGES, "place"])
def test_a_page_with_a_date_box_has_the_calendar(name: str) -> None:
    client = make_owner_client()
    page = {**PAGES, "place": _last_visit}[name]()

    html = client.get(page.url).content.decode()

    box = re.search(rf'<input\b[^>]*name="{page.box}"[^>]*>', html)
    assert box is not None
    assert 'type="text"' in box.group()
    assert re.search(r'class="[^"]*\bvDateField\b', box.group())
    if page.box != "published_at_0":  # Django's own split box
        assert 'autocomplete="off"' in box.group()
    for script in (*(f"/static/{path}" for path in CALENDAR_FILES), reverse("admin:jsi18n")):
        assert html.count(f'<script src="{script}"') == 1, script


@pytest.mark.django_db
def test_the_calendar_writes_a_day_as_the_box_reads_it() -> None:
    script = make_owner_client().get(reverse("admin:jsi18n")).content.decode()
    _, marker, rest = script.partition("django.formats = ")
    assert marker
    formats, _ = json.JSONDecoder().raw_decode(rest)
    assert formats["DATE_INPUT_FORMATS"] == ["%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"]


HELP = {
    "new ledger entry": "Ví dụ: 29/12/2026. Để trống: hôm nay. Không sau hôm nay.",
    "ledger entry": "Ví dụ: 29/12/2026. Không sau hôm nay.",
    "new wallet": "Ví dụ: 29/12/2026. Ngày tính số dư đầu. Để trống: hôm nay.",
    "wallet": "Ví dụ: 29/12/2026. Ngày tính số dư đầu.",
    "new repeat, first day": (
        "Ví dụ: 29/12/2026. Các lần sau tính từ ngày này. Ngày 31 thì tháng ngắn dùng ngày cuối "
        "tháng. Ngày đã qua cũng được: app chỉ nhắc từ hôm nay."
    ),
    "new repeat, last day": (
        "Ví dụ: 29/12/2026. Để trống nếu chưa biết khi nào hết. Ví dụ trả góp: ngày của lần cuối."
    ),
    "decision of an account": "Ví dụ: 29/12/2026. Trống: hôm nay.",
    "decision": "Ví dụ: 29/12/2026. Không sau hôm nay.",
    "new article": "Ví dụ: 29/12/2026, giờ 09:30. Để trống cả hai được.",
}


@pytest.mark.django_db
@pytest.mark.parametrize("name", HELP)
def test_a_date_box_gives_an_example(name: str) -> None:
    client = make_owner_client()
    page = PAGES[name]()

    form = client.get(page.url).context["adminform"].form

    assert form[page.box.removesuffix("_0")].help_text == HELP[name]


# --- a new module cannot bring the American order back ---------------------------------------


def _date_parts(fields: Mapping[str, forms.Field]) -> Iterator[tuple[str, Any, forms.Widget]]:
    """Each box for a date or a moment: its name, the field that reads it, what draws it."""
    for name, found in fields.items():
        if isinstance(found, forms.SplitDateTimeField):
            widget = found.widget
            drawn = widget.widgets[0] if isinstance(widget, forms.MultiWidget) else widget
            yield name, found.fields[0], drawn
        elif isinstance(found, (forms.DateField, forms.DateTimeField)):
            yield name, found, found.widget


def _wrong_dates(where: str, fields: Mapping[str, forms.Field], scripts: str | None) -> list[str]:
    """`scripts`: the script tags of the form, or None for a class that is not on a page."""
    wrong = []
    for name, found, widget in _date_parts(fields):
        read = found.clean("05/12/2026")
        if (read.date() if isinstance(read, datetime) else read) != DEC_5:
            wrong.append(f"{where}.{name} does not read the day first")
        if getattr(widget, "input_type", "") == "date":
            continue  # the browser's own picker, which sends 2026-12-05
        if "vDateField" not in str(widget.attrs.get("class", "")).split():
            wrong.append(f"{where}.{name} has no calendar")
        elif scripts is not None and "vault/date-box.js" not in scripts:
            wrong.append(f"{where}.{name} opens no calendar on a click")
    return wrong


USE_DATE_BOX = "use apps.vault.admin_kit.DateBox for a date"


def test_every_form_class_of_the_app_reads_and_draws_dates_the_one_way() -> None:
    wrong = [
        line
        for cls in _app_classes()
        if issubclass(cls, forms.BaseForm)
        for line in _wrong_dates(
            f"{cls.__module__}.{cls.__name__}", cast(Any, cls).declared_fields, None
        )
    ]

    assert not wrong, f"{wrong}; {USE_DATE_BOX}."


@pytest.mark.django_db
def test_every_admin_page_reads_and_draws_dates_the_one_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrong: list[str] = []
    seen = 0
    for where, form in _admin_forms(monkeypatch):
        seen += len(list(_date_parts(form.fields)))
        wrong += _wrong_dates(where, form.fields, str(form.media))

    assert not wrong, f"{wrong}; {USE_DATE_BOX}."
    # ledger, wallet, article and account on their add and edit pages, two days of a repeat on
    # both, and the edit page of a decision
    assert seen >= 13


@pytest.mark.parametrize(
    ("drawn", "wrong"),
    [
        (forms.DateField(), "x.day has no calendar"),
        (forms.DateField(input_formats=["%m/%d/%Y"]), "x.day does not read the day first"),
        (_split(), "x.day opens no calendar on a click"),
    ],
)
def test_the_sweep_sees_a_date_box_of_its_own_kind(drawn: forms.Field, wrong: str) -> None:
    assert wrong in _wrong_dates("x", {"day": drawn}, "")
