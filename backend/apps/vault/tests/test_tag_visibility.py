"""What PUBLIC mode may see of tags (docs/privacy.md → The rule): a tag that sits only on
NSFW entries is left out with its count, and a group when every tag in it is."""

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import services
from apps.vault.models import Entry, EntryTag, SyncChange, Tag, TagGroup
from apps.vault.selectors import (
    NSFW_EXACT_MESSAGE,
    EntryNotFound,
    TagNotFound,
    get_tag,
    group_rows,
    list_entries,
    list_entry_tags,
    list_tag_groups,
    tag_rows,
    visible,
)
from apps.vault.tests.factories import make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.text import normalize_name

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def counts(mode: PrivacyMode) -> dict[str, int]:
    return {t.name: t.count for g in list_tag_groups(mode=mode) for t in g.tags}


def group_names(mode: PrivacyMode) -> list[str]:
    return [g.name for g in list_tag_groups(mode=mode)]


def tagged(*names: str, nsfw: bool = False, trashed: bool = False) -> UUID:
    entry = make_entry(nsfw=nsfw)
    for name in names:
        services.tag_entry(entry.pk, Tag.objects.get(name=name).pk, mode=PRIVATE, now=T0)
    if trashed:
        services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    return entry.pk


@pytest.fixture
def secret_tag() -> Tag:
    """A tag, alone in its group, that one NSFW entry has."""
    group = services.create_group(mode=PRIVATE, name="Riêng CANARY-PRIVATE")
    tag = services.create_tag(group.pk, mode=PRIVATE, name="Bí Mật CANARY-PRIVATE")
    tagged(tag.name, nsfw=True)
    return tag


@pytest.mark.django_db
def test_an_unused_tag_shows_with_no_count_in_both_modes() -> None:
    assert counts(PUBLIC) == counts(PRIVATE)
    assert set(counts(PUBLIC).values()) == {0}
    assert group_names(PUBLIC) == group_names(PRIVATE)
    group = services.create_group(mode=PUBLIC, name="Nhóm mới")
    services.create_tag(group.pk, mode=PUBLIC, name="Tag mới")
    assert counts(PUBLIC)["Tag Mới"] == 0


def from_the_other_machine(row: Tag | TagGroup) -> None:
    """As sync leaves a received tag or group: here, with no change of it in the outbox here."""
    SyncChange.objects.filter(entity_id=row.pk).delete()


def renamed_there(row: Tag | TagGroup) -> None:
    """As sync writes the other machine's rename: its name and its rev, no change here."""
    name = "Tên máy kia CANARY-PRIVATE"
    type(row)._base_manager.filter(pk=row.pk).update(
        name=name, normalized=normalize_name(name), rev=new_id()
    )


# Where a tag or a group comes from, and whether the name it has now was given here.
NAMED_HERE = {
    "made here": True,
    "made here, renamed here": True,
    "made here, renamed there": False,
    "made there": False,
    "built-in": True,
    "built-in, renamed there": False,
}
# The entries that have the tag: (NSFW, in the trash).
USES: dict[str, list[tuple[bool, bool]]] = {
    "unused": [],
    "normal live": [(False, False)],
    "normal in the trash": [(False, True)],
    "NSFW live": [(True, False)],
    "NSFW in the trash": [(True, True)],
    "normal live and NSFW": [(False, False), (True, False)],
}
# The tag's group: (the other machine renamed it, a normal entry has another tag of it).
GROUPS = {
    "group named here": (False, False),
    "group renamed there": (True, False),
    "group renamed there, another tag of it in use": (True, True),
}


def _tag_from(origin: str) -> Tag:
    if origin.startswith("built-in"):
        tag = Tag.objects.get(name="HE")
    else:
        group = services.create_group(mode=PRIVATE, name="Nhóm CANARY-PRIVATE")
        tag = services.create_tag(group.pk, mode=PRIVATE, name="Mèo CANARY-PRIVATE")
    if origin == "made there":
        from_the_other_machine(tag)
    elif origin.endswith("renamed here"):
        services.rename_tag(tag.pk, mode=PRIVATE, name="Mun CANARY-PRIVATE")
    elif origin.endswith("renamed there"):
        renamed_there(tag)
    return tag


def _group_from(origin: str) -> TagGroup:
    if origin.startswith("built-in"):
        group = TagGroup.objects.get(name="Thể loại")
    else:
        group = services.create_group(mode=PRIVATE, name="Nhóm CANARY-PRIVATE")
    if origin == "made there":
        from_the_other_machine(group)
    elif origin.endswith("renamed here"):
        services.update_group(
            group.pk, mode=PRIVATE, name="Mun CANARY-PRIVATE", single_choice=False, position=9
        )
    elif origin.endswith("renamed there"):
        renamed_there(group)
    return group


@pytest.mark.django_db
@pytest.mark.parametrize("use", USES)
@pytest.mark.parametrize("origin", NAMED_HERE)
@pytest.mark.parametrize("group", GROUPS)
def test_a_tag_shows_on_a_visible_entry_or_with_names_from_here_and_no_nsfw_entry(
    group: str, origin: str, use: str
) -> None:
    tag = _tag_from(origin)
    group_renamed, other_in_use = GROUPS[group]
    if group_renamed:
        renamed_there(tag.group)
    if other_in_use:
        other = services.create_tag(tag.group_id, mode=PRIVATE, name="Tag thường")
        services.tag_entry(make_entry().pk, other.pk, mode=PRIVATE, now=T0)
    for nsfw, trashed in USES[use]:
        entry = make_entry(nsfw=nsfw)
        services.tag_entry(entry.pk, tag.pk, mode=PRIVATE, now=T0)
        if trashed:
            services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    on_a_visible_one = (False, False) in USES[use]
    on_an_nsfw_one = any(nsfw for nsfw, _ in USES[use])
    group_in_use = on_a_visible_one or other_in_use
    expected = on_a_visible_one or (
        NAMED_HERE[origin] and not on_an_nsfw_one and (group_in_use or not group_renamed)
    )

    def shown(mode: PrivacyMode) -> bool:
        listed = tag.pk in {t.id for g in list_tag_groups(mode=mode) for t in g.tags}
        assert listed == tag_rows(mode=mode).filter(pk=tag.pk).exists()
        try:
            found = get_tag(tag.pk, mode=mode).pk == tag.pk
        except TagNotFound:
            found = False
        assert listed == found
        return listed

    assert shown(PRIVATE)
    assert shown(PUBLIC) == expected
    # A built-in group has other built-in tags, unused; in any other group this tag is alone.
    a_tag_may_show = expected or origin.startswith("built-in")
    group_shows = group_in_use or (not group_renamed and a_tag_may_show)
    for mode, shows in ((PUBLIC, group_shows), (PRIVATE, True)):
        assert (tag.group_id in {g.id for g in list_tag_groups(mode=mode)}) == shows
        assert group_rows(mode=mode).filter(pk=tag.group_id).exists() == shows


@pytest.mark.django_db
@pytest.mark.parametrize("origin", NAMED_HERE)
def test_an_empty_group_shows_only_with_a_name_from_here(origin: str) -> None:
    group = _group_from(origin)
    assert group.pk in {g.id for g in list_tag_groups(mode=PRIVATE)}
    assert (group.pk in {g.id for g in list_tag_groups(mode=PUBLIC)}) == NAMED_HERE[origin]


@pytest.mark.django_db
def test_an_unused_tag_from_the_other_machine_needs_the_pin_until_a_normal_entry_has_it() -> None:
    group = services.create_group(mode=PRIVATE, name="Nhóm mới")
    tag = services.create_tag(group.pk, mode=PRIVATE, name="Mèo CANARY-PRIVATE")
    from_the_other_machine(tag)
    services.rename_tag(tag.pk, mode=PRIVATE, name="Mun CANARY-PRIVATE")  # not made by that
    assert "Mun CANARY-PRIVATE" not in counts(PUBLIC)
    assert group.name not in group_names(PUBLIC)
    assert counts(PRIVATE)["Mun CANARY-PRIVATE"] == 0
    assert group.name in group_names(PRIVATE)
    with pytest.raises(TagNotFound):
        get_tag(tag.pk, mode=PUBLIC)

    entry = tagged("Mun CANARY-PRIVATE")
    assert counts(PUBLIC)["Mun CANARY-PRIVATE"] == 1
    assert group.name in group_names(PUBLIC)

    services.trash_entry(entry, mode=PRIVATE, now=T0)  # on no page without the PIN any more
    assert "Mun CANARY-PRIVATE" not in counts(PUBLIC)


@pytest.mark.django_db
def test_an_unused_tag_made_here_or_built_in_still_shows_once_renamed() -> None:
    group = services.create_group(mode=PUBLIC, name="Nhóm mới")
    made_here = services.create_tag(group.pk, mode=PUBLIC, name="Tag mới")
    services.rename_tag(made_here.pk, mode=PUBLIC, name="Tag đổi tên")
    assert not SyncChange.objects.filter(entity_id=Tag.objects.get(name="HE").pk).exists()
    assert "HE" in counts(PUBLIC)
    services.rename_tag(Tag.objects.get(name="HE").pk, mode=PUBLIC, name="Kết Đẹp")
    services.rename_tag(Tag.objects.get(name="Kết Đẹp").pk, mode=PUBLIC, name="Kết Vui")
    assert {"Tag Đổi Tên", "Kết Vui"} <= set(counts(PUBLIC))


@pytest.mark.django_db
def test_a_tag_only_on_nsfw_entries_is_left_out_and_others_count_normal_ones(
    secret_tag: Tag,
) -> None:
    tagged("HE")
    tagged("HE", secret_tag.name, nsfw=True)
    public, private = counts(PUBLIC), counts(PRIVATE)
    assert public["HE"] == 1  # the NSFW entry is not counted
    assert secret_tag.name not in public
    assert (private["HE"], private[secret_tag.name]) == (2, 2)


@pytest.mark.django_db
def test_an_nsfw_entry_in_the_trash_still_hides_its_tag() -> None:
    tagged("HE", nsfw=True, trashed=True)
    tagged("BE", trashed=True)  # only normal entries: nothing to hide
    public = counts(PUBLIC)
    assert "HE" not in public
    assert public["BE"] == 0
    with pytest.raises(TagNotFound):
        get_tag(Tag.objects.get(name="HE").pk, mode=PUBLIC)


@pytest.mark.django_db
def test_a_tag_on_a_normal_entry_in_the_trash_does_not_show_an_nsfw_one() -> None:
    # The name is on no normal page, so an NSFW entry decides.
    tagged("HE", trashed=True)
    tagged("HE", nsfw=True)
    assert "HE" not in counts(PUBLIC)


@pytest.mark.django_db
def test_public_mode_cannot_use_a_tag_it_cannot_see(secret_tag: Tag) -> None:
    shown = make_entry()
    with pytest.raises(TagNotFound) as hidden:
        services.tag_entry(shown.pk, secret_tag.pk, mode=PUBLIC, now=T0)
    with pytest.raises(TagNotFound) as unknown:
        services.tag_entry(shown.pk, new_id(), mode=PUBLIC, now=T0)
    assert str(hidden.value) == str(unknown.value)
    services.tag_entry(shown.pk, secret_tag.pk, mode=PRIVATE, now=T0)  # with the PIN it may


@pytest.mark.django_db
def test_groups_in_order_without_those_whose_every_tag_is_hidden(secret_tag: Tag) -> None:
    tagged("1v1", nsfw=True)  # the only tag of "Cặp đôi"
    tagged("Cổ Trang", nsfw=True)  # "Bối cảnh" keeps "Hiện Đại"
    assert group_names(PRIVATE) == [
        "Kết thúc", "Cặp đôi", "Bối cảnh", "Thể loại", "Khác", "Chủ đề", "Riêng CANARY-PRIVATE",
    ]  # fmt: skip
    # An empty group shows, or a new one would seem lost.
    assert group_names(PUBLIC) == ["Kết thúc", "Bối cảnh", "Thể loại", "Khác", "Chủ đề"]


@pytest.mark.django_db
def test_filter_needs_all_tags() -> None:
    both = tagged("HE", "1v1", "Cổ Trang")
    tagged("HE", "Cổ Trang")
    ids = [Tag.objects.get(name=n).pk for n in ("HE", "1v1", "Cổ Trang")]
    assert [e.pk for e in list_entries(mode=PUBLIC, tag_ids=ids)] == [both]


@pytest.mark.django_db
def test_filter_by_an_nsfw_only_tag_looks_like_an_unknown_tag(secret_tag: Tag) -> None:
    assert list(list_entries(mode=PUBLIC, tag_ids=[secret_tag.pk])) == []
    assert list(list_entries(mode=PUBLIC, tag_ids=[new_id()])) == []
    assert len(list_entries(mode=PRIVATE, tag_ids=[secret_tag.pk])) == 1


@pytest.mark.django_db
def test_list_entry_tags_returns_nothing_if_entry_is_hidden_after_first_query() -> None:
    target = tagged("HE")
    tagged("HE")  # another normal entry keeps "HE" in _visible_tags
    hid = False

    def hide_after_first(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal hid
        result = execute(sql, params, many, context)
        if not hid:
            hid = True
            Entry.objects.filter(pk=target).update(nsfw=True)
        return result

    with connection.execute_wrapper(hide_after_first):
        assert list_entry_tags(target, mode=PUBLIC) == []

    assert hid
    # Already hidden id still fails at the first read (404).
    with pytest.raises(EntryNotFound):
        list_entry_tags(target, mode=PUBLIC)


@pytest.mark.django_db
def test_list_tag_groups_drops_group_hidden_and_renamed_after_first_query() -> None:
    target = tagged("1v1")
    group = Tag.objects.get(name="1v1").group
    renamed = "Nhóm bí mật CANARY-PRIVATE"
    hid = False

    def hide_and_rename_after_first(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal hid
        result = execute(sql, params, many, context)
        if not hid:
            hid = True
            Entry.objects.filter(pk=target).update(nsfw=True)
            TagGroup.objects.filter(pk=group.pk).update(name=renamed)
        return result

    with connection.execute_wrapper(hide_and_rename_after_first):
        groups = list_tag_groups(mode=PUBLIC)

    assert hid
    assert group.pk not in {g.id for g in groups}
    assert renamed not in {g.name for g in groups}


# --- managing tags and groups without the PIN ------------------------------------------


@pytest.mark.django_db
def test_a_hidden_tag_or_group_id_answers_as_unknown_in_management(secret_tag: Tag) -> None:
    hidden_group = secret_tag.group_id
    for tag_id, group_id in ((secret_tag.pk, hidden_group), (new_id(), new_id())):
        tag_calls: list[Callable[[], object]] = [
            partial(services.rename_tag, tag_id, mode=PUBLIC, name="X"),
            partial(services.delete_tag, tag_id, mode=PUBLIC),
        ]
        group_calls: list[Callable[[], object]] = [
            partial(services.create_tag, group_id, mode=PUBLIC, name="X"),
            # The name the hidden group's tag has: checking it alone says nothing either.
            partial(services.clean_tag_name, group_id, secret_tag.name, mode=PUBLIC),
            partial(
                services.update_group,
                group_id, mode=PUBLIC, name="X", single_choice=False, position=0,
            ),
            partial(services.delete_group, group_id, mode=PUBLIC),
        ]  # fmt: skip
        for call in tag_calls:
            with pytest.raises(TagNotFound):
                call()
        for call in group_calls:
            with pytest.raises(services.GroupNotFound):
                call()
    stored = Tag.objects.get(pk=secret_tag.pk)
    assert (stored.name, stored.rev) == (secret_tag.name, secret_tag.rev)
    assert TagGroup.objects.filter(pk=hidden_group, name="Riêng CANARY-PRIVATE").exists()


@pytest.mark.django_db
def test_a_name_clash_with_a_hidden_tag_or_group_says_only_the_fixed_text(
    secret_tag: Tag,
) -> None:
    beside = services.create_tag(
        TagGroup.objects.get(name="Bối cảnh").pk, mode=PRIVATE, name="Cạnh CANARY-PRIVATE"
    )
    tagged(beside.name, nsfw=True)
    shown = Tag.objects.get(name="Cổ Trang")
    clashes: list[Callable[[], object]] = [
        lambda: services.create_group(mode=PUBLIC, name="riêng canary-private"),
        lambda: services.update_group(
            shown.group_id, mode=PUBLIC, name="Riêng CANARY-PRIVATE", single_choice=False,
            position=0,
        ),
        lambda: services.create_tag(beside.group_id, mode=PUBLIC, name=beside.name),
        lambda: services.rename_tag(shown.pk, mode=PUBLIC, name=beside.name),
    ]  # fmt: skip
    for clash in clashes:
        with pytest.raises(services.HiddenTagName) as refused:
            clash()
        assert str(refused.value) == ""  # nothing of the hidden tag, not even in a log
    assert services.HiddenTagName.public_message == NSFW_EXACT_MESSAGE
    # A clash with one it can see says so, and with the PIN every clash does.
    with pytest.raises(services.DuplicateTagName):
        services.create_tag(shown.group_id, mode=PUBLIC, name="cổ trang")
    with pytest.raises(services.DuplicateTagName):
        services.create_tag(beside.group_id, mode=PRIVATE, name=beside.name)


@pytest.mark.django_db
def test_a_group_with_a_hidden_tag_cannot_be_deleted_and_shows_no_sign_of_it() -> None:
    group = services.create_group(mode=PUBLIC, name="Hai tag")
    plain = services.create_tag(group.pk, mode=PUBLIC, name="Thường")
    secret = services.create_tag(group.pk, mode=PUBLIC, name="Kín CANARY-PRIVATE")
    tagged(secret.name, nsfw=True)
    services.delete_tag(plain.pk, mode=PUBLIC)
    # Only the hidden tag is left: the group left the normal pages with it.
    with pytest.raises(services.GroupNotFound):
        services.delete_group(group.pk, mode=PUBLIC)
    assert Tag.objects.filter(pk=secret.pk).exists()


@pytest.mark.django_db
def test_nsfw_entries_never_answer_through_the_single_choice_rule() -> None:
    setting = TagGroup.objects.get(name="Bối cảnh")
    tagged("Cổ Trang", "Hiện Đại", nsfw=True)
    tagged("Cổ Trang")
    assert services.group_has_multi_tag_entries(setting.pk, mode=PUBLIC) is False
    assert services.group_has_multi_tag_entries(setting.pk, mode=PRIVATE) is True


@pytest.mark.django_db
@pytest.mark.parametrize("trashed", [False, True])
def test_new_tags_of_a_hidden_entry_are_not_found_like_those_of_an_unknown_one(
    trashed: bool,
) -> None:
    """Its own two tags too, which would pass as not new."""
    names = ("HE", "BE")  # one of them only: a single-choice group
    pair = [Tag.objects.get(name=name).pk for name in names]
    for name in names:
        tagged(name)  # on a normal entry, so the tags themselves are no secret
    hidden, normal = (tagged("HE", nsfw=nsfw, trashed=trashed) for nsfw in (True, False))
    EntryTag.objects.create(entry_id=hidden, tag_id=pair[1])
    for entry_id in (hidden, new_id()):
        for tag_ids in (pair, pair[:1], []):
            with pytest.raises(EntryNotFound):
                services.check_new_tags(entry_id, tag_ids, mode=PUBLIC)
    services.check_new_tags(hidden, pair, mode=PRIVATE)
    for mode in (PUBLIC, PRIVATE):
        services.check_new_tags(normal, pair[:1], mode=mode)
        with pytest.raises(services.OneTagPerGroup):
            services.check_new_tags(normal, pair, mode=mode)


@pytest.mark.django_db
def test_new_tags_say_nothing_of_a_hidden_tag() -> None:
    group = services.create_group(mode=PRIVATE, name="Riêng CANARY-PRIVATE", single_choice=True)
    tags = [
        services.create_tag(group.pk, mode=PRIVATE, name=f"Bí Mật {n} CANARY-PRIVATE")
        for n in range(2)
    ]
    for tag in tags:
        tagged(tag.name, nsfw=True)
    entry = tagged()
    for tag_ids in ([tag.pk for tag in tags], [new_id(), new_id()]):
        services.check_new_tags(entry, tag_ids, mode=PUBLIC)
    with pytest.raises(services.OneTagPerGroup):
        services.check_new_tags(entry, [tag.pk for tag in tags], mode=PRIVATE)


# --- property: PUBLIC tag counts are the counts as if hidden entries did not exist ----

TAG_NAMES = ["HE", "BE", "1v1", "Cổ Trang", "Hiện Đại"]
entry_specs = st.lists(
    st.tuples(
        st.lists(st.sampled_from(TAG_NAMES), unique=True, max_size=3),
        st.booleans(),  # nsfw
        st.booleans(),  # trashed
    ),
    max_size=10,
)


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs)
def test_public_counts_ignore_hidden_entries(specs: list[tuple[list[str], bool, bool]]) -> None:
    Entry.objects.all().delete()
    for names, nsfw, trashed in specs:
        tagged(*names, nsfw=nsfw, trashed=trashed)
    # Read from the rows: in a single-choice group a later tag replaced an earlier one.
    links = EntryTag.objects.values_list("tag__name", "entry__nsfw", "entry__deleted_at")
    on_live = {name for name, nsfw, gone in links if not nsfw and gone is None}
    on_nsfw = {name for name, nsfw, _ in links if nsfw}
    public = counts(PUBLIC)
    hidden = Entry.objects.filter(nsfw=True)
    hidden.delete()
    without_hidden = counts(PRIVATE)
    left_out = on_nsfw - on_live
    assert public == {name: n for name, n in without_hidden.items() if name not in left_out}


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs)
def test_public_mode_uses_and_shows_exactly_the_tags_it_lists(
    specs: list[tuple[list[str], bool, bool]],
) -> None:
    Entry.objects.all().delete()
    entry_ids = [tagged(*names, nsfw=nsfw, trashed=trashed) for names, nsfw, trashed in specs]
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


@pytest.mark.django_db
def test_a_visible_entry_shows_all_its_tags(secret_tag: Tag) -> None:
    entry = tagged("HE", secret_tag.name)
    assert {t.name for t in list_entry_tags(entry, mode=PUBLIC)} == {"HE", secret_tag.name}
    assert visible(Entry.objects.all(), mode=PUBLIC).filter(pk=entry).exists()
