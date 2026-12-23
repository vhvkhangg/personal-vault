"""The one visibility filter: an entry is hidden exactly when it is NSFW and the PIN was
not entered (docs/privacy.md → The rule)."""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import product

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.vault import kinds
from apps.vault.models import Entry, EntryName
from apps.vault.selectors import in_trash, visible, visible_children, visible_links
from apps.vault.tests.factories import (
    MARKABLE_KIND,
    PLAIN_KIND,
    TEST_KINDS,
    UNKNOWN_KIND,
    make_entry,
)
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE
NOW = datetime(2026, 6, 1, tzinfo=UTC)
KINDS = (MARKABLE_KIND, PLAIN_KIND, UNKNOWN_KIND, "")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("kind", "nsfw", "trashed", "mode"),
    list(product(KINDS, (False, True), (False, True), PrivacyMode)),
)
def test_an_entry_is_hidden_only_when_it_is_nsfw_and_the_pin_was_not_entered(
    kind: str, nsfw: bool, trashed: bool, mode: PrivacyMode
) -> None:
    entry = make_entry(kind=kind, nsfw=nsfw)
    name = EntryName.objects.create(entry=entry, text="x", normalized="x", language="vi")
    if trashed:
        Entry.objects.filter(pk=entry.pk).update(deleted_at=NOW)
    allowed = mode is PRIVATE or not nsfw

    entries, names = Entry.objects.all(), EntryName.objects.all()
    live = [entry] if allowed and not trashed else []
    assert list(visible(entries, mode=mode)) == live
    assert visible(entries, mode=mode).count() == len(live)
    assert list(in_trash(entries, mode=mode)) == ([entry] if allowed and trashed else [])
    shown_names = [name] if live else []
    assert list(visible_children(names, mode=mode)) == shown_names
    assert list(visible_links(names, mode=mode, ends=("entry",))) == shown_names


@pytest.mark.django_db
def test_unknown_mode_is_treated_as_public() -> None:
    make_entry(nsfw=True)
    shown = make_entry()
    weird: object = "PRIVATE "  # not a PrivacyMode member
    ids = set(visible(Entry.objects.all(), mode=weird).values_list("pk", flat=True))  # type: ignore[arg-type]
    assert ids == {shown.pk}


def test_visible_refuses_child_records() -> None:
    with pytest.raises(TypeError):
        visible(ContentType.objects.all(), mode=PUBLIC)  # any model that is not an Entry


def test_registering_the_same_rule_twice_is_harmless() -> None:
    kinds.register(MARKABLE_KIND, can_be_nsfw=True)  # already registered: no error
    kinds.register(PLAIN_KIND)
    with pytest.raises(ValueError, match="another rule"):
        kinds.register(MARKABLE_KIND)
    with pytest.raises(ValueError, match="another rule"):
        kinds.register(PLAIN_KIND, can_be_nsfw=True)


def test_registry_refuses_malformed_kinds() -> None:
    for bad_kind in ("", "nodot", "Test.Upper", "a.b.c", "app.model\n"):
        with pytest.raises(ValueError, match="app_label"):
            kinds.register(bad_kind)


def test_only_stories_films_people_accounts_and_collections_can_be_nsfw() -> None:
    real = {
        kind: can_be
        for kind, can_be in kinds.REGISTRY.items()
        if kind not in TEST_KINDS and not kind.startswith("canarytest.")
    }
    assert {kind for kind, can_be in real.items() if can_be} == {
        "fiction.fiction",
        "film.film",
        "people.person",
        "people.account",
        "collection.collection",
    }
    assert {kind for kind, can_be in real.items() if not can_be} == {
        "feed.article",
        "feed.source",
        "finance.wallet",
        "knowledge.note",
        "location.place",
    }
