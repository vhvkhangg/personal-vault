"""Dedup check (docs/modules/vault.md → Slice 4)."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from apps.vault import services
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE, PRIVATE_SIMILAR_MESSAGE, find_duplicates
from apps.vault.tests.factories import CONDITIONAL_KIND, PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.privacy import PrivacyMode

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def named(text: str, *, kind: str = PUBLIC_KIND, language: NameLanguage = NameLanguage.VI) -> UUID:
    entry = make_entry(kind=kind)
    services.add_name(entry.pk, mode=PRIVATE, text=text, language=language, primary=False, now=T0)
    return entry.pk


def exact_ids(text: str, *, mode: PrivacyMode = PRIVATE, kind: str | None = None) -> set[UUID]:
    return {m.entry_id for m in find_duplicates(text, mode=mode, kind=kind).exact}


def similar_ids(text: str, *, mode: PrivacyMode = PRIVATE, kind: str | None = None) -> set[UUID]:
    return {m.entry_id for m in find_duplicates(text, mode=mode, kind=kind).similar}


@pytest.mark.django_db
def test_exact_match_ignores_case_punctuation_and_spacing() -> None:
    entry_id = named("Đấu Phá Thương Khung")
    assert exact_ids("đấu phá, THƯƠNG khung!") == {entry_id}
    assert similar_ids("đấu phá, THƯƠNG khung!") == set()  # exact ones are not repeated


@pytest.mark.django_db
def test_similar_vietnamese_and_english_names_share_words() -> None:
    viet = named("Đấu Phá Thương Khung")
    english = named("Battle Through the Heavens", language=NameLanguage.EN)
    named("Ma Đạo Tổ Sư")
    assert similar_ids("Thương Khung") == {viet}
    assert similar_ids("Through the Heavens") == {english}


@pytest.mark.django_db
def test_diacritics_matter() -> None:
    named("Ma Đạo Tổ Sư")
    assert exact_ids("Ma Dao To Su") == set()


@pytest.mark.django_db
def test_chinese_names_match_by_substring_both_ways() -> None:
    entry_id = named("斗罗大陆", language=NameLanguage.ZH)
    assert exact_ids("《斗罗大陆》") == {entry_id}
    assert similar_ids("斗罗") == {entry_id}  # 2 characters: substring
    assert similar_ids("罗大陆") == {entry_id}  # 3+ characters: trigram
    assert similar_ids("斗罗大陆2") == {entry_id}  # the name is inside the query


@pytest.mark.django_db
def test_korean_names_match_by_substring() -> None:
    entry_id = named("나 혼자만 레벨업", language=NameLanguage.KO)
    assert similar_ids("레벨업") == {entry_id}


@pytest.mark.django_db
def test_at_most_five_similar_names() -> None:
    for i in range(8):
        named(f"Tiên hiệp số {i}")
    assert len(similar_ids("tiên hiệp")) == 5


@pytest.mark.django_db
def test_kind_limits_the_scope() -> None:
    same = named("Tên chung", kind=PUBLIC_KIND)
    other = named("Tên chung", kind=CONDITIONAL_KIND)
    assert exact_ids("Tên chung", kind=PUBLIC_KIND) == {same}
    assert exact_ids("Tên chung") == {same, other}


@pytest.mark.django_db
def test_public_mode_only_says_a_private_entry_has_the_name() -> None:
    named("Bí mật riêng", kind=PRIVATE_KIND)
    result = find_duplicates("Bí mật riêng", mode=PUBLIC, kind=None)
    assert result.exact == []
    assert result.similar == []
    assert result.private_exact is True
    assert result.message == PRIVATE_EXACT_MESSAGE == "Đã có trong mục riêng tư"


@pytest.mark.django_db
def test_public_mode_similar_private_name() -> None:
    named("Bí mật riêng tư", kind=PRIVATE_KIND)
    result = find_duplicates("bí mật", mode=PUBLIC, kind=None)
    assert result.similar == []
    assert result.private_similar is True
    assert result.message == PRIVATE_SIMILAR_MESSAGE == "Có thể trùng với một mục riêng tư"


@pytest.mark.django_db
def test_visible_match_wins_over_the_private_flag() -> None:
    shown = named("Tên chung", kind=PUBLIC_KIND)
    named("Tên chung", kind=PRIVATE_KIND)
    result = find_duplicates("Tên chung", mode=PUBLIC, kind=None)
    assert {m.entry_id for m in result.exact} == {shown}
    assert result.private_exact is False
    assert result.message is None


@pytest.mark.django_db
def test_private_mode_sees_private_matches_directly() -> None:
    hidden = named("Bí mật riêng", kind=PRIVATE_KIND)
    result = find_duplicates("Bí mật riêng", mode=PRIVATE, kind=None)
    assert {m.entry_id for m in result.exact} == {hidden}
    assert result.private_exact is False


@pytest.mark.django_db
def test_deleted_entries_are_never_returned() -> None:
    entry_id = named("Đã xóa")
    Entry.objects.filter(pk=entry_id).delete()
    assert exact_ids("Đã xóa") == set()
    assert similar_ids("xóa") == set()


@pytest.mark.django_db
def test_removed_names_stop_matching() -> None:
    entry = make_entry()
    name = services.add_name(
        entry.pk, mode=PRIVATE, text="Tạm thời", language=NameLanguage.VI, primary=False, now=T0
    )
    services.remove_name(name.pk, mode=PRIVATE, now=T0)
    assert exact_ids("Tạm thời") == set()
    assert similar_ids("tạm") == set()


@pytest.mark.django_db
def test_empty_or_punctuation_only_query_matches_nothing() -> None:
    named("Bất kỳ")
    result = find_duplicates(" !!! ", mode=PRIVATE, kind=None)
    assert result.exact == []
    assert result.similar == []
    assert result.message is None
