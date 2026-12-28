"""Sync, conflicts, delete/purge orders, search on sync and 'Bản cũ' for chapters."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.assistant.models import Chunk
from apps.fiction import services as fiction
from apps.fiction.models import Chapter, Fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.sync import records, services
from apps.sync.models import Conflict, ConflictClosed, ConflictKind
from apps.sync.old_versions import State, differences, old_version
from apps.sync.services import SeenNow, Side
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import CHOSEN_AT, PRIVATE, PUBLIC, detail_of, picks, seen, settle
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange
from apps.vault.selectors import search_module
from shared.plain_json import encode

pytestmark = pytest.mark.django_db(transaction=True)
CHAPTER = "fiction.chapter"


@pytest.fixture
def machines(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> TwoMachines:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    return TwoMachines(settings.DATA_DIR)


def _found(text: str) -> list[object]:
    return [
        entry.pk
        for entry in search_module(text, mode=PUBLIC, module="fiction", tag_ids=[], limit=10).items
    ]


def _backup() -> services.OpenBackup:
    rows = {(entity, pk): record for entity, pk, record in records.every_record()}
    return services.OpenBackup(
        name="desktop-20261228-090000.bak.age",
        local_time=datetime(2026, 12, 28, 9, 0, 0),
        records={
            key: json.loads(json.dumps(record, default=encode)) for key, record in rows.items()
        },
    )


def test_chapter_travels_alone_updates_search_and_chunks_and_two_chapters_no_conflict(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ")
    c1 = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("1"), title="Mở đầu")
    c2 = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("2"), title="Lên đường")
    machines.sync_both()

    # On laptop: edit c1; story is NOT in the outgoing items.
    fiction.update_chapter(
        c1.pk,
        mode=PRIVATE,
        changes={"title": "Rừng trúc", "note": "Cảnh mưa", "summary": "Sương sớm"},
    )
    _, items = records.unsent_items()
    assert [(it["entity"], it["id"]) for it in items] == [(CHAPTER, str(c1.pk))]

    # On desktop: edit c2 -> no conflict on either machine.
    machines.on("desktop")
    fiction.update_chapter(c2.pk, mode=PRIVATE, changes={"title": "Bến đò"})
    machines.on("laptop")
    machines.sync_both()
    machines.sync_both()

    # On desktop (the RECEIVING machine for c1): search and chunks reflect the synced chapter.
    machines.on("desktop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert _found("rừng trúc") == [story.pk]
    assert _found("cảnh mưa") == [story.pk]
    assert _found("sương sớm") == [story.pk]
    chunk = Chunk.objects.filter(page_id=story.pk).order_by("order").first()
    assert chunk is not None
    assert "Chương 1 · Rừng trúc: Cảnh mưa" in chunk.body

    # On laptop (the RECEIVING machine for c2): c2's title is indexed too.
    machines.on("laptop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert _found("bến đò") == [story.pk]

    # Delete c1 on laptop -> on desktop (the RECEIVING machine), search and chunks drop it.
    fiction.remove_chapter(c1.pk, mode=PRIVATE)
    machines.sync_both()
    machines.on("desktop")
    assert not Chapter.objects.filter(pk=c1.pk).exists()
    assert _found("rừng trúc") == []
    assert _found("cảnh mưa") == []
    assert _found("sương sớm") == []
    chunk_after = Chunk.objects.filter(page_id=story.pk).order_by("order").first()
    assert chunk_after is not None
    assert "Rừng trúc" not in chunk_after.body
    assert "Cảnh mưa" not in chunk_after.body


def test_both_machines_edit_one_chapter_choices_per_field_and_decimals_without_zeros(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Truyện xung đột")
    chapter = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("15.50"), title="Ban đầu")
    machines.sync_both()

    fiction.update_chapter(
        chapter.pk, mode=PRIVATE, changes={"title": "Bản laptop", "note": "Ghi chú laptop"}
    )
    machines.on("desktop")
    fiction.update_chapter(chapter.pk, mode=PRIVATE, changes={"summary": "Tóm tắt desktop"})
    machines.on("laptop")
    machines.sync_both()

    # Conflict on desktop: pick title & mark/note from laptop, keep summary from desktop.
    machines.on("desktop")
    conflict = Conflict.objects.get(entity=CHAPTER, closed_at__isnull=True)
    detail = detail_of(conflict)
    by_field = {row.field: row for row in detail.rows}
    assert by_field["Số"].here == "15.5"
    assert by_field["Số"].there == "15.5"
    assert set(picks(conflict)) == {f"{CHAPTER}.title", f"{CHAPTER}.marked", f"{CHAPTER}.summary"}

    settle(conflict, f"{CHAPTER}.title", f"{CHAPTER}.marked")
    chapter.refresh_from_db()
    assert (chapter.title, chapter.marked, chapter.note, chapter.summary) == (
        "Bản laptop",
        True,
        "Ghi chú laptop",
        "Tóm tắt desktop",
    )
    machines.sync_both()
    machines.on("laptop")
    chapter.refresh_from_db()
    assert (chapter.title, chapter.marked, chapter.note, chapter.summary) == (
        "Bản laptop",
        True,
        "Ghi chú laptop",
        "Tóm tắt desktop",
    )


def test_same_chapter_added_on_both_machines_clashes_then_applies_once_one_deleted(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Truyện trùng chương")
    machines.sync_both()

    c_laptop = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("5"), title="Bản laptop")
    machines.on("desktop")
    c_desktop = fiction.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("5"), title="Bản desktop"
    )
    machines.on("laptop")
    machines.sync_both()

    machines.on("desktop")
    clash = Conflict.objects.get(entity=CHAPTER, entity_id=c_laptop.pk, closed_at__isnull=True)
    assert clash.kind == ConflictKind.CLASH

    # Delete desktop's chapter and retry/sync -> laptop's chapter applies automatically.
    fiction.remove_chapter(c_desktop.pk, mode=PRIVATE)
    machines.sync_both()
    machines.on("desktop")
    clash.refresh_from_db()
    assert clash.closed_at is not None
    assert clash.closed_how == ConflictClosed.APPLIED_AFTER_CLASH
    assert list(Chapter.objects.filter(story=story).values_list("pk", "title")) == [
        (c_laptop.pk, "Bản laptop")
    ]


@pytest.mark.parametrize("arrival", ["purge_first", "edit_first"])
@pytest.mark.parametrize("edit_target", ["story", "chapter"])
@pytest.mark.parametrize("choice", [Side.HERE, Side.THERE])
def test_story_purged_there_while_story_or_chapter_edited_here(
    machines: TwoMachines, arrival: str, edit_target: str, choice: Side
) -> None:
    story = make_fiction("Truyện bị xóa hẳn")
    chapter = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("1"), title="Chương gốc")
    machines.sync_both()

    # Desktop purges the story (taking its chapter); laptop edits the story or its chapter.
    machines.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert not Chapter.objects.filter(pk=chapter.pk).exists()

    machines.on("laptop")
    if edit_target == "story":
        edited_story = fiction.update_fiction(
            story.pk, mode=PRIVATE, now=T0, changes={"review": "Sửa ở laptop"}
        )
        edited_entity, edited_id, edited_rev = ENTRY_ENTITY, story.pk, edited_story.rev
    else:
        edited_ch = fiction.update_chapter(
            chapter.pk, mode=PRIVATE, changes={"title": "Chương sửa ở laptop"}
        )
        edited_entity, edited_id, edited_rev = CHAPTER, chapter.pk, edited_ch.rev

    if arrival == "purge_first":
        machines.on("desktop")
        services.push(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
    else:
        machines.on("laptop")
        services.push(now=NOW)
        machines.on("desktop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
        held = Conflict.objects.get(
            entity=edited_entity, entity_id=edited_id, closed_at__isnull=True
        )
        incoming = held.incoming_item()
        assert incoming["rev"] == str(edited_rev)
        if edit_target == "story":
            assert incoming["record"]["module"]["row"]["review"] == "Sửa ở laptop"
        else:
            assert incoming["record"]["row"]["title"] == "Chương sửa ở laptop"
        services.push(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)

    # Laptop has the conflict on the story (DELETED_THERE or DELETED_WITH_NEW).
    machines.on("laptop")
    conflict = Conflict.objects.get(entity=ENTRY_ENTITY, entity_id=story.pk, closed_at__isnull=True)
    if choice is Side.HERE:
        services.keep_here(conflict.pk, mode=PRIVATE, seen=seen(conflict), now=CHOSEN_AT)
    else:
        services.take_there(conflict.pk, mode=PRIVATE, seen=seen(conflict), now=CHOSEN_AT)

    machines.sync_both()
    machines.sync_both()
    machines.sync_both()

    for machine in ("laptop", "desktop"):
        machines.on(machine)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        if choice is Side.HERE:
            assert Fiction.objects.filter(pk=story.pk).exists()
            ch = Chapter.objects.get(pk=chapter.pk)
            if edit_target == "chapter":
                assert ch.title == "Chương sửa ở laptop"
            else:
                assert ch.title == "Chương gốc"
                assert Fiction.objects.get(pk=story.pk).review == "Sửa ở laptop"
        else:
            assert not Fiction.objects.filter(pk=story.pk).exists()
            assert not Chapter.objects.filter(pk=chapter.pk).exists()


def test_story_only_trashed_there_lets_chapter_edit_apply(machines: TwoMachines) -> None:
    story = make_fiction("Truyện vào thùng rác")
    chapter = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("1"), title="Cũ")
    machines.sync_both()

    machines.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    machines.on("laptop")
    fiction.update_chapter(chapter.pk, mode=PRIVATE, changes={"title": "Mới"})
    machines.sync_both()
    machines.sync_both()

    for machine in ("laptop", "desktop"):
        machines.on(machine)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert Fiction.objects.get(pk=story.pk).deleted_at is not None
        assert Chapter.objects.get(pk=chapter.pk).title == "Mới"


def test_old_versions_names_chapter_brings_back_summary_and_counts_purged_chapters(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ")
    c12 = fiction.add_chapter(story.pk, mode=PRIVATE, number=Decimal("12.00"), summary="Tóm tắt cũ")
    then = _backup()

    # Change chapter summary -> 'Bản cũ' names it and brings summary back.
    fiction.update_chapter(c12.pk, mode=PRIVATE, changes={"summary": "Tóm tắt mới"})
    expected_name = "Kiếm Mộng Giang Hồ \u2013 Chương 12"
    diff = differences(then, mode=PRIVATE)
    assert [(line.state, line.kind, line.name) for line in diff.lines] == [
        (State.CHANGED, "Chương", expected_name)
    ]
    version = old_version(then, CHAPTER, c12.pk, mode=PRIVATE)
    assert version is not None
    assert version.name == expected_name
    rows = {row.field: row for row in version.rows}
    assert rows["Số"].here == "12"
    assert rows["Số"].there == "12"
    assert rows["Tóm tắt"].there == "Tóm tắt cũ"
    assert rows["Tóm tắt"].here == "Tóm tắt mới"

    assert version.rev is not None
    services.take_back(
        then,
        CHAPTER,
        c12.pk,
        picks={f"{CHAPTER}.summary": Side.THERE},
        seen=SeenNow(version.rev),
        mode=PRIVATE,
        still_private=lambda: True,
        now=NOW + timedelta(minutes=1),
    )
    c12.refresh_from_db()
    assert c12.summary == "Tóm tắt cũ"
    assert _found("tóm tắt cũ") == [story.pk]

    # Purging the story takes its chapters and counts them on the story's gone page.
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert not Chapter.objects.filter(pk=c12.pk).exists()
    gone_story = old_version(then, ENTRY_ENTITY, story.pk, mode=PRIVATE)
    assert gone_story is not None
    assert gone_story.state is State.GONE
    assert gone_story.gone_beside == {"Chương": 1}
    assert SyncChange.objects.filter(entity=ENTRY_ENTITY, entity_id=story.pk).exists()
