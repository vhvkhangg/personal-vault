"""The search index follows every write (docs/modules/vault.md → Slice 7 → Index)."""

from io import StringIO

import pytest
from django.core.management import call_command

from apps.vault import services
from apps.vault.indexing import rebuild_index
from apps.vault.models import Entry, Tag
from apps.vault.tests.factories import PUBLIC_KIND, make_entry
from apps.vault.tests.search_helpers import (
    T0,
    all_index_rows,
    index_rows,
    named,
    registered_source,
)
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE


@pytest.mark.django_db
def test_names_are_indexed_when_added_and_dropped_when_removed() -> None:
    entry = named("Đấu Phá Thương Khung", "斗破苍穹")
    assert index_rows(entry.pk) == [("đấu phá thương khung 斗破苍穹", "")]
    alias = entry.names.get(text="斗破苍穹")
    services.remove_name(alias.pk, mode=PRIVATE, now=T0)
    assert index_rows(entry.pk) == [("đấu phá thương khung", "")]


@pytest.mark.django_db
def test_tag_names_are_indexed_and_follow_tagging() -> None:
    entry = named("Truyện thử")
    he = Tag.objects.get(name="HE")
    services.tag_entry(entry.pk, he.pk, mode=PRIVATE, now=T0)
    assert index_rows(entry.pk) == [("truyện thử", "he")]
    services.untag_entry(entry.pk, he.pk, mode=PRIVATE, now=T0)
    assert index_rows(entry.pk) == [("truyện thử", "")]


@pytest.mark.django_db
def test_renaming_a_tag_reindexes_without_stamping() -> None:
    entry = named("Truyện thử")
    tag = services.create_tag(
        services.create_group(mode=PRIVATE, name="Nhóm thử").pk, mode=PRIVATE, name="Sủng"
    )
    services.tag_entry(entry.pk, tag.pk, mode=PRIVATE, now=T0)
    rev = Entry.objects.get(pk=entry.pk).rev
    services.rename_tag(tag.pk, mode=PRIVATE, name="Ngược")
    assert index_rows(entry.pk) == [("truyện thử", "ngược")]
    assert Entry.objects.get(pk=entry.pk).rev == rev  # the entry itself did not change


@pytest.mark.django_db
def test_deleting_a_tag_drops_its_text() -> None:
    entry = named("Truyện thử")
    tag = services.create_tag(
        services.create_group(mode=PRIVATE, name="Nhóm thử").pk, mode=PRIVATE, name="Sủng"
    )
    services.tag_entry(entry.pk, tag.pk, mode=PRIVATE, now=T0)
    services.delete_tag(tag.pk, mode=PRIVATE, now=T0)
    assert index_rows(entry.pk) == [("truyện thử", "")]


@pytest.mark.django_db
def test_purge_drops_the_rows_and_trash_keeps_them() -> None:
    entry = named("Truyện thử")
    services.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    assert index_rows(entry.pk) != []  # kept for restore; search filters trashed entries
    services.purge_entry(entry.pk, mode=PRIVATE)
    assert all_index_rows() == []


@pytest.mark.django_db
def test_rebuild_gives_the_same_rows_as_incremental_indexing() -> None:
    first = named("Truyện một", "别名")
    named("Truyện hai")
    services.tag_entry(first.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)
    incremental = all_index_rows()
    rebuild_index()
    assert all_index_rows() == incremental
    output = StringIO()
    call_command("rebuild_search_index", stdout=output)
    assert output.getvalue() == "Đã dựng lại chỉ mục tìm kiếm.\n"
    assert all_index_rows() == incremental


@pytest.mark.django_db
def test_a_module_source_adds_its_text() -> None:
    def summary(entry: Entry) -> list[str]:
        return ["Tóm tắt riêng"]

    with registered_source(PUBLIC_KIND, summary):
        entry = named("Truyện thử")
        assert index_rows(entry.pk) == [("truyện thử", "tóm tắt riêng")]
        other = named("Phim thử", kind="canarytest.canarynote")
        assert index_rows(other.pk) == [("phim thử", "")]  # sources are per kind


@pytest.mark.django_db
def test_an_entry_without_names_has_an_empty_document() -> None:
    entry = make_entry()
    services.set_rating(entry.pk, mode=PRIVATE, rating=5, now=T0)
    assert index_rows(entry.pk) == [("", "")]
