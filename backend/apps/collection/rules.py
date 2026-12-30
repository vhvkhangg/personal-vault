"""The conditions of a collection that fills itself (docs/modules/small-gaps.md → 3. Collections):
the shape of `Collection.rule` and what makes one valid, but for the tags, which depend on the
privacy mode (`services.clean_rule`, `selectors.rule_problem`)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from collections.abc import Collection as Values
from dataclasses import dataclass, replace
from uuid import UUID

from django.db.models import TextChoices

from apps.collection.models import Collection
from apps.vault import selectors as vault
from apps.vault.models import RATING_MAX, RATING_MESSAGE, RATING_MIN
from shared.text import vietnamese_sort_key

CHOICES_MAX = 50  # of one list
RULE_UNREADABLE = "Không đọc được điều kiện của bộ này. Sửa điều kiện để chọn lại."
TAG_NOT_SEEN = "(một tag không thấy)"
OLD_RULE_TAG_LOST = (  # taken back with the tag, for without it the list would be wider
    "Điều kiện cũ cần một tag đã mất: lấy lại thì bộ này trống cho tới khi bạn sửa điều kiện."
)


class RuleOrder(TextChoices):
    NAME = "name", "Tên"
    RATING = "rating", "Điểm cao trước"
    NEWEST = "newest", "Mới thêm trước"


class InvalidRule(vault.VaultError):
    """An unknown key, kind, status, order or tag, or a value of the wrong type."""

    public_message = "Điều kiện không hợp lệ. Hãy tải lại trang rồi chọn lại."


class NoCondition(vault.VaultError):
    public_message = "Chọn ít nhất một điều kiện."


class TooManyChoices(vault.VaultError):
    public_message = "Mỗi điều kiện chọn được tối đa 50 mục."


class InvalidRuleRating(vault.VaultError):
    public_message = RATING_MESSAGE


class TagWantedAndUnwanted(vault.VaultError):
    public_message = "Một tag không thể vừa phải có vừa không được có."


@dataclass(frozen=True)
class Rule:
    """Its lists are sorted and without doubles, so one choice has one form."""

    kinds: tuple[str, ...] = ()
    tags: tuple[UUID, ...] = ()
    without_tags: tuple[UUID, ...] = ()
    rating_from: int | None = None
    favorite: bool = False
    statuses: tuple[str, ...] = ()
    order: RuleOrder = RuleOrder.NAME

    @property
    def every_tag(self) -> tuple[UUID, ...]:
        return self.tags + self.without_tags

    def to_json(self) -> dict[str, object]:
        return {
            "kinds": list(self.kinds),
            "tags": [str(tag) for tag in self.tags],
            "without_tags": [str(tag) for tag in self.without_tags],
            "rating_from": self.rating_from,
            "favorite": self.favorite,
            "statuses": list(self.statuses),
            "order": self.order.value,
        }

    @classmethod
    def from_json(cls, value: object) -> Rule:
        """Raises one of the errors above. A key this app does not know is refused too: to pass
        over a condition of a newer app would show more than was asked."""
        if not isinstance(value, dict) or value.keys() != cls().to_json().keys():
            raise InvalidRule
        rule = cls(
            kinds=_known(value["kinds"], rule_kinds()),
            tags=_tags(value["tags"]),
            without_tags=_tags(value["without_tags"]),
            rating_from=_rating(value["rating_from"]),
            favorite=_favorite(value["favorite"]),
            statuses=_known(value["statuses"], vault.entry_status_choices()),
            order=_order(value["order"]),
        )
        if set(rule.tags) & set(rule.without_tags):
            raise TagWantedAndUnwanted
        if replace(rule, order=RuleOrder.NAME) == cls():
            raise NoCondition
        return rule


def readable(stored: object) -> Rule | None:
    """The stored rule, or None for one a newer app wrote that this one cannot read."""
    try:
        return Rule.from_json(stored)
    except vault.VaultError:
        return None


def named_records(stored: object, /) -> dict[str, set[UUID]]:
    """The records a stored rule names, by kind; none for one that cannot be read."""
    rule = readable(stored)
    return {} if rule is None else {vault.TAG_ENTITY: set(rule.every_tag)}


def rule_in_words(stored: object, /, *, name_of: Callable[[str, UUID], str]) -> str:
    """A stored rule in words, "" for none; `name_of` a kind and an id names its tags. One that
    reads `TAG_NOT_SEEN` comes after those with a name."""
    if stored is None:
        return ""
    rule = readable(stored)
    if rule is None:
        return RULE_UNREADABLE

    def tags(ids: Iterable[UUID]) -> str:
        names = [name_of(vault.TAG_ENTITY, pk) for pk in ids]
        names.sort(key=lambda name: (name == TAG_NOT_SEEN, vietnamese_sort_key(name)))
        return ", ".join(names)

    statuses = vault.entry_status_choices().items()
    parts = (
        ", ".join(vault.kind_label(kind) for kind in rule.kinds),
        tags(rule.tags),
        f"không có: {tags(rule.without_tags)}" if rule.without_tags else "",
        "" if rule.rating_from is None else f"từ {rule.rating_from} điểm",
        "★" if rule.favorite else "",
        ", ".join(label for value, label in statuses if value in rule.statuses),
        "" if rule.order is RuleOrder.NAME else f"xếp theo {rule.order.label}",
    )
    return " · ".join(part for part in parts if part)


def rule_kinds() -> list[str]:
    """What a collection can hold: any kind but collections."""
    return [kind for kind in vault.entry_kinds() if kind != Collection.entry_kind()]


def _texts(value: object) -> set[str]:
    if not isinstance(value, list) or not all(isinstance(text, str) for text in value):
        raise InvalidRule
    if len(value) > CHOICES_MAX:
        raise TooManyChoices
    return set(value)


def _known(value: object, known: Values[str]) -> tuple[str, ...]:
    texts = _texts(value)
    if not texts <= set(known):
        raise InvalidRule
    return tuple(sorted(texts))


def _tags(value: object) -> tuple[UUID, ...]:
    try:
        return tuple(sorted({UUID(text) for text in _texts(value)}))
    except ValueError:
        raise InvalidRule from None


def _rating(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not RATING_MIN <= value <= RATING_MAX:  # True is an int too
        raise InvalidRuleRating
    return value


def _favorite(value: object) -> bool:
    if not isinstance(value, bool):
        raise InvalidRule
    return value


def _order(value: object) -> RuleOrder:
    if not isinstance(value, str) or value not in RuleOrder.values:
        raise InvalidRule
    return RuleOrder(value)
