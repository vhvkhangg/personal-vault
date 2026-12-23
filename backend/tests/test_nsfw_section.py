"""What the NSFW section (`/api/nsfw/…`) lists and creates, over every module
(docs/privacy.md). Who may open it: apps/users/tests/test_nsfw_section.py."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from django.test import Client
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.collection.services import add_item
from apps.collection.tests.factories import make_collection
from apps.fiction.models import Fiction
from apps.fiction.selectors import list_fiction
from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.knowledge.tests.factories import make_note
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_account, make_person, tiktok
from apps.vault import services as vault
from apps.vault.models import Currency, Entry, Tag
from apps.vault.selectors import (
    list_entries,
    list_tag_groups,
    list_trash,
    search_global,
    search_module,
)
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.helpers import make_owner_client, unlock

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
JSON = "application/json"
MODULES = ("fiction", "film", "people", "accounts", "collections")


def both_marks() -> dict[str, tuple[Entry, Entry]]:
    """A normal and an NSFW entry of every kind that can be NSFW."""
    return {
        "fiction": (make_fiction("Mưa một"), make_fiction("Mưa CANARY-PRIVATE", nsfw=True)),
        "film": (make_film("Mưa hai"), make_film("Mưa CANARY-PRIVATE", nsfw=True)),
        "people": (make_person("Mưa ba"), make_person("Mưa CANARY-PRIVATE", nsfw=True)),
        "accounts": (
            make_account("Mưa bốn", handle="bon"),
            make_account("Mưa CANARY-PRIVATE", handle="rieng", nsfw=True),
        ),
        "collections": (
            make_collection("Mưa năm"),
            make_collection("Mưa CANARY-PRIVATE", nsfw=True),
        ),
    }


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def ids(rows: list[dict[str, Any]]) -> set[str]:
    return {row["id"] for row in rows}


def pks(entries: list[Entry]) -> set[str]:
    return {str(entry.pk) for entry in entries}


# --- lists ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_every_list_of_the_section_holds_only_nsfw_entries(owner: Client) -> None:
    made = both_marks()
    make_note("Mưa sáu")
    for module, (normal, hidden) in made.items():
        assert ids(owner.get(f"/api/{module}").json()["items"]) == {str(normal.pk)}, module
        assert ids(owner.get(f"/api/nsfw/{module}").json()["items"]) == {str(hidden.pk)}, module
    hidden_ids = pks([hidden for _, hidden in made.values()])
    listed = owner.get("/api/nsfw/entries").json()
    assert (ids(listed["items"]), listed["count"]) == (hidden_ids, len(made))


@pytest.mark.django_db
def test_search_in_the_section_finds_only_nsfw_entries(owner: Client) -> None:
    made = both_marks()
    make_note("Mưa sáu")

    def found(path: str) -> set[str]:
        answer = owner.post(path, {"text": "mưa"}, content_type=JSON).json()
        return {item["id"] for group in answer["groups"] for item in group["items"]}

    assert found("/api/nsfw/search") == pks([hidden for _, hidden in made.values()])
    assert not found("/api/search") & found("/api/nsfw/search")
    body = {"text": "mưa", "module": "fiction"}
    page = owner.post("/api/nsfw/search/module", body, content_type=JSON).json()
    assert (ids(page["items"]), page["count"]) == ({str(made["fiction"][1].pk)}, 1)
    notes = {"text": "mưa", "module": "knowledge"}
    assert owner.post("/api/nsfw/search/module", notes, content_type=JSON).json()["count"] == 0


@pytest.mark.django_db
def test_tag_counts_in_the_section_count_only_nsfw_entries(owner: Client) -> None:
    tag = Tag.objects.get(name="HE")
    for number in range(3):
        story = make_fiction(f"Truyện {number}")
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    vault.tag_entry(hidden.pk, tag.pk, mode=PRIVATE, now=T0)

    def count(path: str) -> int:
        [found] = [t for g in owner.get(path).json() for t in g["tags"] if t["name"] == "HE"]
        return int(found["count"])

    assert (count("/api/tags"), count("/api/nsfw/tags")) == (3, 1)
    # The admin gives no scope: with the PIN it counts both kinds, as before.
    [both] = [t for g in list_tag_groups(mode=PRIVATE) for t in g.tags if t.name == "HE"]
    assert both.count == 4


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/api/trash", "/api/nsfw/trash"])
def test_emptying_the_trash_takes_only_the_entries_of_its_path(path: str, owner: Client) -> None:
    normal, hidden = make_fiction("Truyện thường"), make_fiction("CANARY-PRIVATE", nsfw=True)
    for story in (normal, hidden):
        vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    goes, stays = (hidden, normal) if "nsfw" in path else (normal, hidden)
    assert ids(owner.get(path).json()["items"]) == {str(goes.pk)}
    assert owner.post(f"{path}/empty").status_code == 204
    assert list(Fiction.objects.values_list("pk", flat=True)) == [stays.pk]


@pytest.mark.django_db
def test_a_scope_without_the_pin_is_empty() -> None:
    both_marks()
    assert not list_entries(mode=PUBLIC, only_nsfw=True).exists()
    assert search_global("mưa", mode=PUBLIC, tag_ids=[], only_nsfw=True).groups == []
    vault.trash_entry(Fiction.objects.get(nsfw=True).pk, mode=PRIVATE, now=T0)
    vault.empty_trash(mode=PUBLIC, only_nsfw=True)
    assert Fiction.objects.count() == 2


@pytest.mark.django_db
def test_a_detail_in_the_section_shows_what_hangs_on_it_of_both_kinds(owner: Client) -> None:
    author = make_person("Tác giả thường")
    normal, hidden = make_fiction("Truyện thường"), make_fiction("CANARY-PRIVATE", nsfw=True)
    for story in (normal, hidden):
        add_credit(story.pk, mode=PRIVATE, person_id=author.pk, role=CreditRole.AUTHOR)
    account = make_account("Kênh thường", handle="thuong", person=author)
    secret = make_account("Kênh CANARY-PRIVATE", handle="rieng", person=author, nsfw=True)

    assert owner.get(f"/api/nsfw/people/{author.pk}").json()["nsfw"] is False
    works = owner.get(f"/api/nsfw/people/{author.pk}/works").json()
    assert {row["work"]["id"] for row in works} == pks([normal, hidden])
    accounts = owner.get(f"/api/nsfw/people/{author.pk}/accounts").json()
    assert ids(accounts) == pks([account, secret])
    # The list narrowed by the same person is a list: only NSFW ones.
    for path, only in (("fiction", hidden), ("accounts", secret)):
        listed = owner.get(f"/api/nsfw/{path}?person={author.pk}").json()["items"]
        assert ids(listed) == {str(only.pk)}
    [credit] = owner.get(f"/api/nsfw/works/{hidden.pk}/credits").json()
    assert credit["person"]["name"] == "Tác giả thường"
    normal_path = owner.get(f"/api/people/{author.pk}/works").json()
    assert {row["work"]["id"] for row in normal_path} == {str(normal.pk)}


@pytest.mark.django_db
def test_an_nsfw_collection_shows_its_items_in_the_section(owner: Client) -> None:
    shelf = make_collection("Kệ CANARY-PRIVATE", nsfw=True)
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    [row] = owner.get("/api/nsfw/collections").json()["items"]
    assert row["item_count"] == 1
    [item] = owner.get(f"/api/nsfw/collections/{shelf.pk}/items").json()
    assert item["entry"]["id"] == str(story.pk)
    assert owner.get(f"/api/collections/{shelf.pk}/items").status_code == 404


@pytest.mark.django_db
def test_dedup_in_the_section_names_both_kinds(owner: Client) -> None:
    normal, hidden = both_marks()["fiction"]
    body = {"text": "mưa", "kind": "fiction.fiction"}
    section = owner.post("/api/nsfw/dedup", body, content_type=JSON).json()
    assert {match["entry_id"] for match in section["similar"]} == pks([normal, hidden])
    exact = {"text": "Mưa một", "kind": "fiction.fiction"}
    [match] = owner.post("/api/nsfw/dedup", exact, content_type=JSON).json()["exact"]
    assert match["entry_id"] == str(normal.pk)
    secret = {"text": "Mưa CANARY-PRIVATE", "kind": "fiction.fiction"}
    answer = owner.post("/api/nsfw/dedup", secret, content_type=JSON).json()
    assert [m["entry_id"] for m in answer["exact"]] == [str(hidden.pk)]
    assert answer["message"] is None
    normal_answer = owner.post("/api/dedup", secret, content_type=JSON).json()
    assert (normal_answer["exact"], normal_answer["nsfw_exact"]) == ([], True)


# --- property: the section and the normal path split what the PIN shows ----------------

entry_specs = st.lists(st.tuples(st.booleans(), st.booleans(), st.booleans()), max_size=8)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs, with_tag=st.booleans())
def test_the_scope_splits_a_list_and_a_search(
    specs: list[tuple[bool, bool, bool]], with_tag: bool
) -> None:
    Entry.objects.all().delete()
    tag = Tag.objects.get(name="HE")
    for number, (nsfw, tagged, gone) in enumerate(specs):
        story = make_fiction(f"Mưa {number} CANARY-PRIVATE" if nsfw else f"Mưa {number}", nsfw=nsfw)
        if tagged:
            vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
        if gone:
            vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    tag_ids = [tag.pk] if with_tag else []

    def answers(mode: PrivacyMode, only_nsfw: bool = False) -> list[set[UUID]]:
        groups = search_global("mưa", mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw).groups
        page = search_module(
            "mưa", mode=mode, module="fiction", tag_ids=tag_ids, limit=100, only_nsfw=only_nsfw
        )
        assert page.count == len(page.items)
        return [
            {row.pk for row in list_fiction(mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)},
            {row.pk for row in list_entries(mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)},
            {row.pk for group in groups for row in group.items},
            {row.pk for row in page.items},
            {row.pk for row in list_trash(mode=mode, only_nsfw=only_nsfw)},
        ]

    marked = set(Entry.objects.filter(nsfw=True).values_list("pk", flat=True))
    everything = answers(PRIVATE)
    assert answers(PRIVATE, only_nsfw=True) == [found & marked for found in everything]
    assert answers(PUBLIC) == [found - marked for found in everything]


# --- creating and marking ---------------------------------------------------------------


def _new(name: str) -> dict[str, Any]:
    return {"names": [{"text": name, "language": "vi"}]}


def markable_bodies() -> dict[str, dict[str, Any]]:
    return {
        "fiction": {"format": "text"},
        "film": {"format": "movie", "style": "other"},
        "people": {"role": "creator"},
        "accounts": {"platform": str(tiktok().pk), "handle": "synthetic_new"},
        "collections": {},
    }


@pytest.mark.django_db
@pytest.mark.parametrize("module", MODULES)
def test_the_path_says_the_mark_of_a_new_entry(
    module: str, owner: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    for path, nsfw in ((f"/api/{module}", False), (f"/api/nsfw/{module}", True)):
        body = {**markable_bodies()[module], **_new(f"Mới {nsfw} CANARY-PRIVATE")}
        if module == "accounts":
            body["handle"] = f"synthetic_{nsfw}"
        created = owner.post(path, body, content_type=JSON)
        assert created.status_code == 201, created.content
        assert created.json()["nsfw"] is nsfw
        assert Entry.objects.get(pk=created.json()["id"]).nsfw is nsfw
    # Logs carry ids only (hard rule 2), when an NSFW entry is made too.
    assert "CANARY-PRIVATE" not in caplog.text
    assert normalize_name("CANARY-PRIVATE") not in caplog.text


@pytest.mark.django_db
@pytest.mark.parametrize("module", MODULES)
def test_no_create_payload_takes_the_mark(module: str, owner: Client) -> None:
    body = {**markable_bodies()[module], **_new("CANARY-PRIVATE"), "nsfw": True}
    for path in (f"/api/{module}", f"/api/nsfw/{module}"):
        assert owner.post(path, body, content_type=JSON).status_code == 422
    assert not Entry.objects.exists()


@pytest.mark.django_db
def test_a_kind_that_cannot_be_nsfw_is_refused_in_the_section(owner: Client) -> None:
    vnd = str(Currency.objects.get(code="VND").pk)
    feed = {"url": "https://added-feed.test/new"}
    bodies: dict[str, dict[str, Any]] = {
        "notes": {**_new("Mới"), "body": "x"},
        "places": _new("Mới"),
        "wallets": {
            **_new("Mới"), "wallet_type": "cash", "currency": vnd, "opening_balance": "10",
        },
        "feed/sources": {**_new("Mới"), **feed},
        "feed/articles": {**_new("Mới"), **feed},
        "feed/items/save": {"item_ids": []},
    }  # fmt: skip
    for path, body in bodies.items():
        refused = owner.post(f"/api/nsfw/{path}", body, content_type=JSON)
        assert (refused.status_code, refused.json()) == (
            400, {"detail": vault.KindCannotBeNsfw.public_message},
        ), path  # fmt: skip
    assert not Entry.objects.exists()
    for path, body in bodies.items():
        assert owner.post(f"/api/{path}", body, content_type=JSON).status_code in (200, 201), path


@pytest.mark.django_db
def test_the_mark_changes_only_from_the_section(owner: Client) -> None:
    story = make_fiction("Truyện thử")

    def mark(prefix: str, *, nsfw: bool) -> int:
        body = json.dumps({"nsfw": nsfw})
        path = f"{prefix}/entries/{story.pk}/nsfw"
        return owner.put(path, body, content_type=JSON).status_code

    assert mark("/api", nsfw=True) == 400  # the PIN is open, but this is the normal path
    story.refresh_from_db()
    assert story.nsfw is False
    assert mark("/api/nsfw", nsfw=True) == 204
    assert owner.get("/api/fiction").json()["count"] == 0
    assert owner.get("/api/nsfw/fiction").json()["count"] == 1
    assert mark("/api", nsfw=False) == 404  # hidden there, like a missing one
    assert mark("/api/nsfw", nsfw=False) == 204
    assert owner.get("/api/fiction").json()["count"] == 1
