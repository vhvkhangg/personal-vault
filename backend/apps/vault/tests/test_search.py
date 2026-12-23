"""Matching, ranking, filters and caps (docs/modules/vault.md → Slice 7)."""

from datetime import timedelta
from uuid import UUID

import pytest

from apps.vault import services
from apps.vault.models import Tag
from apps.vault.selectors import (
    GLOBAL_SEARCH_MAX,
    MODULE_SEARCH_MAX,
    search_global,
    search_module,
)
from apps.vault.tests.factories import MARKABLE_KIND
from apps.vault.tests.search_helpers import OTHER_MODULE_KIND, T0, named
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE


def found(text: str, *, module: str = "test", tag_ids: list[UUID] | None = None) -> list[UUID]:
    page = search_module(text, mode=PRIVATE, module=module, tag_ids=tag_ids or [], limit=100)
    return [entry.pk for entry in page.items]


@pytest.mark.django_db
def test_every_word_must_match() -> None:
    entry = named("Đấu Phá Thương Khung")
    assert found("thương khung") == [entry.pk]
    assert found("thương biển") == []


@pytest.mark.django_db
def test_the_last_word_may_be_unfinished() -> None:
    entry = named("Đấu Phá Thương Khung")
    assert found("đấu ph") == [entry.pk]
    assert found("đ ph") == []  # only the last word is a prefix


@pytest.mark.django_db
def test_diacritics_matter() -> None:
    named("Đấu Phá Thương Khung")
    assert found("dau pha") == []


@pytest.mark.django_db
def test_chinese_matches_by_substring() -> None:
    entry = named("斗破苍穹")
    assert found("斗破") == [entry.pk]  # shorter than a trigram
    assert found("破苍穹") == [entry.pk]
    assert found("苍穹斗") == []


@pytest.mark.django_db
def test_tag_names_are_searched() -> None:
    entry = named("Truyện thử")
    services.tag_entry(entry.pk, Tag.objects.get(name="Cổ Trang").pk, mode=PRIVATE, now=T0)
    assert found("cổ trang") == [entry.pk]


@pytest.mark.django_db
def test_ranking_exact_name_then_one_name_then_across_then_newest() -> None:
    across = named("Hoa", "Rơi", at=T0 + timedelta(days=3))  # words in two names
    one_name_old = named("Hoa rơi cửa phật", at=T0)
    one_name_new = named("Hoa rơi giữa trời", at=T0 + timedelta(days=1))
    exact = named("Hoa Rơi", at=T0 - timedelta(days=9))
    assert found("hoa rơi") == [exact.pk, one_name_new.pk, one_name_old.pk, across.pk]


@pytest.mark.django_db
def test_tag_filter_and_module_scope() -> None:
    tagged = named("Hoa rơi một")
    named("Hoa rơi hai")
    other_module = named("Hoa rơi ba", kind=OTHER_MODULE_KIND)
    he = Tag.objects.get(name="HE")
    services.tag_entry(tagged.pk, he.pk, mode=PRIVATE, now=T0)
    assert found("hoa rơi", tag_ids=[he.pk]) == [tagged.pk]
    assert found("hoa rơi", module="canarytest") == [other_module.pk]
    assert found("hoa rơi", module="nosuchmodule") == []


@pytest.mark.django_db
def test_empty_or_punctuation_only_query_finds_nothing() -> None:
    named("Hoa rơi")
    assert found("") == []
    assert found(" ?! ") == []
    assert search_global("…", mode=PRIVATE, tag_ids=[]).groups == []


@pytest.mark.django_db
def test_global_search_groups_by_module_in_order_of_best_result() -> None:
    other = named("Hoa Rơi", kind=OTHER_MODULE_KIND)  # exact name: best overall
    first = named("Hoa rơi một")
    result = search_global("hoa rơi", mode=PRIVATE, tag_ids=[])
    assert [(g.module, g.label, g.count) for g in result.groups] == [
        ("canarytest", "Canary test app", 1),
        ("test", "test", 1),
    ]
    assert [e.pk for g in result.groups for e in g.items] == [other.pk, first.pk]
    assert result.more is False


@pytest.mark.django_db
def test_global_search_keeps_the_best_50_across_groups() -> None:
    for number in range(GLOBAL_SEARCH_MAX + 1):
        named(f"Hoa rơi {number}", kind=MARKABLE_KIND if number % 2 else OTHER_MODULE_KIND)
    result = search_global("hoa rơi", mode=PRIVATE, tag_ids=[])
    assert sum(g.count for g in result.groups) == GLOBAL_SEARCH_MAX
    assert result.more is True


@pytest.mark.django_db
def test_module_search_pages_within_100() -> None:
    for number in range(MODULE_SEARCH_MAX + 1):
        named(f"Hoa rơi {number}", at=T0 + timedelta(minutes=number))
    first = search_module("hoa rơi", mode=PRIVATE, module="test", tag_ids=[], limit=20)
    last = search_module(
        "hoa rơi", mode=PRIVATE, module="test", tag_ids=[], limit=20, offset=MODULE_SEARCH_MAX - 5
    )
    assert (first.count, first.more, len(first.items)) == (MODULE_SEARCH_MAX, True, 20)
    assert len(last.items) == 5
    assert {e.pk for e in first.items}.isdisjoint({e.pk for e in last.items})
