"""The conditions of a collection that fills itself: what is stored, refused and shown
(docs/modules/small-gaps.md → 3. Collections)."""

from typing import Any

import pytest

from apps.collection import rules, selectors, services
from apps.collection.models import Collection
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, make_collection, make_filled
from apps.fiction.tests.factories import make_fiction
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange, Tag
from apps.vault.selectors import VaultError
from shared.ids import new_id

NO_RULE: dict[str, Any] = {
    "kinds": [], "tags": [], "without_tags": [], "rating_from": None, "favorite": False,
    "statuses": [], "order": "name",
}  # fmt: skip
FICTION, FILM = "fiction.fiction", "film.film"
PICK_ONE = "Chọn ít nhất một điều kiện."
FIXED = "Cách xếp mục chọn lúc tạo nên không đổi được."
FILLS_ITSELF = "Bộ này tự đầy theo điều kiện. Sửa điều kiện thay vì thêm mục."
UNREADABLE = "Không đọc được điều kiện của bộ này. Sửa điều kiện để chọn lại."
TAG_NOT_SEEN = (
    "Không thấy một tag của điều kiện nên bộ này đang trống. "
    "Mở NSFW để xem có lại không, hoặc sửa điều kiện."
)
pytestmark = pytest.mark.django_db


def _tag(name: str = "HE") -> str:
    return str(Tag.objects.get(name=name).pk)


def _new_tag(name: str) -> Tag:
    group = Tag.objects.get(name="HE").group_id
    return vault.create_tag(group, mode=PRIVATE, name=name)


def _nsfw_tag() -> str:
    """A tag on an NSFW entry only: no name of it without the PIN."""
    tag = _new_tag("Tag CANARY-PRIVATE")
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    return str(tag.pk)


# --- what is stored ---------------------------------------------------------------------


def test_a_rule_is_stored_whole_with_sorted_lists_without_doubles() -> None:
    first, second = sorted([_tag("HE"), _tag("Cổ Trang")])
    row = make_filled(
        {"kinds": [FILM, FICTION, FILM], "tags": [second.upper(), first, second],
         "statuses": ["visited", "done", "done"]}
    )  # fmt: skip
    row.refresh_from_db()
    assert row.rule == {
        **NO_RULE, "kinds": [FICTION, FILM], "tags": [first, second],
        "statuses": ["done", "visited"],
    }  # fmt: skip


def test_a_collection_by_hand_has_no_rule() -> None:
    assert make_collection().rule is None
    assert Collection.objects.filter(rule__isnull=True).count() == 1


@pytest.mark.parametrize(
    "rule",
    [
        {"kinds": [FICTION]},
        {"rating_from": 1},
        {"rating_from": 10},
        {"favorite": True},
        {"statuses": ["want"]},
        {"favorite": True, "order": "newest"},
    ],
)
def test_one_condition_is_enough(rule: dict[str, Any]) -> None:
    assert make_filled(rule).rule == {**NO_RULE, **rule}


@pytest.mark.parametrize("rule", [{}, NO_RULE, {"order": "rating"}, {"kinds": []}])
def test_a_rule_without_a_condition_is_refused(rule: dict[str, Any]) -> None:
    with pytest.raises(VaultError) as refusal:
        make_filled(rule)
    assert refusal.value.public_message == PICK_ONE
    assert not Collection.objects.exists()


@pytest.mark.parametrize(
    "rule",
    [
        "fiction",
        ["kinds"],
        {"kinds": [FICTION], "country": "VN"},
        {"kinds": ["collection.collection"]},
        {"kinds": ["fiction.none"]},
        {"kinds": FICTION},
        {"kinds": [1]},
        {"kinds": [[FICTION]]},
        {"kinds": None},
        {"statuses": ["finished"]},
        {"statuses": {"done": True}},
        {"tags": ["HE"]},
        {"tags": [7]},
        {"tags": [str(new_id())]},
        {"without_tags": [str(new_id())]},
        {"favorite": "true"},
        {"favorite": 1},
        {"favorite": True, "order": "rank"},
        {"favorite": True, "order": None},
        {"favorite": True, "order": ["name"]},
    ],
)
def test_a_rule_that_does_not_fit_is_refused(rule: Any) -> None:
    with pytest.raises(rules.InvalidRule) as refusal:
        make_filled(rule)
    assert refusal.value.public_message == (
        "Điều kiện không hợp lệ. Hãy tải lại trang rồi chọn lại."
    )
    assert not Collection.objects.exists()


@pytest.mark.parametrize("rating", [0, 11, -1, True, "8", 8.0, 7.5, [8]])
def test_a_rating_out_of_range_is_refused(rating: object) -> None:
    with pytest.raises(rules.InvalidRuleRating) as refusal:
        make_filled({"rating_from": rating})
    assert refusal.value.public_message == "Điểm là số nguyên từ 1 đến 10, hoặc để trống."


@pytest.mark.parametrize("key", ["kinds", "tags", "without_tags", "statuses"])
def test_a_list_holds_fifty_at_most(key: str) -> None:
    choices = {"kinds": FICTION, "statuses": "done"}
    with pytest.raises(rules.TooManyChoices) as refusal:
        make_filled({key: [choices.get(key, _tag())] * 51})
    assert refusal.value.public_message == "Mỗi điều kiện chọn được tối đa 50 mục."
    assert make_filled({key: [choices.get(key, _tag())] * 50}).rule is not None


def test_fifty_wanted_and_fifty_unwanted_tags_can_be_asked_for() -> None:
    tags = [str(_new_tag(f"Tag {number}").pk) for number in range(100)]
    row = make_filled({"tags": tags[:50], "without_tags": tags[50:]})
    assert selectors.list_items(row.pk, mode=PUBLIC) == []


def test_a_tag_cannot_be_both_wanted_and_unwanted() -> None:
    with pytest.raises(rules.TagWantedAndUnwanted) as refusal:
        make_filled({"tags": [_tag()], "without_tags": [_tag().upper()]})
    assert refusal.value.public_message == "Một tag không thể vừa phải có vừa không được có."


@pytest.mark.parametrize("key", ["tags", "without_tags"])
def test_a_tag_this_mode_does_not_see_is_refused_like_a_missing_one(key: str) -> None:
    rule = {"favorite": True, key: [_nsfw_tag()]}
    with pytest.raises(rules.InvalidRule):
        services.create_collection(
            mode=PUBLIC, now=T0, names=[vault.NewName("Bộ", NameLanguage.VI)], rule=rule
        )
    row = make_filled({"favorite": True})
    with pytest.raises(rules.InvalidRule):
        services.update_collection(row.pk, mode=PUBLIC, now=T0, changes={"rule": rule})
    services.update_collection(row.pk, mode=PRIVATE, now=T0, changes={"rule": rule})


def test_the_pin_is_asked_for_before_the_rule_is_looked_at() -> None:
    with pytest.raises(vault.NsfwNeedsPin):
        services.create_collection(mode=PUBLIC, now=T0, names=[], nsfw=True, rule={"x": 1})


# --- changes ----------------------------------------------------------------------------


def test_a_new_rule_replaces_the_whole_old_one() -> None:
    row = make_filled({"kinds": [FICTION], "rating_from": 8})
    changed = services.update_collection(
        row.pk, mode=PUBLIC, now=T0, changes={"rule": {"favorite": True}}
    )
    assert changed.rule == {**NO_RULE, "favorite": True}
    assert changed.rev != row.rev
    assert SyncChange.objects.filter(entity_id=row.pk, rev=changed.rev).count() == 1


def test_the_same_rule_again_writes_nothing() -> None:
    row = make_filled({"kinds": [FICTION, FILM], "favorite": True})
    before = SyncChange.objects.count()
    again = {"favorite": True, "kinds": [FILM, FICTION]}
    same = services.update_collection(
        row.pk, mode=PUBLIC, now=T0, changes={"rule": again, "description": ""}
    )
    assert (same.rev, SyncChange.objects.count()) == (row.rev, before)


def test_a_rule_and_a_description_are_one_write() -> None:
    row = make_filled({"favorite": True})
    before = SyncChange.objects.count()
    changed = services.update_collection(
        row.pk, mode=PUBLIC, now=T0,
        changes={"rule": {"rating_from": 9}, "description": "Mới"},
    )  # fmt: skip
    assert (changed.description, changed.rule) == ("Mới", {**NO_RULE, "rating_from": 9})
    assert SyncChange.objects.count() == before + 1


def test_the_way_of_filling_never_changes() -> None:
    by_hand, filled = make_collection(), make_filled({"favorite": True})
    before = SyncChange.objects.count()
    for row, rule in ((by_hand, {"favorite": True}), (filled, None)):
        with pytest.raises(services.FillingIsFixed) as refusal:
            services.update_collection(
                row.pk, mode=PRIVATE, now=T0, changes={"description": "Mới", "rule": rule}
            )
        assert refusal.value.public_message == FIXED
    assert services.update_collection(by_hand.pk, mode=PUBLIC, now=T0, changes={"rule": None})
    assert SyncChange.objects.count() == before
    assert set(Collection.objects.values_list("description", flat=True)) == {""}


def test_a_self_filling_collection_takes_no_item_and_no_order() -> None:
    row, story = make_filled({"kinds": [FILM]}), make_fiction()
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    for entry_id in (story.pk, hidden.pk, new_id()):  # a hidden one is not told apart
        with pytest.raises(services.FillsItself) as refusal:
            services.add_item(row.pk, mode=PUBLIC, entry_id=entry_id)
        assert refusal.value.public_message == FILLS_ITSELF
    with pytest.raises(services.FillsItself):
        services.reorder_items(row.pk, mode=PUBLIC, item_ids=[])


# --- a rule that no longer works --------------------------------------------------------


@pytest.mark.parametrize(
    "stored",
    [
        {},
        [],
        "x",
        0,
        NO_RULE,
        {"kinds": [FICTION]},
        {**NO_RULE, "kinds": [FICTION], "country": "VN"},
        {**NO_RULE, "kinds": ["book.book"]},
        {**NO_RULE, "favorite": True, "statuses": ["finished"]},
        {**NO_RULE, "favorite": True, "order": "year"},
        {**NO_RULE, "favorite": True, "tags": ["x"]},
        {**NO_RULE, "rating_from": 11},
    ],
)
def test_a_rule_a_newer_app_wrote_shows_an_empty_list(stored: Any) -> None:
    story = make_fiction()
    vault.set_favorite(story.pk, mode=PUBLIC, favorite=True, now=T0)
    pk = make_filled({"favorite": True}).pk
    Collection.objects.filter(pk=pk).update(rule=stored)
    row = selectors.get_collection(pk, mode=PUBLIC)
    assert selectors.rule_problem(row, mode=PUBLIC) == UNREADABLE
    assert selectors.list_items(pk, mode=PUBLIC) == []
    assert selectors.count_items(row, mode=PUBLIC) == 0
    assert selectors.collections_holding(story.pk, mode=PUBLIC) == []
    assert selectors.rule_text(stored, mode=PUBLIC) == UNREADABLE
    # Chosen again, it works again.
    services.update_collection(pk, mode=PUBLIC, now=T0, changes={"rule": {"favorite": True}})
    assert len(selectors.list_items(pk, mode=PUBLIC)) == 1


@pytest.mark.parametrize("key", ["tags", "without_tags"])
def test_a_deleted_tag_empties_the_list_and_never_widens_it(key: str) -> None:
    tag, story = _new_tag("Buồn"), make_fiction()
    if key == "tags":
        vault.tag_entry(story.pk, tag.pk, mode=PUBLIC, now=T0)
    row = make_filled({"kinds": [FICTION], key: [str(tag.pk)]})
    assert selectors.rule_problem(row, mode=PUBLIC) is None
    assert selectors.count_items(row, mode=PUBLIC) == 1
    vault.delete_tag(tag.pk, mode=PRIVATE)
    for mode in (PUBLIC, PRIVATE):
        assert selectors.list_items(row.pk, mode=mode) == []
        assert selectors.count_items(row, mode=mode) == 0
        assert selectors.collections_holding(story.pk, mode=mode) == []
        assert selectors.rule_problem(row, mode=mode) == TAG_NOT_SEEN


@pytest.mark.parametrize("key", ["tags", "without_tags"])
def test_a_tag_on_nsfw_entries_only_empties_the_list_without_the_pin(key: str) -> None:
    make_fiction()
    row = make_filled({"kinds": [FICTION], key: [_nsfw_tag()]})
    assert selectors.list_items(row.pk, mode=PUBLIC) == []
    assert selectors.count_items(row, mode=PUBLIC) == 0
    assert selectors.rule_problem(row, mode=PUBLIC) == TAG_NOT_SEEN
    assert selectors.rule_problem(row, mode=PRIVATE) is None
    assert selectors.count_items(row, mode=PRIVATE) == (0 if key == "tags" else 1)


@pytest.mark.parametrize("key", ["tags", "without_tags"])
def test_saving_the_description_keeps_a_rule_with_a_tag_not_seen(key: str) -> None:
    row = make_filled({"kinds": [FICTION], key: [_nsfw_tag()]})
    changed = services.update_collection(
        row.pk, mode=PUBLIC, now=T0, changes={"description": "Mới"}
    )
    assert (changed.description, changed.rule) == ("Mới", row.rule)


def test_a_collection_by_hand_has_no_problem() -> None:
    assert selectors.rule_problem(make_collection(), mode=PUBLIC) is None


# --- in words ---------------------------------------------------------------------------


def test_the_whole_rule_in_words() -> None:
    row = make_filled(
        {"kinds": [FILM, FICTION], "tags": [_tag("HE")],
         "without_tags": [str(_new_tag("Buồn").pk)], "rating_from": 8, "favorite": True,
         "statuses": ["done"], "order": "rating"}
    )  # fmt: skip
    assert selectors.rule_text(row.rule, mode=PUBLIC) == (
        "Truyện, Phim · HE · không có: Buồn · từ 8 điểm · ★ · Đã đọc/xem · xếp theo Điểm cao trước"
    )


@pytest.mark.parametrize(
    ("rule", "words"),
    [
        ({"favorite": True}, "★"),
        ({"favorite": True, "order": "newest"}, "★ · xếp theo Mới thêm trước"),
        ({"statuses": ["visited", "dropped", "planned"]}, "Muốn đọc/xem, Bỏ dở, Đã đến"),
    ],
)
def test_the_usual_order_is_not_said(rule: dict[str, Any], words: str) -> None:
    assert selectors.rule_text(make_filled(rule).rule, mode=PUBLIC) == words


def test_a_tag_not_seen_here_has_no_name() -> None:
    hidden = _nsfw_tag()
    row = make_filled({"tags": [hidden, _tag("HE")]})
    assert selectors.rule_text(row.rule, mode=PUBLIC) == "HE, (một tag không thấy)"
    assert selectors.rule_text(row.rule, mode=PRIVATE) == "HE, Tag CANARY-PRIVATE"


def test_a_collection_by_hand_has_no_words() -> None:
    assert selectors.rule_text(None, mode=PUBLIC) == ""
