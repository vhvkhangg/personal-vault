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
from apps.portability.selectors import export_module, list_exports
from apps.vault import services as vault
from apps.vault.kinds import REGISTRY
from apps.vault.models import Entry, NameLanguage, RunStatus, Tag
from apps.vault.selectors import NotFoundError, visible
from apps.vault.services import RunData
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
    vault.add_run(
        hidden_story.pk,
        mode=PRIVATE,
        now=NOW,
        run=RunData(RunStatus.DONE, ended_on="2020", note="Lần đọc CANARY-PRIVATE"),
    )
    movie = make_film("Phim thường")
    hidden_film = make_film("Phim CANARY-PRIVATE", nsfw=True)
    vault.add_run(
        hidden_film.pk,
        mode=PRIVATE,
        now=NOW,
        run=RunData(RunStatus.DONE, ended_on="2021", note="Lần xem CANARY-PRIVATE"),
    )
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


def section_file(module: str) -> str:
    return export_module(module, mode=PRIVATE, only_nsfw=True, now=NOW, fetch_site=None).text


def test_the_section_exports_the_kinds_that_can_be_nsfw() -> None:
    offered = {e.module for e in list_exports(mode=PRIVATE, only_nsfw=True)}
    assert offered == {"fiction", "film", "people", "accounts", "collections"}
    markable = {kind for kind, may in REGISTRY.items() if may and not kind.startswith("canarytest")}
    assert len(offered) == len(markable)  # one exporter each
    assert len(list_exports(mode=PRIVATE)) > len(offered)


@pytest.mark.django_db
def test_a_section_file_holds_only_nsfw_rows_and_names_both_kinds() -> None:
    author, hidden_author = make_person("Tác giả thường"), make_person("Ẩn CANARY", nsfw=True)
    make_fiction("Truyện thường")
    source = make_fiction("Truyện gốc thường")
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    vault.add_run(
        story.pk,
        mode=PRIVATE,
        now=NOW,
        run=RunData(RunStatus.DONE, ended_on="2020", note="Ghi chú riêng CANARY"),
    )
    for person in (author, hidden_author):
        people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR)
    vault.tag_entry(story.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=NOW)
    movie = make_film("Phim CANARY-PRIVATE", nsfw=True)
    film.update_film(movie.pk, mode=PRIVATE, now=NOW, changes={"adapted_from": source.pk})
    make_account("Kênh CANARY-PRIVATE", handle="rieng", nsfw=True, person=author)
    make_account("Kênh thường", handle="thuong", person=hidden_author)
    shelf = make_collection("Kệ CANARY-PRIVATE", nsfw=True)
    collections.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    gone = make_fiction("Đã xóa CANARY", nsfw=True)
    vault.trash_entry(gone.pk, mode=PRIVATE, now=NOW)

    files = {module: section_file(module) for module in (*MAKERS, "accounts", "collections")}
    for module, text in files.items():
        assert " · 1 mục\n" in text, module
        assert "Đã xóa" not in text
    assert files["fiction"].splitlines()[0] == "# Truyện (NSFW)"
    for named in (
        "Truyện CANARY-PRIVATE",
        "Tác giả thường",
        "Ẩn CANARY",
        "HE",
        "Ghi chú riêng CANARY",
    ):
        assert named in files["fiction"]
    assert "Truyện thường" not in files["fiction"]
    assert "Truyện gốc thường" in files["film"]
    assert "Tác giả thường" in files["accounts"]
    assert "Kênh thường" not in files["accounts"]
    assert "1. Truyện CANARY-PRIVATE (Truyện)" in files["collections"]


@pytest.mark.django_db
def test_a_section_file_without_the_pin_has_no_row() -> None:
    make_fiction("Truyện thường")
    make_fiction("CANARY-PRIVATE", nsfw=True)
    text = export_module("fiction", mode=PUBLIC, only_nsfw=True, now=NOW, fetch_site=None).text
    assert " · 0 mục\n" in text
    assert "CANARY" not in text


@pytest.mark.django_db
def test_an_export_logs_the_module_alone(caplog: pytest.LogCaptureFixture) -> None:
    make_fiction("CANARY-PRIVATE", nsfw=True)
    caplog.set_level("INFO")
    section_file("fiction")
    assert [r.getMessage() for r in caplog.records if "export" in r.getMessage()] == [
        "export module=fiction"
    ]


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
