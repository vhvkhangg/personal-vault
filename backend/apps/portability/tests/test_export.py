"""Building an export file: registry, modes and order (docs/modules/portability.md)."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.collection import services as collections
from apps.collection.tests.factories import leftover_item, make_collection
from apps.fiction.tests.factories import make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.knowledge.tests.factories import make_note
from apps.people import services as people
from apps.people.models import CreditRole, PersonRole
from apps.people.tests.factories import make_account, make_person
from apps.portability.exporters import EXPORTERS, Exporter, ExportRow, Registry, UnknownModule
from apps.portability.selectors import export_module
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import NotFoundError, visible
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
MAKERS: dict[str, Callable[..., Entry]] = {
    "fiction": make_fiction,
    "film": make_film,
    "people": make_person,
}  # one per exporter of a kind that can be NSFW (accounts need a handle each: below)
NOW = datetime(2026, 6, 1, 20, 5, tzinfo=UTC)  # 2026-06-02 03:05 in Vietnam


def no_rows(*, mode: PrivacyMode) -> list[ExportRow]:
    return []


def test_a_module_registers_one_exporter() -> None:
    registry = Registry()
    exporter = Exporter(module="demo", title="Thử", columns=("Tên",), rows=no_rows)
    registry.register(exporter)
    assert registry.get("demo") is exporter
    assert registry.all() == [exporter]
    registry.register(exporter)  # the same one again: ready() ran twice
    other = Exporter(module="demo", title="Khác", columns=("Tên",), rows=no_rows)
    with pytest.raises(ValueError, match="demo"):
        registry.register(other)
    with pytest.raises(UnknownModule):
        registry.get("other")
    assert issubclass(UnknownModule, NotFoundError)  # answers 404 like a missing entry


@pytest.mark.django_db
def test_an_unknown_module_is_not_found() -> None:
    with pytest.raises(UnknownModule):
        export_module("nothing", mode=PRIVATE, now=NOW, fetch_site=None)


@pytest.mark.django_db
def test_an_export_leaves_out_nsfw_and_trashed_entries_in_both_modes() -> None:
    make_fiction("Truyện thường")
    hidden = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    vault.add_name(
        hidden.pk, mode=PRIVATE, text="Bí danh CANARY", language=NameLanguage.EN,
        primary=False, now=NOW,
    )  # fmt: skip
    gone = make_fiction("Đã xóa")
    vault.trash_entry(gone.pk, mode=PRIVATE, now=NOW)
    for mode in (PUBLIC, PRIVATE):
        exported = export_module("fiction", mode=mode, now=NOW, fetch_site=None)
        assert exported.file_name == "fiction.md"
        assert "Truyện thường" in exported.text
        assert "CANARY" not in exported.text
        assert "Đã xóa" not in exported.text
        lines = exported.text.splitlines()
        assert lines[2] == "Xuất lúc 2026-06-02 03:05 (giờ Việt Nam) · 1 mục"  # not even a count
        assert "Riêng tư" not in exported.text


@pytest.mark.django_db
def test_no_export_with_the_pin_names_or_links_an_nsfw_entry() -> None:
    """Hidden ones as the rows themselves, and as the other end of what a normal row shows."""
    story = make_fiction("Truyện thường")
    hidden_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    movie = make_film("Phim thường")
    make_film("Phim CANARY-PRIVATE", nsfw=True)
    writer = make_person("Bạn cũ", role=PersonRole.ACQUAINTANCE)
    hidden_person = make_person("Người CANARY-PRIVATE", nsfw=True)
    for person in (writer, hidden_person):
        people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR)
    film.update_film(movie.pk, mode=PRIVATE, now=NOW, changes={"adapted_from": hidden_story.pk})
    make_account("Kênh thường", handle="thuong", person=hidden_person)
    make_account("Kênh CANARY-PRIVATE", handle="rieng", nsfw=True)
    shelf = make_collection("Kệ sách")
    hidden_shelf = make_collection("Kệ sách CANARY-PRIVATE", nsfw=True)
    collections.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    collections.add_item(hidden_shelf.pk, mode=PRIVATE, entry_id=hidden_story.pk)
    leftover_item(shelf, hidden_story, position=2)
    make_note("Ghi chú thường", body="Toàn bộ nội dung")

    files = {
        exporter.module: export_module(exporter.module, mode=PRIVATE, now=NOW, fetch_site=None).text
        for exporter in EXPORTERS.all()
    }
    everything = "\n".join(files.values())
    assert "CANARY" not in everything
    for hidden_id in (hidden_story.pk, hidden_person.pk):
        assert str(hidden_id) not in everything
    for name in ("Truyện thường", "Phim thường", "Bạn cũ", "Kênh thường", "Toàn bộ nội dung"):
        assert name in everything
    for module in ("fiction", "film", "people", "accounts", "collections", "notes"):
        assert " · 1 mục\n" in files[module], module
    assert files == {
        exporter.module: export_module(exporter.module, mode=PUBLIC, now=NOW, fetch_site=None).text
        for exporter in EXPORTERS.all()
    }


@pytest.mark.django_db
def test_rows_follow_the_vietnamese_alphabet() -> None:
    for name in ("Em", "Đức", "Dương", "anh"):
        make_fiction(name)
    exported = export_module("fiction", mode=PUBLIC, now=NOW, fetch_site=None)
    names = [line.split(" | ")[0].lstrip("| ") for line in exported.text.splitlines()[6:]]
    assert names == ["anh", "Dương", "Đức", "Em"]


# --- property: the export is the same as if the NSFW entries did not exist --------------


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(marks=st.lists(st.booleans(), max_size=6), module=st.sampled_from(sorted(MAKERS)))
def test_an_export_equals_the_export_without_hidden_entries(marks: list[bool], module: str) -> None:
    Entry.objects.all().delete()
    for number, nsfw in enumerate(marks):
        name = f"Truyện {number} CANARY-PRIVATE" if nsfw else f"Truyện {number}"
        MAKERS[module](name, nsfw=nsfw)

    def exported() -> str:
        return export_module(module, mode=PRIVATE, now=NOW, fetch_site=None).text

    before = exported()
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    assert before == exported()
    assert "CANARY" not in before
