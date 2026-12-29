""" "Nằm trong bộ sưu tập" on the page of every entry (docs/modules/small-gaps.md → 3)."""

from collections.abc import Callable
from itertools import product
from typing import Any

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from apps.collection import selectors, services
from apps.collection.models import Collection, CollectionItem
from apps.collection.selectors import HeldIn, collections_holding
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, leftover_item, make_collection
from apps.feed.models import Article, Source
from apps.feed.tests.factories import article, source
from apps.fiction.models import Fiction
from apps.fiction.tests.factories import make_fiction
from apps.film.models import Film
from apps.film.tests.factories import make_film
from apps.finance.models import Wallet
from apps.finance.tests.factories import make_wallet
from apps.knowledge.models import Note
from apps.knowledge.tests.factories import make_note
from apps.location.models import Place
from apps.location.tests.factories import make_place
from apps.people.models import Account, Person
from apps.people.tests.factories import make_account, make_person
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin
from apps.vault.models import Entry, SyncChange
from apps.vault.selectors import EntryNotFound
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import assert_pin_page, change_token, form_token, make_owner_client, unlock

TITLE = "Nằm trong bộ sưu tập"
API = {PUBLIC: "/api", PRIVATE: "/api/nsfw"}  # the path that answers in each mode
MARKS = (False, True)
MODES = (PUBLIC, PRIVATE)
pytestmark = pytest.mark.django_db

ENTRY_PAGES = {
    model for model, page in admin.site._registry.items() if isinstance(page, EntryAdminMixin)
}
# One maker for every kind with an entry page; a new module adds its own here.
MAKERS: dict[type[Entry], Callable[[], Entry]] = {
    Fiction: make_fiction,
    Film: make_film,
    Person: make_person,
    Account: make_account,
    Wallet: make_wallet,
    Note: make_note,
    Place: make_place,
    Source: source,
    Article: article,
}


def _client(mode: PrivacyMode) -> Client:
    client = make_owner_client()
    if mode is PRIVATE:
        unlock(client)
    return client


def _url(entry: Entry) -> str:
    return reverse(f"admin:{entry.kind.replace('.', '_')}_change", args=[entry.pk])


def _link(collection: Collection, name: str) -> str:
    return f'<a href="/admin/collection/collection/{collection.pk}/change/">{name}</a>'


def _fields(page: Any) -> list[Any]:
    """The fields of the form as Django lays them out, in order."""
    assert page.status_code == 200
    return [field for part in page.context["adminform"] for line in part for field in line]


def _boxes(page: Any) -> list[str]:
    return [
        field.contents()
        for field in _fields(page)
        if field.is_readonly and field.field["label"] == TITLE
    ]


def _held(entry: Entry, mode: PrivacyMode) -> list[str]:
    return [one.name for one in collections_holding(entry.pk, mode=mode)]


# --- the selector -----------------------------------------------------------------------


def test_an_entry_in_no_collection_is_held_by_none() -> None:
    other, story = make_fiction("Truyện khác"), make_fiction()
    services.add_item(make_collection().pk, mode=PUBLIC, entry_id=other.pk)
    assert collections_holding(story.pk, mode=PUBLIC) == []


def test_the_collections_come_in_vietnamese_order_then_by_id() -> None:
    story = make_fiction()
    made = {name: make_collection(name) for name in ("Đọc", "Bánh", "Ăn", "ăn")}
    for row in made.values():
        services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    assert collections_holding(story.pk, mode=PUBLIC) == [
        HeldIn(made[name].pk, name, filled=False) for name in ("Ăn", "ăn", "Bánh", "Đọc")
    ]


def test_a_trashed_collection_leaves_and_comes_back() -> None:
    story, row = make_fiction(), make_collection("Bộ thử")
    services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    vault.trash_entry(row.pk, mode=PUBLIC, now=T0)
    assert _held(story, PUBLIC) == []
    vault.restore_entry(row.pk, mode=PUBLIC, now=T0)
    assert _held(story, PUBLIC) == ["Bộ thử"]


def test_a_trashed_entry_is_not_found_and_restored_it_is_held_again() -> None:
    story, row = make_fiction(), make_collection("Bộ thử")
    services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    vault.trash_entry(story.pk, mode=PUBLIC, now=T0)
    with pytest.raises(EntryNotFound):
        collections_holding(story.pk, mode=PUBLIC)
    vault.restore_entry(story.pk, mode=PUBLIC, now=T0)
    assert _held(story, PUBLIC) == ["Bộ thử"]


def test_a_missing_entry_is_not_found() -> None:
    with pytest.raises(EntryNotFound):
        collections_holding(new_id(), mode=PRIVATE)


@pytest.mark.parametrize("collections", [0, 1, 5])
def test_two_queries_whatever_the_number(collections: int, django_assert_num_queries: Any) -> None:
    story = make_fiction()
    for number in range(collections):
        row = make_collection(f"Bộ {number}")
        services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    with django_assert_num_queries(2):
        assert len(collections_holding(story.pk, mode=PUBLIC)) == collections


# --- marks: every combination -----------------------------------------------------------


@pytest.mark.parametrize(
    ("row_nsfw", "entry_nsfw", "trashed", "mode"),
    list(product(MARKS, MARKS, (None, "collection", "entry"), MODES)),
)
def test_a_collection_is_named_only_when_both_ends_are_live_visible_and_of_one_mark(
    row_nsfw: bool, entry_nsfw: bool, trashed: str | None, mode: PrivacyMode
) -> None:
    name = "Bộ CANARY-PRIVATE" if row_nsfw else "Bộ thử"
    row = make_collection(name, nsfw=row_nsfw)
    entry = make_fiction("Truyện CANARY-PRIVATE" if entry_nsfw else "Truyện", nsfw=entry_nsfw)
    leftover_item(row, entry)  # written as two machines can leave it, so mixed ones too
    if trashed is not None:
        gone = row if trashed == "collection" else entry
        vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    client = _client(mode)
    answer = client.get(f"{API[mode]}/entries/{entry.pk}/collections")
    page = client.get(_url(entry))

    if trashed == "entry" or (entry_nsfw and mode is PUBLIC):
        with pytest.raises(EntryNotFound):
            collections_holding(entry.pk, mode=mode)
        assert (answer.status_code, answer.json()) == (404, {"detail": "Không tìm thấy."})
        assert page.status_code == 302  # the admin's answer for a record that is not there
        return
    shown = row_nsfw == entry_nsfw and trashed is None
    assert collections_holding(entry.pk, mode=mode) == [HeldIn(row.pk, name, filled=False)] * shown
    assert answer.json() == [{"id": str(row.pk), "name": name, "filled": False}] * shown
    assert _boxes(page) == [_link(row, name) if shown else "—"]
    if not shown:
        assert str(row.pk) not in page.content.decode()


# --- the box ----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_the_page_of_every_kind_of_entry_has_the_box(mode: PrivacyMode) -> None:
    assert {*MAKERS, Collection} == ENTRY_PAGES
    client = _client(mode)
    rows = [make_collection(name) for name in ("Top", "Ăn")]
    for model, make in MAKERS.items():
        entry = make()
        assert _boxes(client.get(_url(entry))) == ["—"], model
        for row in rows:
            services.add_item(row.pk, mode=mode, entry_id=entry.pk)
        page = client.get(_url(entry))
        both = f"{_link(rows[1], 'Ăn')} · {_link(rows[0], 'Top')}"
        assert _boxes(page) == [both], model
        assert both in page.content.decode(), model


def test_each_name_opens_its_collection() -> None:
    client, story = _client(PUBLIC), make_fiction()
    for name in ("Top truyện cổ trang", "Truyện hay"):
        row = make_collection(name)
        services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    [box] = _boxes(client.get(_url(story)))
    links = [part.split('"')[0] for part in box.split('href="')[1:]]
    opened = [client.get(link).context["adminform"].form.initial["name"] for link in links]
    assert opened == ["Top truyện cổ trang", "Truyện hay"]


@pytest.mark.parametrize("mode", MODES)
def test_the_box_stands_after_the_fields_of_the_module_and_before_nsfw(mode: PrivacyMode) -> None:
    client, story = _client(mode), make_fiction()
    fields = _fields(client.get(_url(story)))
    [box] = [at for at, one in enumerate(fields) if one.is_readonly and one.field["label"] == TITLE]
    after = [one.field.name for one in fields[box + 1 :]]
    assert after == (["nsfw"] if mode is PRIVATE else [])


def test_the_box_is_absent_on_an_add_page_and_in_a_list() -> None:
    client = _client(PRIVATE)
    for model, make in MAKERS.items():
        make()
        base = f"admin:{model._meta.app_label}_{model._meta.model_name}"
        for name in ("add", "changelist"):
            page = client.get(reverse(f"{base}_{name}"))
            assert page.status_code == 200
            assert TITLE not in page.content.decode(), (model, name)


@pytest.mark.parametrize("mode", MODES)
def test_the_box_is_absent_on_the_page_of_a_collection(mode: PrivacyMode) -> None:
    page = _client(mode).get(_url(make_collection()))
    assert page.status_code == 200
    assert TITLE not in page.content.decode()


def test_the_box_shows_on_a_page_that_is_read_only_altogether() -> None:
    client, saved, row = make_owner_client(), article(), make_collection("Bài hay")
    services.add_item(row.pk, mode=PUBLIC, entry_id=saved.pk)
    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    user.user_permissions.add(Permission.objects.get(codename="view_article"))
    page = client.get(_url(saved))
    assert all(field.is_readonly for field in _fields(page))
    assert _boxes(page) == [_link(row, "Bài hay")]


def test_a_name_with_html_is_escaped() -> None:
    client, story, row = _client(PUBLIC), make_fiction(), make_collection("<b>Đậm</b>")
    services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    page = client.get(_url(story))
    assert _link(row, "&lt;b&gt;Đậm&lt;/b&gt;") in page.content.decode()
    assert "<b>Đậm</b>" not in page.content.decode()


@pytest.mark.parametrize("mode", MODES)
def test_saving_a_page_with_the_box_changes_nothing(mode: PrivacyMode) -> None:
    client, note, row = _client(mode), make_note("Ghi chú thử", body="Nội dung"), make_collection()
    item = services.add_item(row.pk, mode=mode, entry_id=note.pk)
    before = SyncChange.objects.count()
    data = {**change_token(client, _url(note)), "name": "Ghi chú thử", "body": "Nội dung"}
    assert client.post(_url(note), data).status_code == 302
    assert SyncChange.objects.count() == before
    assert list(CollectionItem.objects.all()) == [item]


def test_joining_a_collection_meanwhile_does_not_make_the_page_stale() -> None:
    client, note = _client(PUBLIC), make_note("Ghi chú thử", body="Nội dung")
    data = {**change_token(client, _url(note)), "name": "Ghi chú thử", "body": "Nội dung mới"}
    services.add_item(make_collection().pk, mode=PUBLIC, entry_id=note.pk)
    assert client.post(_url(note), data).status_code == 302
    assert Note.objects.get(pk=note.pk).body == "Nội dung mới"


def test_a_refused_save_still_shows_the_box() -> None:
    client, note, row = _client(PUBLIC), make_note("Ghi chú thử"), make_collection("Bộ thử")
    services.add_item(row.pk, mode=PUBLIC, entry_id=note.pk)
    page = client.post(_url(note), {**change_token(client, _url(note)), "name": ""})
    assert _boxes(page) == [_link(row, "Bộ thử")]


# --- a page made in one mode and sent in the other ----------------------------------------


@pytest.fixture
def shelves() -> tuple[Entry, Entry, Collection, Collection]:
    """A normal story in a normal collection and, as two machines leave it, in the NSFW one;
    an NSFW story in the NSFW one."""
    normal, hidden = make_fiction("Truyện"), make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    open_shelf = make_collection("Kệ thường")
    secret_shelf = make_collection("Kệ CANARY-PRIVATE", nsfw=True)
    services.add_item(open_shelf.pk, mode=PUBLIC, entry_id=normal.pk)
    services.add_item(secret_shelf.pk, mode=PRIVATE, entry_id=hidden.pk)
    leftover_item(secret_shelf, normal)
    return normal, hidden, open_shelf, secret_shelf


def _invalid_form(client: Client, entry: Entry, *, made_in: PrivacyMode) -> dict[str, str]:
    """What the opened page sends back with its required format emptied."""
    page = client.get(_url(entry))
    assert f'name="pv_mode" value="{made_in}"' in page.content.decode()
    return {**form_token(page), "pv_mode": str(made_in), "format": ""}


def _names(response: Any, shelf: Collection) -> bool:
    """Whether any part of the answer has the name or the id of this collection."""
    text = f"{response.content.decode()}{response.serialize_headers()!r}{response.cookies}"
    return "Kệ CANARY-PRIVATE" in text or str(shelf.pk) in text


def test_a_page_made_with_the_pin_names_no_nsfw_collection_once_it_is_closed(
    shelves: tuple[Entry, Entry, Collection, Collection],
) -> None:
    normal, hidden, open_shelf, secret_shelf = shelves
    client = _client(PRIVATE)
    forms = {entry: _invalid_form(client, entry, made_in=PRIVATE) for entry in (normal, hidden)}
    assert _names(client.get(_url(hidden)), secret_shelf)  # the control: with the PIN it does
    assert client.post("/privacy/lock/").status_code == 302
    for entry, form in forms.items():
        sent = client.post(_url(entry), form)
        assert_pin_page(sent, back_to=_url(entry))
        assert not _names(client.get(sent["Location"]), secret_shelf)
    page, gone = client.get(_url(normal)), client.get(_url(hidden))
    assert _boxes(page) == [_link(open_shelf, "Kệ thường")]
    assert gone.status_code == 302
    for answer in (page, gone, client.get(gone["Location"])):
        assert not _names(answer, secret_shelf)


def test_a_page_made_without_the_pin_names_no_nsfw_collection_once_it_is_open(
    shelves: tuple[Entry, Entry, Collection, Collection],
) -> None:
    normal, hidden, open_shelf, secret_shelf = shelves
    client = _client(PUBLIC)
    form = _invalid_form(client, normal, made_in=PUBLIC)
    unlock(client)
    refused = client.post(_url(normal), form)
    assert refused.context["adminform"].form.errors.keys() == {"format"}
    # No page of the NSFW story is made without the PIN; one that claims so is not found.
    claimed = {**_invalid_form(client, hidden, made_in=PRIVATE), "pv_mode": str(PUBLIC)}
    gone = client.post(_url(hidden), claimed)
    assert gone.status_code == 302
    again = client.get(_url(normal))  # with the PIN: the mixed item still shows in no mode
    for page in (refused, again):
        assert _boxes(page) == [_link(open_shelf, "Kệ thường")]
    for answer in (refused, gone, again):
        assert not _names(answer, secret_shelf)


# --- the API ----------------------------------------------------------------------------


def test_the_api_answers_the_collections_in_order() -> None:
    client, story = make_owner_client(), make_fiction()
    url = f"/api/entries/{story.pk}/collections"
    assert client.get(url).json() == []
    rows = {name: make_collection(name) for name in ("Đọc", "Ăn")}
    for row in rows.values():
        services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    assert client.get(url).json() == [
        {"id": str(rows[name].pk), "name": name, "filled": False} for name in ("Ăn", "Đọc")
    ]
    assert client.get(f"/api/entries/{new_id()}/collections").status_code == 404
    assert Client().get(url).status_code == 401


def test_the_normal_path_hides_an_nsfw_entry_with_the_pin_too() -> None:
    client = _client(PRIVATE)
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    row = make_collection("Kệ CANARY-PRIVATE", nsfw=True)
    services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk)
    assert client.get(f"/api/entries/{story.pk}/collections").status_code == 404
    [held] = client.get(f"/api/nsfw/entries/{story.pk}/collections").json()
    assert held["id"] == str(row.pk)
    assert selectors.items_in_order(row.pk, mode=PRIVATE).count() == 1
