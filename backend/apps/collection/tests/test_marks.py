"""A normal collection holds only normal entries, an NSFW one only NSFW ones
(docs/plans/nsfw-3b-collections.md)."""

from itertools import product
from typing import Any
from uuid import UUID

import pytest
from django.test import Client

from apps.collection import selectors, services
from apps.collection.models import Collection, CollectionItem
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, leftover_item, make_collection
from apps.fiction.models import FictionFormat
from apps.fiction.tests.factories import make_fiction
from apps.vault import mark_hooks
from apps.vault import services as vault
from apps.vault.models import Entry, SyncChange, SyncOperation
from apps.vault.selectors import EntryNotFound, VaultError
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client, unlock

API = {PUBLIC: "/api", PRIVATE: "/api/nsfw"}  # the path that answers in each mode
JSON = "application/json"
NORMAL_ONLY = "Bộ sưu tập thường chỉ chứa mục thường."
NSFW_ONLY = "Bộ sưu tập NSFW chỉ chứa mục NSFW."
TAKE_OUT_FIRST = "Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập."
MARKS = (False, True)
EVERY_CASE = list(product(MARKS, MARKS, (PUBLIC, PRIVATE)))
pytestmark = pytest.mark.django_db


def _name(text: str, *, nsfw: bool) -> str:
    return f"{text} CANARY-PRIVATE" if nsfw else text


def _pair(row_nsfw: bool, entry_nsfw: bool) -> tuple[Collection, Entry]:
    return (
        make_collection(_name("Bộ thử", nsfw=row_nsfw), nsfw=row_nsfw),
        make_fiction(_name("Truyện thử", nsfw=entry_nsfw), nsfw=entry_nsfw),
    )


def _client(mode: PrivacyMode) -> Client:
    client = make_owner_client()
    if mode is PRIVATE:
        unlock(client)
    return client


def _deleted(item: CollectionItem) -> bool:
    gone = not CollectionItem.objects.filter(pk=item.pk).exists()
    tombstones = SyncChange.objects.filter(
        entity="collection.collectionitem", entity_id=item.pk, operation=SyncOperation.TOMBSTONE
    )
    assert tombstones.count() == int(gone)
    return gone


# --- adding and reading: every combination ----------------------------------------------


@pytest.mark.parametrize(("row_nsfw", "entry_nsfw", "mode"), EVERY_CASE)
def test_only_an_entry_with_the_mark_of_the_collection_is_added(
    row_nsfw: bool, entry_nsfw: bool, mode: PrivacyMode
) -> None:
    row, entry = _pair(row_nsfw, entry_nsfw)
    url = f"{API[mode]}/collections/{row.pk}/items"
    before = SyncChange.objects.count()
    if mode is PUBLIC and (row_nsfw or entry_nsfw):
        refusal: type[VaultError] | None = EntryNotFound
        answer = (404, "Không tìm thấy.")
    elif row_nsfw != entry_nsfw:
        refusal = services.NsfwEntriesOnly if row_nsfw else services.NormalEntriesOnly
        answer = (400, NSFW_ONLY if row_nsfw else NORMAL_ONLY)
    else:
        refusal, answer = None, (201, "")

    if refusal is not None:
        with pytest.raises(refusal):
            services.add_item(row.pk, mode=mode, entry_id=entry.pk)
    response = _client(mode).post(url, {"entry": str(entry.pk)}, content_type=JSON)
    assert (response.status_code, response.json().get("detail", "")) == answer
    assert CollectionItem.objects.count() == int(refusal is None)
    assert SyncChange.objects.count() == before + int(refusal is None)


@pytest.mark.parametrize(("row_nsfw", "entry_nsfw", "mode"), EVERY_CASE)
def test_an_item_shows_only_when_both_ends_are_visible_and_have_the_same_mark(
    row_nsfw: bool, entry_nsfw: bool, mode: PrivacyMode
) -> None:
    row, entry = _pair(row_nsfw, entry_nsfw)
    item = leftover_item(row, entry, note="Ghi chú CANARY-PRIVATE")
    row_visible = mode is PRIVATE or not row_nsfw
    shown = row_nsfw == entry_nsfw and row_visible
    client = _client(mode)
    listed = {one.pk: one.item_count for one in selectors.list_collections(mode=mode)}
    assert listed == ({row.pk: int(shown)} if row_visible else {})
    assert [one.pk for one in selectors.item_rows(mode=mode)] == [item.pk] * shown
    items = client.get(f"{API[mode]}/collections/{row.pk}/items")
    one = client.patch(f"{API[mode]}/collection-items/{item.pk}", {}, content_type=JSON)
    if row_visible:
        assert [view.id for view in selectors.list_items(row.pk, mode=mode)] == [item.pk] * shown
        assert [found["id"] for found in items.json()] == [str(item.pk)] * shown
        detail = client.get(f"{API[mode]}/collections/{row.pk}").json()
        assert (detail["nsfw"], detail["item_count"]) == (row_nsfw, int(shown))
    else:
        assert items.status_code == 404
    assert one.status_code == (200 if shown else 404)

    exported = client.get("/api/export/collections").content.decode()
    assert ("| Bộ thử |" in exported) is not row_nsfw
    in_the_file = not row_nsfw and not entry_nsfw  # a normal export, whatever the mode
    assert ("1. Truyện thử (Truyện)" in exported) is in_the_file
    assert ("Ghi chú CANARY-PRIVATE" in exported) is in_the_file
    if not in_the_file:
        assert "CANARY-PRIVATE" not in exported


def test_an_nsfw_collection_is_made_only_with_the_pin() -> None:
    with pytest.raises(vault.NsfwNeedsPin):
        services.create_collection(mode=PUBLIC, now=T0, names=[], nsfw=True)
    client = make_owner_client()
    url = f"{API[PRIVATE]}/collections"
    payload = {"names": [{"text": "Bộ CANARY-PRIVATE", "language": "vi"}]}
    assert client.post(url, payload, content_type=JSON).status_code == 403
    assert not Entry.objects.exists()
    unlock(client)
    made = client.post(url, payload, content_type=JSON)
    assert (made.status_code, made.json()["nsfw"]) == (201, True)


# --- marking an entry, or taking its mark off --------------------------------------------


@pytest.mark.parametrize("nsfw", MARKS)
def test_a_new_mark_takes_the_entry_out_of_the_collections_of_the_other_kind(nsfw: bool) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=not nsfw)
    beside = make_fiction("Truyện bên cạnh CANARY-PRIVATE", nsfw=not nsfw)
    old, trashed = [make_collection(f"Bộ {i} CANARY-PRIVATE", nsfw=not nsfw) for i in range(2)]
    same = make_collection("Bộ cùng loại CANARY-PRIVATE", nsfw=nsfw)
    leaving = [services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk) for row in (old, trashed)]
    staying = [
        services.add_item(old.pk, mode=PRIVATE, entry_id=beside.pk),
        leftover_item(same, story),  # it has the right kind from now on
    ]
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    entry, notes = vault.set_nsfw_with_notes(story.pk, mode=PRIVATE, nsfw=nsfw, now=T0)

    assert entry.nsfw is nsfw
    assert notes == ["Đã lấy mục này khỏi 2 bộ sưu tập."]
    assert [_deleted(item) for item in leaving] == [True, True]
    assert [_deleted(item) for item in staying] == [False, False]
    assert [one.entry.id for one in selectors.list_items(same.pk, mode=PRIVATE)] == [story.pk]
    assert Collection.objects.get(pk=old.pk).rev == old.rev  # a link leaves its ends alone


def test_an_entry_in_no_collection_has_nothing_to_say() -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    for nsfw in (True, True, False):  # marked, sent again, cleared
        assert vault.set_nsfw_with_notes(story.pk, mode=PRIVATE, nsfw=nsfw, now=T0)[1] == []


def test_a_failure_rolls_back_the_mark_and_the_items(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(Exception):
        pass

    def fail(entry: Entry, nsfw: bool) -> str:
        assert not CollectionItem.objects.filter(entry_id=entry.pk).exists()  # already out
        raise Broken

    row, story = make_collection(), make_fiction("Truyện CANARY-PRIVATE")
    item = services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk)
    before = SyncChange.objects.count()
    monkeypatch.setattr(mark_hooks, "_hooks", [*mark_hooks._hooks, fail])
    with pytest.raises(Broken):
        vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=T0)
    stored = Entry.objects.get(pk=story.pk)
    assert (stored.nsfw, stored.rev) == (False, story.rev)
    assert not _deleted(item)
    assert SyncChange.objects.count() == before


@pytest.mark.parametrize("collections", [0, 2])
def test_the_admin_says_how_many_collections_it_left(collections: int) -> None:
    client = _client(PRIVATE)
    story = make_fiction("Truyện CANARY-PRIVATE")
    for index in range(collections):
        row = make_collection(f"Bộ {index}")
        services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk)
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    form = {"format": FictionFormat.TEXT, "progress": "", "review": "", "nsfw": "on"}
    saved = client.post(url, {**change_token(client, url), **form}, follow=True)
    assert Entry.objects.get(pk=story.pk).nsfw is True
    html = saved.content.decode()
    assert ("Đã lấy mục này khỏi" in html) is bool(collections)
    if collections:
        assert "Đã lấy mục này khỏi 2 bộ sưu tập." in html


# --- marking a collection ------------------------------------------------------------------


@pytest.mark.parametrize("nsfw", MARKS)
def test_a_collection_that_shows_an_item_keeps_its_mark(nsfw: bool) -> None:
    row, story = _pair(nsfw, nsfw)
    item = services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk)
    before = SyncChange.objects.count()
    with pytest.raises(services.CollectionNotEmpty) as refused:
        vault.set_nsfw(row.pk, mode=PRIVATE, nsfw=not nsfw, now=T0)
    assert refused.value.public_message == TAKE_OUT_FIRST
    assert Entry.objects.get(pk=row.pk).nsfw is nsfw
    assert not _deleted(item)
    assert SyncChange.objects.count() == before
    client = _client(PRIVATE)
    url = f"{API[PRIVATE]}/entries/{row.pk}/nsfw"
    answer = client.put(url, {"nsfw": not nsfw}, content_type=JSON)
    assert (answer.status_code, answer.json()) == (400, {"detail": TAKE_OUT_FIRST})


@pytest.mark.parametrize("nsfw", MARKS)
def test_a_collection_whose_page_is_empty_takes_the_mark_and_drops_hidden_items(
    nsfw: bool,
) -> None:
    row, story = _pair(nsfw, nsfw)
    mixed = make_fiction("Truyện khác loại CANARY-PRIVATE", nsfw=not nsfw)
    items = [
        services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk),
        leftover_item(row, mixed, position=2),
    ]
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    assert selectors.list_items(row.pk, mode=PRIVATE) == []

    entry, notes = vault.set_nsfw_with_notes(row.pk, mode=PRIVATE, nsfw=not nsfw, now=T0)

    assert (entry.nsfw, notes) == (not nsfw, [])
    assert [_deleted(item) for item in items] == [True, True]
    vault.restore_entry(story.pk, mode=PRIVATE, now=T0)
    assert selectors.list_items(row.pk, mode=PRIVATE) == []


def test_without_the_pin_the_mark_is_refused_before_the_items_are_looked_at() -> None:
    row, story = _pair(False, False)
    services.add_item(row.pk, mode=PUBLIC, entry_id=story.pk)
    with pytest.raises(vault.NsfwNeedsPin):
        vault.set_nsfw(row.pk, mode=PUBLIC, nsfw=True, now=T0)


# --- the collection page ---------------------------------------------------------------------

LIST = "/admin/collection/collection/"


def _formset(response: Any) -> Any:
    return response.context["inline_admin_formsets"][0].formset


def _form(client: Client, url: str, **more: Any) -> dict[str, Any]:
    page = client.get(url)
    formset = _formset(page)
    fields = [*formset.management_form]
    for form in formset.initial_forms:
        fields += [field for field in form if field.name not in ("entry", "DELETE")]
    data = {field.html_name: field.value() for field in fields if field.value() is not None}
    if url.endswith("/change/"):
        data.update(change_token(client, url))
    return {**data, "name": "Bộ CANARY-PRIVATE", "description": "", **more}


def _labels(client: Client, url: str) -> dict[UUID, str]:
    choices = _formset(client.get(url)).forms[-1].fields["entry"].choices
    return {key: label for key, label in choices if key}


def _offered(client: Client, url: str) -> set[UUID]:
    return set(_labels(client, url))


def test_the_page_offers_only_entries_with_the_mark_of_the_collection() -> None:
    normal, hidden = make_fiction("Truyện"), make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    rows = {nsfw: make_collection(_name("Bộ", nsfw=nsfw), nsfw=nsfw) for nsfw in MARKS}
    client = make_owner_client()
    assert _offered(client, f"{LIST}add/") == {normal.pk}
    assert _offered(client, f"{LIST}{rows[False].pk}/change/") == {normal.pk}
    unlock(client)
    assert _offered(client, f"{LIST}{rows[False].pk}/change/") == {normal.pk}
    assert _offered(client, f"{LIST}{rows[True].pk}/change/") == {hidden.pk}
    assert _offered(client, f"{LIST}add/") == {normal.pk, hidden.pk}  # the box is not set yet


def test_only_the_page_of_a_new_collection_tells_the_marks_apart() -> None:
    normal = make_fiction("Truyện D CANARY-PRIVATE")
    hidden = make_fiction("Truyện D CANARY-PRIVATE", nsfw=True)
    shelf = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    plain = "Truyện D CANARY-PRIVATE (Truyện)"
    client = make_owner_client()
    assert _labels(client, f"{LIST}add/") == {normal.pk: plain}
    unlock(client)
    assert _labels(client, f"{LIST}add/") == {
        normal.pk: plain, hidden.pk: "Truyện D CANARY-PRIVATE (Truyện, NSFW)",
    }  # fmt: skip
    assert _labels(client, f"{LIST}{shelf.pk}/change/") == {hidden.pk: plain}


@pytest.mark.parametrize("nsfw", MARKS)
def test_the_box_of_a_new_collection_decides_which_items_it_takes(nsfw: bool) -> None:
    client = _client(PRIVATE)
    entries = {mark: make_fiction(_name("Truyện", nsfw=mark), nsfw=mark) for mark in MARKS}
    box = {"nsfw": "on"} if nsfw else {}
    url = f"{LIST}add/"
    data = _form(client, url, **box)
    refused = client.post(
        url, {**data, "items-0-entry": entries[nsfw].pk, "items-1-entry": entries[not nsfw].pk}
    )
    assert refused.status_code == 200
    forms = _formset(refused).forms
    assert forms[0].errors == {}
    assert forms[1]["entry"].errors == [NSFW_ONLY if nsfw else NORMAL_ONLY]
    # Both stay offered, so ticking the box is enough to mend a forgotten one.
    assert {key for key, _ in forms[1].fields["entry"].choices if key} == {
        entry.pk for entry in entries.values()
    }
    assert not Collection.objects.exists()

    assert client.post(url, {**data, "items-0-entry": entries[nsfw].pk}).status_code == 302
    row = Collection.objects.get()
    assert row.nsfw is nsfw
    assert [one.entry.id for one in selectors.list_items(row.pk, mode=PRIVATE)] == [
        entries[nsfw].pk
    ]


def test_the_page_refuses_the_mark_beside_its_box_while_items_show() -> None:
    client = _client(PRIVATE)
    row, story = _pair(False, False)
    item = services.add_item(row.pk, mode=PRIVATE, entry_id=story.pk)
    url = f"{LIST}{row.pk}/change/"
    before = SyncChange.objects.count()
    data = _form(client, url, nsfw="on")
    for more in ({}, {"items-0-DELETE": "on"}):  # taken out first, in a save of its own
        refused = client.post(url, {**data, **more})
        assert refused.status_code == 200
        assert refused.context["adminform"].form["nsfw"].errors == [TAKE_OUT_FIRST]
        assert _formset(refused).forms[0].errors == {}
    assert SyncChange.objects.count() == before
    services.remove_item(item.pk, mode=PRIVATE)
    assert client.post(url, _form(client, url, nsfw="on")).status_code == 302
    assert Collection.objects.get().nsfw is True


def test_a_mark_and_a_new_item_in_one_save_follow_the_new_mark() -> None:
    client = _client(PRIVATE)
    row, story = _pair(False, False)
    hidden = make_fiction("Truyện khác CANARY-PRIVATE", nsfw=True)
    url = f"{LIST}{row.pk}/change/"
    data = _form(client, url, nsfw="on")
    refused = client.post(url, {**data, "items-0-entry": story.pk})
    assert _formset(refused).forms[0]["entry"].errors == [NSFW_ONLY]
    assert Collection.objects.get().nsfw is False
    assert client.post(url, {**data, "items-0-entry": hidden.pk}).status_code == 302
    assert [one.entry.id for one in selectors.list_items(row.pk, mode=PRIVATE)] == [hidden.pk]
