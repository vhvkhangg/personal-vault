"""A mistyped number is refused, never lost (docs/plans/gaps-10c-number-boxes.md).

A browser sends a text it cannot read from `type="number"` as nothing, which clears the stored
number. So no box of the app is one, and the edit pages are sent here as a browser sends them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast

import pytest
from django import forms
from django.contrib import admin
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.collection import services as collections
from apps.collection.models import CollectionItem
from apps.collection.tests.factories import make_collection, make_filled
from apps.fiction import services as fiction
from apps.fiction.models import CHAPTER_COUNT_MESSAGE, VOLUME_MESSAGE, Chapter, Fiction
from apps.fiction.tests.factories import make_fiction
from apps.film import services as film
from apps.film.models import EPISODE_NUMBERS_FROM_ONE_MESSAGE, Episode, Film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.models import LedgerFlow, Recurring
from apps.finance.tests.factories import NOW, make_category, make_wallet
from apps.location.models import Place
from apps.location.tests.factories import make_place
from apps.people import services as people
from apps.people.models import BIRTHDAY_MESSAGE, Credit, CreditRole, Person
from apps.people.tests.factories import make_person
from apps.users.models import User
from apps.vault import admin_kit
from apps.vault import services as vault
from apps.vault.models import RATING_MESSAGE, WORK_YEAR_MESSAGE, TagGroup
from apps.vault.services import WorkData
from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode
from tests.helpers import make_owner_client
from tests.test_owner_text import _app_classes

PRIVATE = PrivacyMode.PRIVATE
APPS_DIR = Path(__file__).resolve().parents[1] / "apps"
# The attribute written in HTML or set by a script, and `setAttribute`.
NUMBER_TYPE = re.compile(r"""type\s*=\s*\\?["']?number\b|["']type["']\s*,\s*["']number["']""")
USE_SHARED = (
    "use apps.vault.admin_kit.WholeNumberField for a whole number, NumberBox for one with "
    "decimals (`Meta.formfield_callback = number_formfield` for a model's field)"
)


# --- no box of the app is a number box ---------------------------------------------------


def _reads_dots_as_django_does(field: forms.Field) -> bool:
    """A box for a whole number that is not the shared field: it saves "1.000" as 1."""
    others = (forms.DecimalField, forms.FloatField, admin_kit.WholeNumberField)
    whole = isinstance(field, forms.IntegerField) and not isinstance(field, others)
    return whole and not field.widget.is_hidden


def _number_boxes(where: str, fields: Mapping[str, forms.Field]) -> list[str]:
    return [
        f"{where}.{name}"
        for name, field in fields.items()
        if getattr(field.widget, "input_type", "") == "number" or _reads_dots_as_django_does(field)
    ]


def test_no_form_class_of_the_app_has_a_number_box() -> None:
    found = [
        box
        for cls in _app_classes()
        if issubclass(cls, forms.BaseForm)
        for box in _number_boxes(f"{cls.__module__}.{cls.__name__}", cast(Any, cls).base_fields)
    ]

    assert not found, f"Number boxes: {found}; {USE_SHARED}."


def _admin_forms(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, forms.BaseForm]]:
    """Every form of the add and edit pages of the admin, a row of each inline too."""
    request = RequestFactory().get("/admin/")
    request.user = User(is_staff=True, is_superuser=True)
    setattr(request, REQUEST_MODE_ATTR, PRIVATE)

    for model, model_admin in admin.site._registry.items():
        if not model._meta.app_config.name.startswith("apps."):
            continue
        # An unsaved record has no rows for the stale token, which draws no box anyway.
        if hasattr(model_admin, "stale_token_rows"):
            monkeypatch.setattr(model_admin, "stale_token_rows", lambda request, obj: ())
        pages: list[tuple[Any, bool]] = [(model(), True)]
        if model_admin.has_add_permission(request):
            pages.append((None, False))
        for obj, change in pages:
            where = f"{type(model_admin).__name__} ({'edit' if change else 'add'} page)"
            yield where, model_admin.get_form(request, obj, change=change)()
            # Django's own helper for the change page, absent from django-stubs.
            formsets, _ = cast(Any, model_admin)._create_formsets(request, obj or model(), change)
            for formset in formsets:
                yield f"{where} {formset.prefix}", formset.empty_form


@pytest.mark.django_db
def test_no_add_or_edit_page_of_the_admin_has_a_number_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = [
        box
        for where, form in _admin_forms(monkeypatch)
        for box in _number_boxes(where, form.fields)
    ]

    assert not found, f"Number boxes: {found}; {USE_SHARED}."


def test_no_template_python_or_script_of_the_app_writes_a_number_box() -> None:
    found = [
        str(path.relative_to(APPS_DIR))
        for path in APPS_DIR.rglob("*")
        if path.suffix in (".html", ".py", ".js")
        and "tests" not in path.relative_to(APPS_DIR).parts
        and NUMBER_TYPE.search(path.read_text(encoding="utf-8"))
    ]

    assert not found, f'A number box in {found}; write type="text" with inputmode="numeric".'


# --- the edit pages, sent as a browser sends them ----------------------------------------


class _AdminForm(HTMLParser):
    """What a browser would send from the change form of an admin page."""

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[str, list[str]] = {}
        self.types: dict[str, str] = {}
        self.inputmodes: dict[str, str] = {}
        self._inside = False
        self._select: tuple[str, bool] | None = None  # name, takes several
        self._options: list[tuple[str, bool]] = []  # value, selected
        self._textarea: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._inside = found.get("id", "").endswith("_form")
        if not self._inside:
            return
        if tag == "option":
            self._options.append((found.get("value", ""), "selected" in found))
        name = found.get("name")
        if name is None or "disabled" in found:
            return
        if tag == "input":
            kind = found.get("type", "text")
            self.types[name] = kind
            self.inputmodes[name] = found.get("inputmode", "")
            if kind in ("submit", "button", "file"):
                return
            if kind in ("checkbox", "radio") and "checked" not in found:
                return
            self.data.setdefault(name, []).append(found.get("value", ""))
        elif tag == "select":
            self._select, self._options = (name, "multiple" in found), []
        elif tag == "textarea":
            self._textarea = name
            self.data[name] = [""]

    def handle_data(self, data: str) -> None:
        if self._textarea is not None:
            self.data[self._textarea][0] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False
        elif tag == "textarea" and self._textarea is not None:
            self.data[self._textarea][0] = self.data[self._textarea][0].removeprefix("\n")
            self._textarea = None
        elif tag == "select" and self._select is not None:
            name, several = self._select
            chosen = [value for value, selected in self._options if selected]
            if not chosen and not several:
                chosen = [self._options[0][0]]
            self.data[name] = chosen
            self._select = None

    def type_into(self, name: str, text: str) -> None:
        assert name in self.data, f"the page has no box {name}"
        if self.types.get(name) == "number":  # the HTML value sanitisation of a browser
            try:
                float(text)
            except ValueError:
                text = ""
        self.data[name] = [text]


def _read(response: Any) -> _AdminForm:
    page = _AdminForm()
    page.feed(response.content.decode())
    assert page.data, "the page has no change form"
    return page


def _send(client: Client, url: str, box: str, text: str) -> Any:
    opened = client.get(url)
    assert opened.status_code == 200
    page = _read(opened)
    page.type_into(box, text)
    return client.post(url, page.data)


def _errors_at(response: Any, box: str) -> list[str]:
    row = re.fullmatch(r"(\w+)-(\d+)-(\w+)", box)
    if row is None:
        return list(response.context["adminform"].form.errors.get(box, []))
    prefix, index, name = row.groups()
    formset = next(
        inline.formset
        for inline in response.context["inline_admin_formsets"]
        if inline.formset.prefix == prefix
    )
    return list(formset.forms[int(index)].errors.get(name, []))


def _all_errors(response: Any) -> list[str]:
    """Every sentence of refusal on the page, at a box or above the form."""
    form = response.context["adminform"].form
    found = [message for errors in form.errors.values() for message in errors]
    for inline in response.context["inline_admin_formsets"]:
        found += inline.formset.non_form_errors()
        for row in inline.formset.forms:
            found += [message for errors in row.errors.values() for message in errors]
    return found


@dataclass(frozen=True)
class _Stored:
    url: str
    value: Callable[[], object]  # the stored number, read again


def _change_url(label: str, pk: object) -> str:
    return reverse(f"admin:{label}_change", args=[pk])


def _place_rating() -> _Stored:
    pk = make_place().pk
    vault.set_rating(pk, mode=PRIVATE, now=vault.clock.now(), rating=8)
    return _Stored(_change_url("location_place", pk), lambda: Place.objects.get(pk=pk).rating)


def _story_year() -> _Stored:
    pk = make_fiction(work=WorkData(year=2019)).pk
    return _Stored(_change_url("fiction_fiction", pk), lambda: Fiction.objects.get(pk=pk).year)


def _story_chapter_count(count: int = 12) -> _Stored:
    pk = make_fiction(chapter_count=count).pk
    return _Stored(
        _change_url("fiction_fiction", pk), lambda: Fiction.objects.get(pk=pk).chapter_count
    )


def _a_chapter() -> Chapter:
    story = make_fiction()
    return fiction.add_chapter(story.pk, mode=PRIVATE, volume=2, number=Decimal("3"))


def _chapter_volume() -> _Stored:
    pk = _a_chapter().pk
    return _Stored(_change_url("fiction_chapter", pk), lambda: Chapter.objects.get(pk=pk).volume)


def _film_year() -> _Stored:
    pk = make_film(work=WorkData(year=2019)).pk
    return _Stored(_change_url("film_film", pk), lambda: Film.objects.get(pk=pk).year)


def _an_episode() -> Episode:
    return film.add_episodes(make_film().pk, mode=PRIVATE, season=2, first=3, last=3)[0]


def _episode_season() -> _Stored:
    pk = _an_episode().pk
    return _Stored(_change_url("film_episode", pk), lambda: Episode.objects.get(pk=pk).season)


def _episode_number() -> _Stored:
    pk = _an_episode().pk
    return _Stored(_change_url("film_episode", pk), lambda: Episode.objects.get(pk=pk).number)


def _person_birth(field: str) -> _Stored:
    details = people.PersonDetails(birth_year=1995, birth_month=2, birth_day=3)
    pk = make_person(details=details).pk
    return _Stored(
        _change_url("people_person", pk), lambda: getattr(Person.objects.get(pk=pk), field)
    )


def _credit_position() -> _Stored:
    story, person = make_fiction(), make_person()
    pk = people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR).pk
    return _Stored(_change_url("people_credit", pk), lambda: Credit.objects.get(pk=pk).position)


def _item_rank() -> _Stored:
    collection, story = make_collection(), make_fiction()
    pk = collections.add_item(collection.pk, mode=PRIVATE, entry_id=story.pk).pk
    return _Stored(
        _change_url("collection_collection", collection.pk),
        lambda: CollectionItem.objects.get(pk=pk).position,
    )


def _rule_rating() -> _Stored:
    collection = make_filled({"rating_from": 8})
    url = _change_url("collection_collection", collection.pk)

    def stored() -> object:
        collection.refresh_from_db()
        return collection.rule

    return _Stored(url, stored)


def _repeat_every() -> _Stored:
    wallet, category = make_wallet(), make_category()
    pk = finance.create_recurring(
        mode=PRIVATE,
        now=NOW,
        name="Khoản lặp mẫu",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="1000",
        every=3,
        first_on=date(2026, 12, 1),
    ).pk
    return _Stored(_change_url("finance_recurring", pk), lambda: Recurring.objects.get(pk=pk).every)


def _group_position() -> _Stored:
    pk = vault.create_group(mode=PRIVATE, name="Nhóm mẫu", position=4).pk
    return _Stored(_change_url("vault_taggroup", pk), lambda: TagGroup.objects.get(pk=pk).position)


# The box, what stores its number, and the sentence that stands at it.
CASES: dict[str, tuple[Callable[[], _Stored], str, str]] = {
    "place rating": (_place_rating, "rating", RATING_MESSAGE),
    "story chapter count": (_story_chapter_count, "chapter_count", CHAPTER_COUNT_MESSAGE),
    "chapter volume": (_chapter_volume, "volume", VOLUME_MESSAGE),
    "film year": (_film_year, "year", WORK_YEAR_MESSAGE),
    "story year": (_story_year, "year", WORK_YEAR_MESSAGE),
    "episode season": (_episode_season, "season", EPISODE_NUMBERS_FROM_ONE_MESSAGE),
    "episode number": (_episode_number, "number", EPISODE_NUMBERS_FROM_ONE_MESSAGE),
    "birth year": (
        lambda: _person_birth("birth_year"),
        "birth_year",
        "Năm sinh là số, ví dụ 1995, hoặc để trống.",
    ),
    "birth month": (
        lambda: _person_birth("birth_month"),
        "birth_month",
        "Tháng sinh là số từ 1 đến 12, hoặc để trống.",
    ),
    "birth day": (
        lambda: _person_birth("birth_day"),
        "birth_day",
        "Ngày sinh là số từ 1 đến 31, hoặc để trống.",
    ),
    "credit position": (
        _credit_position,
        "position",
        "Thứ tự là số từ 1 đến 32 767, hoặc để trống.",
    ),
    "item rank": (_item_rank, "items-0-rank", collections.InvalidItemPosition.public_message),
    "rule rating": (_rule_rating, "rule_rating_from", RATING_MESSAGE),
    "repeat every": (_repeat_every, "every", finance.InvalidRecurringEvery.public_message),
    "tag group position": (_group_position, "position", "Thứ tự là số từ 0 trở lên, ví dụ: 0."),
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "typed",
    ["8-10", "-1", "9" * 30, "9" * 5000],
    ids=["mistyped", "below zero", "30 digits", "5000 digits"],
)
@pytest.mark.parametrize("case", CASES)
def test_a_number_a_box_does_not_take_is_refused_in_its_own_words(case: str, typed: str) -> None:
    client = make_owner_client()
    make, box, message = CASES[case]
    stored = make()
    before = stored.value()

    response = _send(client, stored.url, box, typed)

    assert response.status_code == 200
    assert _errors_at(response, box) == [message]
    assert _all_errors(response) == [message]  # none of Django's, and nothing on top
    assert _read(response).data[box] == [typed]
    assert stored.value() == before


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("case", "cleared"),
    [
        ("place rating", None),
        ("story chapter count", None),
        ("chapter volume", 0),  # no volume
        ("film year", None),
        ("birth year", None),
    ],
)
def test_an_emptied_box_still_clears_the_number(case: str, cleared: object) -> None:
    client = make_owner_client()
    make, box, _ = CASES[case]
    stored = make()

    response = _send(client, stored.url, box, "")

    assert response.status_code == 302
    assert stored.value() == cleared


@pytest.mark.django_db
def test_an_emptied_tag_group_order_is_asked_for_in_our_words() -> None:
    client = make_owner_client()
    make, box, message = CASES["tag group position"]
    stored = make()

    response = _send(client, stored.url, box, "")

    assert _all_errors(response) == [message]
    assert stored.value() == 4


@pytest.mark.django_db
@pytest.mark.parametrize(("typed", "saved"), [("1.000", 1000), ("20.000", 20000), ("1.200", 1200)])
def test_dots_between_groups_of_three_are_thousands(typed: str, saved: int) -> None:
    client = make_owner_client()
    stored = _story_chapter_count(1200)

    response = _send(client, stored.url, "chapter_count", typed)

    assert response.status_code == 302
    assert stored.value() == saved


@pytest.mark.django_db
@pytest.mark.parametrize("typed", ["8.0", "1.00", "12.34", "0.500", "1.000.0"])
def test_any_other_dot_in_a_whole_number_is_refused(typed: str) -> None:
    client = make_owner_client()
    stored = _story_chapter_count(1200)

    response = _send(client, stored.url, "chapter_count", typed)

    assert response.status_code == 200
    assert _all_errors(response) == [CHAPTER_COUNT_MESSAGE]
    assert stored.value() == 1200


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("case", "typed", "saved"),
    [("tag group position", "1.000", 1000), ("birth year", "1.995", 1995)],
)
def test_thousands_are_read_in_a_model_made_box(case: str, typed: str, saved: int) -> None:
    client = make_owner_client()
    make, box, _ = CASES[case]
    stored = make()

    response = _send(client, stored.url, box, typed)

    assert response.status_code == 302
    assert stored.value() == saved


@pytest.mark.django_db
def test_thousands_are_read_before_the_range_of_a_box_decides() -> None:
    client = make_owner_client()
    stored = _place_rating()

    response = _send(client, stored.url, "rating", "1.000")

    assert _all_errors(response) == [RATING_MESSAGE]
    assert stored.value() == 8


@pytest.mark.django_db
def test_a_birthday_that_is_not_a_date_still_says_so() -> None:
    client = make_owner_client()
    stored = _person_birth("birth_month")

    response = _send(client, stored.url, "birth_month", "13")

    assert _all_errors(response) == [BIRTHDAY_MESSAGE]
    assert stored.value() == 2


@pytest.mark.django_db
def test_a_chapter_number_with_decimals_is_saved_and_asks_for_the_decimal_keys() -> None:
    client = make_owner_client()
    pk = _a_chapter().pk
    url = _change_url("fiction_chapter", pk)
    assert _read(client.get(url)).inputmodes["number"] == "decimal"

    response = _send(client, url, "number", "12.5")

    assert response.status_code == 302
    assert Chapter.objects.get(pk=pk).number == Decimal("12.5")


@pytest.mark.django_db
def test_a_model_made_box_keeps_the_admin_class_and_asks_for_the_number_keys() -> None:
    client = make_owner_client()

    page = client.get(_person_birth("birth_year").url)

    widget = page.context["adminform"].form.fields["birth_year"].widget
    assert widget.attrs["class"] == "vIntegerField"
    assert widget.attrs["inputmode"] == "numeric"
    assert widget.attrs["autocomplete"] == "off"


@pytest.mark.django_db
def test_the_year_of_the_money_report_is_refused_in_words() -> None:
    client = make_owner_client()
    url = reverse("admin:finance_ledger_report")

    response = client.get(url, {"kind": "year", "year": "8-10"})

    assert "Chọn một năm từ 1900 đến năm nay." in response.content.decode()
    assert '<option value="year" selected>Năm</option>' in response.content.decode()
    box = re.search(r'<input id="report-year"[^>]*>', response.content.decode())
    assert box is not None
    assert 'type="text"' in box.group()
    assert 'inputmode="numeric"' in box.group()
    assert 'autocomplete="off"' in box.group()
    assert 'value="8-10"' in box.group()
