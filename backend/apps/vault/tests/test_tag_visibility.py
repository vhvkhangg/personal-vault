"""What PUBLIC mode may see of tags (docs/modules/vault.md → Slice 5 → Privacy)."""

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import services
from apps.vault.models import Entry, Tag, TagGroup
from apps.vault.selectors import (
    EntryNotFound,
    TagNotFound,
    get_tag,
    list_entries,
    list_entry_tags,
    list_tag_groups,
    visible,
)
from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def counts(mode: PrivacyMode) -> dict[str, int]:
    return {t.name: t.count for g in list_tag_groups(mode=mode) for t in g.tags}


def tagged(kind: str, *names: str, nsfw: bool = False, override: Sensitivity | None = None) -> UUID:
    entry = make_entry(kind=kind, nsfw=nsfw, override=override)
    for name in names:
        services.tag_entry(entry.pk, Tag.objects.get(name=name).pk, mode=PRIVATE, now=T0)
    return entry.pk


@pytest.fixture
def secret_tag() -> Tag:
    group = services.create_group(mode=PRIVATE, name="Riêng")
    return services.create_tag(group.pk, mode=PRIVATE, name="Bí Mật CANARY-PRIVATE")


@pytest.mark.django_db
def test_public_mode_lists_only_tags_of_visible_entries(secret_tag: Tag) -> None:
    tagged(PUBLIC_KIND, "HE")
    tagged(PRIVATE_KIND, "HE", secret_tag.name)
    public = counts(PUBLIC)
    assert public == {"HE": 1}  # the hidden entry is not counted; its own tag is not listed
    private = counts(PRIVATE)
    assert private["HE"] == 2
    assert private[secret_tag.name] == 1
    assert private["BE"] == 0  # PRIVATE mode lists unused tags too


@pytest.mark.django_db
def test_public_mode_cannot_use_a_tag_it_cannot_see(secret_tag: Tag) -> None:
    tagged(PRIVATE_KIND, secret_tag.name)
    shown = make_entry(kind=PUBLIC_KIND)
    with pytest.raises(TagNotFound) as private_tag:
        services.tag_entry(shown.pk, secret_tag.pk, mode=PUBLIC, now=T0)
    with pytest.raises(TagNotFound) as unknown_tag:
        services.tag_entry(shown.pk, new_id(), mode=PUBLIC, now=T0)
    assert str(private_tag.value) == str(unknown_tag.value)
    services.tag_entry(shown.pk, secret_tag.pk, mode=PRIVATE, now=T0)  # PRIVATE mode may


@pytest.mark.django_db
def test_private_mode_lists_every_group_in_order() -> None:
    names = [g.name for g in list_tag_groups(mode=PRIVATE)]
    assert names[:5] == ["Kết thúc", "Cặp đôi", "Bối cảnh", "Thể loại", "Khác"]


@pytest.mark.django_db
def test_public_mode_lists_only_groups_with_a_visible_tag(secret_tag: Tag) -> None:
    tagged(PUBLIC_KIND, "Cổ Trang")
    tagged(PUBLIC_KIND, "HE")
    tagged(PRIVATE_KIND, "1v1", secret_tag.name)
    names = [g.name for g in list_tag_groups(mode=PUBLIC)]
    assert names == ["Kết thúc", "Bối cảnh"]  # in order; no empty or private-only group


@pytest.mark.django_db
def test_filter_needs_all_tags() -> None:
    both = tagged(PUBLIC_KIND, "HE", "1v1", "Cổ Trang")
    tagged(PUBLIC_KIND, "HE", "Cổ Trang")
    ids = [Tag.objects.get(name=n).pk for n in ("HE", "1v1", "Cổ Trang")]
    assert [e.pk for e in list_entries(mode=PUBLIC, tag_ids=ids)] == [both]


@pytest.mark.django_db
def test_filter_by_a_private_only_tag_looks_like_an_unknown_tag(secret_tag: Tag) -> None:
    tagged(PRIVATE_KIND, secret_tag.name)
    assert list(list_entries(mode=PUBLIC, tag_ids=[secret_tag.pk])) == []
    assert list(list_entries(mode=PUBLIC, tag_ids=[new_id()])) == []
    assert len(list_entries(mode=PRIVATE, tag_ids=[secret_tag.pk])) == 1


@pytest.mark.django_db
def test_list_entry_tags_returns_nothing_if_entry_is_hidden_after_first_query() -> None:
    target = tagged(PUBLIC_KIND, "HE")
    tagged(PUBLIC_KIND, "HE")  # another PUBLIC entry keeps "HE" in _visible_tags
    hid = False

    def hide_after_first(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal hid
        result = execute(sql, params, many, context)
        if not hid:
            hid = True
            Entry.objects.filter(pk=target).update(sensitivity_override=Sensitivity.PRIVATE)
        return result

    with connection.execute_wrapper(hide_after_first):
        assert list_entry_tags(target, mode=PUBLIC) == []

    assert hid
    # Already hidden id still fails at the first read (404).
    with pytest.raises(EntryNotFound):
        list_entry_tags(target, mode=PUBLIC)


@pytest.mark.django_db
def test_list_tag_groups_drops_group_hidden_and_renamed_after_first_query() -> None:
    target = tagged(PUBLIC_KIND, "HE")
    group = Tag.objects.get(name="HE").group
    renamed = "Nhóm bí mật CANARY-PRIVATE"
    hid = False

    def hide_and_rename_after_first(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal hid
        result = execute(sql, params, many, context)
        if not hid:
            hid = True
            Entry.objects.filter(pk=target).update(sensitivity_override=Sensitivity.PRIVATE)
            TagGroup.objects.filter(pk=group.pk).update(name=renamed)
        return result

    with connection.execute_wrapper(hide_and_rename_after_first):
        groups = list_tag_groups(mode=PUBLIC)

    assert hid
    assert group.pk not in {g.id for g in groups}
    assert renamed not in {g.name for g in groups}


# --- property: PUBLIC tag counts are the counts as if hidden entries did not exist ----

TAG_NAMES = ["HE", "BE", "1v1", "Cổ Trang", "Hiện Đại"]
entry_specs = st.lists(
    st.tuples(
        st.sampled_from([PUBLIC_KIND, PRIVATE_KIND]),
        st.lists(st.sampled_from(TAG_NAMES), unique=True, max_size=3),
        st.booleans(),  # nsfw
        st.sampled_from([None, Sensitivity.PUBLIC, Sensitivity.PRIVATE]),  # override
    ),
    max_size=10,
)


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs)
def test_public_counts_ignore_hidden_entries(
    specs: list[tuple[str, list[str], bool, Sensitivity | None]],
) -> None:
    Entry.objects.all().delete()
    for kind, names, nsfw, override in specs:
        tagged(kind, *names, nsfw=nsfw, override=override)
    public = counts(PUBLIC)
    hidden = Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk"))
    hidden.delete()
    without_hidden = {name: n for name, n in counts(PRIVATE).items() if n > 0}
    assert public == without_hidden


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs)
def test_public_mode_uses_and_shows_exactly_the_tags_it_lists(
    specs: list[tuple[str, list[str], bool, Sensitivity | None]],
) -> None:
    Entry.objects.all().delete()
    entry_ids = [tagged(kind, *names, nsfw=nsfw, override=o) for kind, names, nsfw, o in specs]
    listed = {t.id for g in list_tag_groups(mode=PUBLIC) for t in g.tags}
    usable = set()
    for tag in Tag.objects.all():
        with contextlib.suppress(TagNotFound):
            usable.add(get_tag(tag.pk, mode=PUBLIC).pk)
        if list_entries(mode=PUBLIC, tag_ids=[tag.pk]).exists():
            assert tag.pk in listed  # filtering finds entries only through a listed tag
    shown = set()
    for entry_id in entry_ids:
        with contextlib.suppress(EntryNotFound):
            shown |= {t.pk for t in list_entry_tags(entry_id, mode=PUBLIC)}
    assert usable == listed  # one rule: PUBLIC may use exactly the tags it may list
    assert shown <= listed
