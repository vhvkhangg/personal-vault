"""Tag groups, tags and tagging (docs/modules/vault.md → Slice 5)."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from apps.vault import services
from apps.vault.models import EntryTag, Tag, TagGroup
from apps.vault.selectors import EntryNotFound, list_entry_tags, list_tag_groups
from apps.vault.tests.factories import PRIVATE_KIND, make_entry
from shared.privacy import PrivacyMode

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def group(name: str = "Nhóm thử", *, single_choice: bool = False) -> TagGroup:
    return services.create_group(mode=PRIVATE, name=name, single_choice=single_choice)


def tag(name: str, *, in_group: TagGroup | None = None) -> Tag:
    return services.create_tag((in_group or group()).pk, mode=PRIVATE, name=name)


@pytest.mark.django_db
def test_seeded_groups_and_tags_are_there() -> None:
    seeded = {g.name: [t.name for t in g.tags.order_by("name")] for g in TagGroup.objects.all()}
    assert seeded["Kết thúc"] == ["BE", "HE", "OE"]
    assert seeded["Cặp đôi"] == ["1v1"]
    assert seeded["Bối cảnh"] == ["Cổ Trang", "Hiện Đại"]
    assert seeded["Thể loại"] == []
    assert seeded["Khác"] == []
    assert TagGroup.objects.get(name="Kết thúc").single_choice is True


@pytest.mark.django_db
def test_tag_names_get_word_capitals_and_keep_the_rest() -> None:
    g = group()
    assert tag("cổ trang hiện đại", in_group=g).name == "Cổ Trang Hiện Đại"
    assert tag("xianxia", in_group=g).name == "Xianxia"
    assert tag("abo", in_group=g).name == "Abo"
    assert tag("GL", in_group=g).name == "GL"
    assert tag("2v1", in_group=g).name == "2v1"


@pytest.mark.django_db
def test_same_tag_twice_in_a_group_is_refused() -> None:
    g = group()
    tag("Sủng", in_group=g)
    with pytest.raises(services.DuplicateTagName):
        tag("SỦNG!", in_group=g)
    tag("Sủng", in_group=group("Nhóm khác"))  # another group is fine


@pytest.mark.django_db
def test_empty_tag_or_group_names_are_refused() -> None:
    with pytest.raises(services.InvalidTagName):
        group(" !! ")
    with pytest.raises(services.InvalidTagName):
        tag("​")


@pytest.mark.django_db
def test_tagging_is_an_entry_write_and_idempotent() -> None:
    entry = make_entry()
    t = tag("Sủng")
    old_rev = entry.rev
    services.tag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)
    services.tag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)  # no second row
    entry.refresh_from_db()
    assert entry.rev != old_rev
    assert EntryTag.objects.filter(entry=entry).count() == 1


@pytest.mark.django_db
def test_single_choice_group_replaces_the_previous_tag() -> None:
    ending = TagGroup.objects.get(name="Kết thúc")
    he, be = (Tag.objects.get(group=ending, name=n) for n in ("HE", "BE"))
    entry = make_entry()
    services.tag_entry(entry.pk, he.pk, mode=PRIVATE, now=T0)
    services.tag_entry(entry.pk, be.pk, mode=PRIVATE, now=T0)
    assert [t.name for t in list_entry_tags(entry.pk, mode=PRIVATE)] == ["BE"]


@pytest.mark.django_db
def test_multi_choice_group_keeps_several_tags() -> None:
    setting = TagGroup.objects.get(name="Bối cảnh")
    entry = make_entry()
    for t in Tag.objects.filter(group=setting):
        services.tag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)
    assert len(list_entry_tags(entry.pk, mode=PRIVATE)) == 2


@pytest.mark.django_db
def test_untag_entry() -> None:
    entry = make_entry()
    t = tag("Sủng")
    services.tag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)
    services.untag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)
    assert list(list_entry_tags(entry.pk, mode=PRIVATE)) == []


@pytest.mark.django_db
def test_group_with_tags_cannot_be_deleted() -> None:
    g = group()
    t = tag("Sủng", in_group=g)
    with pytest.raises(services.GroupNotEmpty):
        services.delete_group(g.pk, mode=PRIVATE)
    services.delete_tag(t.pk, mode=PRIVATE, now=T0)
    services.delete_group(g.pk, mode=PRIVATE)
    assert not TagGroup.objects.filter(pk=g.pk).exists()


@pytest.mark.django_db
def test_deleting_a_tag_untags_entries_and_stamps_them() -> None:
    entry = make_entry()
    t = tag("Sủng")
    services.tag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)
    entry.refresh_from_db()
    rev_after_tagging = entry.rev
    services.delete_tag(t.pk, mode=PRIVATE, now=T0)
    entry.refresh_from_db()
    assert entry.rev != rev_after_tagging
    assert not EntryTag.objects.filter(entry=entry).exists()


@pytest.mark.django_db
def test_hidden_entry_cannot_be_tagged_or_read_in_public_mode() -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    t = tag("Sủng")
    with pytest.raises(EntryNotFound):
        services.tag_entry(hidden.pk, t.pk, mode=PUBLIC, now=T0)
    with pytest.raises(EntryNotFound):
        list_entry_tags(hidden.pk, mode=PUBLIC)


@pytest.mark.django_db
def test_group_cannot_become_single_choice_while_an_entry_has_two_of_its_tags() -> None:
    setting = TagGroup.objects.get(name="Bối cảnh")
    entry = make_entry()
    for t in Tag.objects.filter(group=setting):
        services.tag_entry(entry.pk, t.pk, mode=PRIVATE, now=T0)
    with pytest.raises(services.GroupHasMultiTagEntries):
        services.update_group(
            setting.pk, mode=PRIVATE, name=setting.name, single_choice=True, position=0
        )
    old_town = Tag.objects.get(group=setting, name="Cổ Trang")
    services.untag_entry(entry.pk, old_town.pk, mode=PRIVATE, now=T0)
    assert services.update_group(
        setting.pk, mode=PRIVATE, name=setting.name, single_choice=True, position=0
    ).single_choice


@pytest.mark.django_db
def test_seed_ids_are_fixed_so_both_machines_agree() -> None:
    assert str(TagGroup.objects.get(name="Kết thúc").pk) == "01a21261-aef7-76da-9745-1523f11a7015"
    assert str(Tag.objects.get(name="HE").pk) == "01a21261-aef7-76da-9745-1528787655e6"


@pytest.mark.django_db
def test_group_and_tag_management_refuses_public_mode() -> None:
    # A duplicate-name error would reveal a private-only tag, so these never run in PUBLIC.
    g = group()
    t = tag("Sủng", in_group=g)
    calls: list[Callable[[], object]] = [
        lambda: services.clean_group_name("X", mode=PUBLIC),
        lambda: services.clean_tag_name(g.pk, "X", mode=PUBLIC),
        lambda: services.group_has_multi_tag_entries(g.pk, mode=PUBLIC),
        lambda: services.create_group(mode=PUBLIC, name="X"),
        lambda: services.update_group(g.pk, mode=PUBLIC, name="X", single_choice=False, position=0),
        lambda: services.delete_group(g.pk, mode=PUBLIC),
        lambda: services.create_tag(g.pk, mode=PUBLIC, name="X"),
        lambda: services.rename_tag(t.pk, mode=PUBLIC, name="X"),
        lambda: services.delete_tag(t.pk, mode=PUBLIC, now=T0),
    ]
    for call in calls:
        with pytest.raises(services.PrivateModeRequired):
            call()
    assert Tag.objects.filter(pk=t.pk, name="Sủng").exists()


@pytest.mark.django_db
def test_tags_are_listed_in_vietnamese_alphabet_order() -> None:
    g = group("Thể loại thử")
    entry = make_entry()
    for name in ("Xuyên Không", "Đô Thị", "Bá Đạo", "Ân Oán"):
        services.tag_entry(entry.pk, tag(name, in_group=g).pk, mode=PRIVATE, now=T0)
    listed = next(view for view in list_tag_groups(mode=PRIVATE) if view.id == g.pk)
    expected = ["Ân Oán", "Bá Đạo", "Đô Thị", "Xuyên Không"]
    assert [t.name for t in listed.tags] == expected
    assert [t.name for t in list_entry_tags(entry.pk, mode=PRIVATE)] == expected
