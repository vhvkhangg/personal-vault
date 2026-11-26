"""Dedup check (docs/modules/vault.md → Slice 4)."""

from contextlib import suppress
from datetime import UTC, datetime
from uuid import UUID

import pytest
from django.db import connection
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import selectors, services
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import (
    PRIVATE_EXACT_MESSAGE,
    PRIVATE_SIMILAR_MESSAGE,
    NameMatch,
    find_duplicates,
    visible,
)
from apps.vault.tests.factories import (
    CONDITIONAL_KIND,
    PRIVATE_KIND,
    PUBLIC_KIND,
    UNKNOWN_KIND,
    make_entry,
)
from shared.privacy import PrivacyMode

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def named(
    text: str, *, kind: str = PUBLIC_KIND, language: NameLanguage = NameLanguage.VI,
    nsfw: bool = False,
) -> UUID:  # fmt: skip
    entry = make_entry(kind=kind, nsfw=nsfw)
    services.add_name(entry.pk, mode=PRIVATE, text=text, language=language, primary=False, now=T0)
    if kind != PUBLIC_KIND or nsfw:  # every PRIVATE test record carries the canary
        services.add_name(
            entry.pk, mode=PRIVATE, text="CANARY-PRIVATE", language=NameLanguage.EN,
            primary=False, now=T0,
        )  # fmt: skip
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
    named("Bí mật riêng CANARY-PRIVATE", kind=PRIVATE_KIND)
    result = find_duplicates("Bí mật riêng CANARY-PRIVATE", mode=PUBLIC, kind=None)
    assert result.exact == []
    assert result.similar == []
    assert result.private_exact is True
    assert result.message == PRIVATE_EXACT_MESSAGE == "Đã có trong mục riêng tư"


@pytest.mark.django_db
def test_public_mode_similar_private_name() -> None:
    named("Bí mật riêng tư CANARY-PRIVATE", kind=PRIVATE_KIND)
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
    hidden = named("Bí mật riêng CANARY-PRIVATE", kind=PRIVATE_KIND)
    result = find_duplicates("Bí mật riêng CANARY-PRIVATE", mode=PRIVATE, kind=None)
    assert {m.entry_id for m in result.exact} == {hidden}
    assert result.private_exact is False


@pytest.mark.django_db
def test_deleting_an_entry_removes_its_names_from_the_index() -> None:
    entry_id = named("Đã xóa")
    assert index_rows() == 2  # one row in each FTS table
    Entry.objects.filter(pk=entry_id).delete()
    assert index_rows() == 0
    assert exact_ids("Đã xóa") == set()
    assert similar_ids("xóa") == set()


def index_rows() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT (SELECT count(*) FROM vault_name_words) + "
                       "(SELECT count(*) FROM vault_name_trigram)")  # fmt: skip
        return int(cursor.fetchone()[0])


@pytest.mark.django_db
def test_many_hidden_names_do_not_crowd_out_visible_ones() -> None:
    # The PUBLIC answer must not depend on how many PRIVATE names match.
    for i in range(250):
        named(f"Đại lục bí mật {i}", kind=PRIVATE_KIND)
    shown = named("Đại lục công khai", kind=PUBLIC_KIND)
    result = find_duplicates("đại lục", mode=PUBLIC, kind=None)
    assert [m.entry_id for m in result.similar] == [shown]
    assert result.private_similar is False


@pytest.mark.django_db
def test_private_flag_ignores_kind_scope() -> None:
    # A kind-scoped question must not reveal the kind of the hidden entry.
    named("Bí mật riêng CANARY-PRIVATE", kind=PRIVATE_KIND)
    for kind in (PUBLIC_KIND, PRIVATE_KIND, None):
        assert (
            find_duplicates("Bí mật riêng CANARY-PRIVATE", mode=PUBLIC, kind=kind).private_exact
            is True
        )


@pytest.mark.django_db
def test_removed_names_stop_matching() -> None:
    entry = make_entry()
    services.add_name(
        entry.pk, mode=PRIVATE, text="Tên giữ lại", language=NameLanguage.VI, primary=True, now=T0
    )  # an entry keeps at least one name
    name = services.add_name(
        entry.pk, mode=PRIVATE, text="Tạm thời", language=NameLanguage.VI, primary=False, now=T0
    )
    assert index_rows() == 4
    services.remove_name(name.pk, mode=PRIVATE, now=T0)
    assert index_rows() == 2
    assert exact_ids("Tạm thời") == set()
    assert similar_ids("tạm") == set()


@pytest.mark.django_db
def test_empty_or_punctuation_only_query_matches_nothing() -> None:
    named("Bất kỳ")
    result = find_duplicates(" !!! ", mode=PRIVATE, kind=None)
    assert result.exact == []
    assert result.similar == []
    assert result.message is None


# --- property: PUBLIC answers are what they would be if hidden entries did not exist ----

WORDS = ["đại", "lục", "tiên", "hiệp", "ma", "đạo", "斗罗", "大陆", "秘密"]
name_texts = st.lists(st.sampled_from(WORDS), min_size=1, max_size=3).map(" ".join)
entry_specs = st.lists(
    st.tuples(
        st.sampled_from([PUBLIC_KIND, PRIVATE_KIND, UNKNOWN_KIND]),
        st.lists(name_texts, min_size=1, max_size=2, unique=True),  # exact + similar
        st.booleans(),
    ),
    max_size=12,
)


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs, query=name_texts, scoped=st.booleans())
def test_public_answer_ignores_hidden_entries(
    specs: list[tuple[str, list[str], bool]], query: str, scoped: bool
) -> None:
    Entry.objects.all().delete()
    for kind, texts, nsfw in specs:
        entry_id = named(texts[0], kind=kind, nsfw=nsfw)
        for extra in texts[1:]:
            with suppress(services.DuplicateName):  # same name after normalisation
                services.add_name(
                    entry_id, mode=PRIVATE, text=extra, language=NameLanguage.VI,
                    primary=False, now=T0,
                )  # fmt: skip
    scope: str | None = PUBLIC_KIND if scoped else None
    public = find_duplicates(query, mode=PUBLIC, kind=scope)
    everything = find_duplicates(query, mode=PRIVATE, kind=None)
    # Every similar candidate, not only the top 5, for the flag oracle.
    everything_similar = all_similar(query)
    hidden = Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk"))
    hidden_ids = set(hidden.values_list("pk", flat=True))
    hidden.delete()
    without_hidden = find_duplicates(query, mode=PRIVATE, kind=scope)
    assert public.exact == without_hidden.exact
    assert public.similar == without_hidden.similar
    hidden_exact = {m.entry_id for m in everything.exact} & hidden_ids
    hidden_similar = {m.entry_id for m in everything_similar} & hidden_ids
    assert public.private_exact == (not public.exact and bool(hidden_exact))
    assert public.private_similar == (not public.similar and bool(hidden_similar - hidden_exact))


@pytest.mark.django_db
def test_an_entry_appears_once_and_not_again_after_an_exact_match() -> None:
    entry = make_entry()
    for text in ("Tiên hiệp một", "Tiên hiệp hai", "Tiên hiệp"):
        services.add_name(
            entry.pk, mode=PRIVATE, text=text, language=NameLanguage.VI, primary=False, now=T0
        )
    other = named("Tiên hiệp ba")
    result = find_duplicates("Tiên hiệp", mode=PRIVATE, kind=None)
    assert [m.entry_id for m in result.exact] == [entry.pk]
    assert [m.entry_id for m in result.similar] == [other]


def all_similar(query: str) -> list[NameMatch]:
    """Every entry with a similar name in PRIVATE mode, uncapped (test oracle)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(selectors, "MAX_SIMILAR", 10_000)
        return find_duplicates(query, mode=PRIVATE, kind=None).similar


@pytest.mark.django_db
def test_exact_matched_private_entry_does_not_also_count_as_similar() -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    for text in ("Tên riêng CANARY-PRIVATE", "Tên khác"):
        services.add_name(
            hidden.pk, mode=PRIVATE, text=text, language=NameLanguage.VI, primary=False, now=T0
        )
    result = find_duplicates("Tên riêng CANARY-PRIVATE", mode=PUBLIC, kind=None)
    assert result.private_exact is True
    assert result.private_similar is False
