"""Sync, conflicts, delete/purge orders, search/chunks on sync and 'Bản cũ' for stages."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from pytest_django.fixtures import Settings

from apps.assistant.models import Chunk
from apps.fiction import services as fiction
from apps.fiction.models import Fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.sync import records, services
from apps.sync.models import Conflict, ConflictClosed, ConflictKind
from apps.sync.old_versions import State, differences, old_version
from apps.sync.services import SeenNow, Side, TakeBackClash
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import CHOSEN_AT, PRIVATE, PUBLIC, picks, seen, settle
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange, SyncOperation, WorkArc
from apps.vault.selectors import search_module
from shared.plain_json import encode
from shared.work_place import RangeEnd

pytestmark = pytest.mark.django_db(transaction=True)
ARC = "vault.workarc"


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


def test_stage_travels_alone_updates_search_and_chunks_and_two_stages_no_conflict(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ")
    a1 = vault.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Khởi đầu",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("20")),
    )
    a2 = vault.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Tông môn",
        first=RangeEnd(None, Decimal("21")),
        last=RangeEnd(None, Decimal("40")),
    )
    machines.sync_both()

    # On laptop: edit a1; the story itself is NOT in outgoing items.
    vault.update_arc(a1.pk, mode=PRIVATE, changes={"summary": "Rừng trúc sương sớm"})
    _, items = records.unsent_items()
    assert [(it["entity"], it["id"]) for it in items] == [(ARC, str(a1.pk))]

    # On desktop: edit a2 -> no conflict on either machine.
    machines.on("desktop")
    vault.update_arc(a2.pk, mode=PRIVATE, changes={"summary": "Đêm hội tỷ võ"})
    machines.on("laptop")
    machines.sync_both()
    machines.sync_both()

    # On desktop (RECEIVING machine for a1): search and chunks reflect a1.
    machines.on("desktop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert _found("rừng trúc sương sớm") == [story.pk]
    arc_path = "Giai đoạn \u203a Khởi đầu (chương 1 → 20)"
    chunks_by_path = dict(Chunk.objects.filter(page_id=story.pk).values_list("path", "body"))
    assert chunks_by_path[arc_path] == "Rừng trúc sương sớm"

    # On laptop (RECEIVING machine for a2): search and chunks reflect a2.
    machines.on("laptop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert _found("đêm hội tỷ võ") == [story.pk]

    # Delete a1 on laptop -> on desktop, search and chunks drop it.
    vault.remove_arc(a1.pk, mode=PRIVATE)
    machines.sync_both()
    machines.on("desktop")
    assert not WorkArc.objects.filter(pk=a1.pk).exists()
    assert _found("rừng trúc sương sớm") == []
    assert arc_path not in set(
        Chunk.objects.filter(page_id=story.pk).values_list("path", flat=True)
    )


def test_both_machines_edit_one_stage_range_is_one_choice(machines: TwoMachines) -> None:
    story = make_fiction("Truyện xung đột")
    arc = vault.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Đại hội tông môn",
        first=RangeEnd(None, Decimal("40")),
        last=RangeEnd(None, Decimal("62")),
        summary="Ban đầu",
    )
    machines.sync_both()

    vault.update_arc(
        arc.pk,
        mode=PRIVATE,
        changes={
            "first": RangeEnd(3, Decimal("2")),
            "last": RangeEnd(3, Decimal("8")),
            "summary": "Bản laptop",
        },
    )
    machines.on("desktop")
    vault.update_arc(
        arc.pk,
        mode=PRIVATE,
        changes={
            "first": RangeEnd(4, Decimal("1")),
            "last": RangeEnd(4, Decimal("9")),
            "summary": "Bản desktop",
        },
    )
    machines.on("laptop")
    machines.sync_both()

    machines.on("desktop")
    conflict = Conflict.objects.get(entity=ARC, closed_at__isnull=True)
    # The four range columns form a single choice keyed by `vault.workarc.first_group`.
    assert set(picks(conflict)) == {f"{ARC}.first_group", f"{ARC}.summary"}
    settle(conflict, f"{ARC}.first_group")  # take range from laptop, keep summary from desktop
    arc.refresh_from_db()
    assert (arc.first_group, arc.first, arc.last_group, arc.last, arc.summary) == (
        3,
        Decimal("2"),
        3,
        Decimal("8"),
        "Bản desktop",
    )
    machines.sync_both()
    machines.on("laptop")
    arc.refresh_from_db()
    assert (arc.first_group, arc.first, arc.last_group, arc.last, arc.summary) == (
        3,
        Decimal("2"),
        3,
        Decimal("8"),
        "Bản desktop",
    )


def test_same_stage_name_added_on_both_machines_clashes_then_applies_once_renamed(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Truyện trùng giai đoạn")
    machines.sync_both()

    a_laptop = vault.add_arc(story.pk, mode=PRIVATE, name="Đại hội tông môn", summary="Bản laptop")
    machines.on("desktop")
    a_desktop = vault.add_arc(
        story.pk, mode=PRIVATE, name="ĐẠI HỘI - TÔNG MÔN!", summary="Bản desktop"
    )
    machines.on("laptop")
    machines.sync_both()

    machines.on("desktop")
    clash = Conflict.objects.get(entity=ARC, entity_id=a_laptop.pk, closed_at__isnull=True)
    assert clash.kind == ConflictKind.CLASH

    # Rename desktop's stage and sync -> laptop's held stage applies automatically.
    vault.update_arc(a_desktop.pk, mode=PRIVATE, changes={"name": "Đại hội tông môn (nháp)"})
    machines.sync_both()
    machines.on("desktop")
    clash.refresh_from_db()
    assert clash.closed_at is not None
    assert clash.closed_how == ConflictClosed.APPLIED_AFTER_CLASH
    assert set(WorkArc.objects.filter(entry=story).values_list("pk", "name")) == {
        (a_laptop.pk, "Đại hội tông môn"),
        (a_desktop.pk, "Đại hội tông môn (nháp)"),
    }


@pytest.mark.parametrize("arrival", ["delete_first", "edit_first"])
@pytest.mark.parametrize("choice", [Side.HERE, Side.THERE])
def test_stage_deleted_there_and_edited_here(
    machines: TwoMachines, arrival: str, choice: Side
) -> None:
    story = make_fiction("Truyện xóa giai đoạn")
    arc = vault.add_arc(story.pk, mode=PRIVATE, name="Giai đoạn gốc", summary="Cũ")
    machines.sync_both()

    machines.on("desktop")
    vault.remove_arc(arc.pk, mode=PRIVATE)
    machines.on("laptop")
    edited = vault.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Sửa ở laptop"})

    if arrival == "delete_first":
        machines.on("desktop")
        services.push(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
        conflict = Conflict.objects.get(entity=ARC, entity_id=arc.pk, closed_at__isnull=True)
        assert conflict.kind == ConflictKind.DELETED_THERE
        if choice is Side.HERE:
            services.keep_here(conflict.pk, mode=PRIVATE, seen=seen(conflict), now=CHOSEN_AT)
        else:
            services.take_there(conflict.pk, mode=PRIVATE, seen=seen(conflict), now=CHOSEN_AT)
    else:
        machines.on("laptop")
        services.push(now=NOW)
        machines.on("desktop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
        conflict = Conflict.objects.get(entity=ARC, entity_id=arc.pk, closed_at__isnull=True)
        assert conflict.kind == ConflictKind.DELETED_HERE
        assert conflict.incoming_item()["rev"] == str(edited.rev)
        assert conflict.incoming_item()["record"]["row"]["summary"] == "Sửa ở laptop"
        # Desktop pushes its delete so laptop receives it, then owner resolves on laptop.
        services.push(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)
        laptop_conflict = Conflict.objects.get(entity=ARC, entity_id=arc.pk, closed_at__isnull=True)
        assert laptop_conflict.kind == ConflictKind.DELETED_THERE
        if choice is Side.HERE:
            services.keep_here(
                laptop_conflict.pk, mode=PRIVATE, seen=seen(laptop_conflict), now=CHOSEN_AT
            )
        else:
            services.take_there(
                laptop_conflict.pk, mode=PRIVATE, seen=seen(laptop_conflict), now=CHOSEN_AT
            )

    machines.sync_both()
    machines.sync_both()
    for machine in ("laptop", "desktop"):
        machines.on(machine)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        if choice is Side.HERE:
            assert WorkArc.objects.get(pk=arc.pk).summary == "Sửa ở laptop"
        else:
            assert not WorkArc.objects.filter(pk=arc.pk).exists()


@pytest.mark.parametrize("arrival", ["purge_first", "change_first"])
@pytest.mark.parametrize("stage_action", ["edit", "add"])
@pytest.mark.parametrize("choice", [Side.HERE, Side.THERE])
def test_work_purged_there_while_stage_edited_or_added_here(
    machines: TwoMachines, arrival: str, stage_action: str, choice: Side
) -> None:
    story = make_fiction("Truyện bị xóa hẳn")
    existing = vault.add_arc(story.pk, mode=PRIVATE, name="Giai đoạn gốc", summary="Gốc")
    machines.sync_both()

    machines.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert not WorkArc.objects.filter(pk=existing.pk).exists()

    machines.on("laptop")
    if stage_action == "edit":
        changed_arc = vault.update_arc(
            existing.pk, mode=PRIVATE, changes={"summary": "Sửa ở laptop"}
        )
    else:
        changed_arc = vault.add_arc(
            story.pk, mode=PRIVATE, name="Giai đoạn mới ở laptop", summary="Mới"
        )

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
        held = Conflict.objects.get(entity=ARC, entity_id=changed_arc.pk, closed_at__isnull=True)
        assert held.incoming_item()["rev"] == str(changed_arc.rev)
        assert held.incoming_item()["record"]["row"]["name"] == changed_arc.name
        services.push(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)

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
            assert WorkArc.objects.filter(pk=existing.pk).exists()
            if stage_action == "edit":
                assert WorkArc.objects.get(pk=existing.pk).summary == "Sửa ở laptop"
            else:
                assert WorkArc.objects.get(pk=changed_arc.pk).name == "Giai đoạn mới ở laptop"
        else:
            assert not Fiction.objects.filter(pk=story.pk).exists()
            assert not WorkArc.objects.filter(entry_id=story.pk).exists()


def test_work_only_trashed_there_lets_stage_edit_apply(machines: TwoMachines) -> None:
    story = make_fiction("Truyện vào thùng rác")
    arc = vault.add_arc(story.pk, mode=PRIVATE, name="Giai đoạn", summary="Cũ")
    machines.sync_both()

    machines.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    machines.on("laptop")
    vault.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Mới"})
    machines.sync_both()
    machines.sync_both()

    for machine in ("laptop", "desktop"):
        machines.on(machine)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert Fiction.objects.get(pk=story.pk).deleted_at is not None
        assert WorkArc.objects.get(pk=arc.pk).summary == "Mới"


def test_old_versions_for_stages_and_work_ideas(machines: TwoMachines) -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ", work=vault.WorkData(ideas="Ý tưởng gốc"))
    arc = vault.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Đại hội tông môn",
        first=RangeEnd(None, Decimal("40")),
        last=RangeEnd(None, Decimal("62")),
        summary="Tóm tắt giai đoạn gốc",
    )
    removed_arc = vault.add_arc(story.pk, mode=PRIVATE, name="Giai đoạn sẽ xóa")
    then = _backup()

    # Change stage summary and work ideas, and delete removed_arc.
    vault.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Tóm tắt mới"})
    fiction.update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"ideas": "Ý tưởng mới"})
    vault.remove_arc(removed_arc.pk, mode=PRIVATE)

    expected_name = "Kiếm Mộng Giang Hồ \u2013 Đại hội tông môn"
    diff = differences(then, mode=PRIVATE)
    by_key = {
        (line.entity, line.entity_id): (line.state, line.kind, line.name) for line in diff.lines
    }
    assert by_key[ARC, arc.pk] == (State.CHANGED, "Giai đoạn", expected_name)
    assert by_key[ARC, removed_arc.pk] == (
        State.GONE,
        "Giai đoạn",
        "Kiếm Mộng Giang Hồ \u2013 Giai đoạn sẽ xóa",
    )

    # Deleted stage is read-only in 'Bản cũ' (only shown, cannot be taken back).
    gone_stage = old_version(then, ARC, removed_arc.pk, mode=PRIVATE)
    assert gone_stage is not None
    assert (gone_stage.state, gone_stage.can_take_back) == (State.GONE, False)

    # Bring back stage summary.
    stage_ver = old_version(then, ARC, arc.pk, mode=PRIVATE)
    assert stage_ver is not None
    assert stage_ver.rev is not None
    assert stage_ver.name == expected_name
    services.take_back(
        then,
        ARC,
        arc.pk,
        picks={f"{ARC}.summary": Side.THERE},
        seen=SeenNow(stage_ver.rev),
        mode=PRIVATE,
        still_private=lambda: True,
        now=NOW + timedelta(minutes=1),
    )
    arc.refresh_from_db()
    assert arc.summary == "Tóm tắt giai đoạn gốc"
    assert _found("tóm tắt giai đoạn gốc") == [story.pk]

    # Bring back work ideas.
    work_ver = old_version(then, ENTRY_ENTITY, story.pk, mode=PRIVATE)
    assert work_ver is not None
    assert work_ver.rev is not None
    services.take_back(
        then,
        ENTRY_ENTITY,
        story.pk,
        picks={"fiction.fiction.ideas": Side.THERE},
        seen=SeenNow(work_ver.rev),
        mode=PRIVATE,
        still_private=lambda: True,
        now=NOW + timedelta(minutes=2),
    )
    story.refresh_from_db()
    assert story.ideas == "Ý tưởng gốc"

    # Taking back a name that another stage took meanwhile is refused with TakeBackClash.
    vault.update_arc(arc.pk, mode=PRIVATE, changes={"name": "Tên tạm"})
    vault.add_arc(story.pk, mode=PRIVATE, name="Đại hội tông môn")
    clash_ver = old_version(then, ARC, arc.pk, mode=PRIVATE)
    assert clash_ver is not None
    assert clash_ver.rev is not None
    with pytest.raises(TakeBackClash):
        services.take_back(
            then,
            ARC,
            arc.pk,
            picks={f"{ARC}.name": Side.THERE},
            seen=SeenNow(clash_ver.rev),
            mode=PRIVATE,
            still_private=lambda: True,
            now=NOW + timedelta(minutes=3),
        )

    # Purging the work counts its stages on the work's gone page.
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    gone_work = old_version(then, ENTRY_ENTITY, story.pk, mode=PRIVATE)
    assert gone_work is not None
    assert gone_work.state is State.GONE
    assert gone_work.gone_beside == {"Giai đoạn": 1}  # only `arc` was still present at purge
    assert SyncChange.objects.filter(
        entity=ENTRY_ENTITY, entity_id=story.pk, operation=SyncOperation.TOMBSTONE
    ).exists()


@pytest.mark.parametrize("kind", ["story", "film"])
def test_work_summary_ideas_and_stage_name_changes_sync_search_and_chunks(
    machines: TwoMachines, kind: str
) -> None:
    module = "fiction" if kind == "story" else "film"

    def search_hits(text: str) -> list[UUID]:
        return [
            entry.pk
            for entry in search_module(text, mode=PUBLIC, module=module, tag_ids=[], limit=10).items
        ]

    def chunk_text(entry_id: UUID) -> str:
        return "\n".join(
            f"{path}\n{body}"
            for path, body in Chunk.objects.filter(page_id=entry_id).values_list("path", "body")
        )

    initial_work = vault.WorkData(summary="Tóm tắt ban đầu", ideas="Ý tưởng ban đầu")
    if kind == "story":
        work_id = make_fiction("Truyện đồng bộ chữ", work=initial_work).pk
        first, last = RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("10"))
    else:
        work_id = make_film("Phim đồng bộ chữ", work=initial_work).pk
        first, last = RangeEnd(1, Decimal("1")), RangeEnd(1, Decimal("6"))
    arc = vault.add_arc(
        work_id,
        mode=PRIVATE,
        name="Chặng mở đầu",
        first=first,
        last=last,
        summary="Nội dung chặng đầu",
    )
    machines.sync_both()

    # On desktop (receiving machine): initial words are found and in chunks.
    machines.on("desktop")
    initial_chunks = chunk_text(work_id)
    for phrase in ("tóm tắt ban đầu", "ý tưởng ban đầu", "chặng mở đầu", "nội dung chặng đầu"):
        assert search_hits(phrase) == [work_id], phrase
    for phrase in ("Tóm tắt ban đầu", "Ý tưởng ban đầu", "Chặng mở đầu", "Nội dung chặng đầu"):
        assert phrase in initial_chunks, phrase

    # On laptop: change summary, ideas and stage name/summary -> sync to desktop.
    machines.on("laptop")
    if kind == "story":
        fiction.update_fiction(
            work_id,
            mode=PRIVATE,
            now=T0,
            changes={"summary": "Tóm tắt mới mẻ", "ideas": "Ý tưởng độc đáo"},
        )
    else:
        film.update_film(
            work_id,
            mode=PRIVATE,
            now=T0,
            changes={"summary": "Tóm tắt mới mẻ", "ideas": "Ý tưởng độc đáo"},
        )
    vault.update_arc(
        arc.pk,
        mode=PRIVATE,
        changes={"name": "Chặng cao trào", "summary": "Nội dung cao trào"},
    )
    machines.sync_both()

    machines.on("desktop")
    changed_chunks = chunk_text(work_id)
    for phrase in ("tóm tắt mới mẻ", "ý tưởng độc đáo", "chặng cao trào", "nội dung cao trào"):
        assert search_hits(phrase) == [work_id], phrase
    for phrase in ("Tóm tắt mới mẻ", "Ý tưởng độc đáo", "Chặng cao trào", "Nội dung cao trào"):
        assert phrase in changed_chunks, phrase
    for gone in ("tóm tắt ban đầu", "ý tưởng ban đầu", "chặng mở đầu", "nội dung chặng đầu"):
        assert search_hits(gone) == [], gone
    for gone in ("Tóm tắt ban đầu", "Ý tưởng ban đầu", "Chặng mở đầu", "Nội dung chặng đầu"):
        assert gone not in changed_chunks, gone

    # On laptop: empty summary, ideas and stage summary, and rename stage -> sync to desktop.
    machines.on("laptop")
    if kind == "story":
        fiction.update_fiction(work_id, mode=PRIVATE, now=T0, changes={"summary": "", "ideas": ""})
    else:
        film.update_film(work_id, mode=PRIVATE, now=T0, changes={"summary": "", "ideas": ""})
    vault.update_arc(arc.pk, mode=PRIVATE, changes={"name": "Chặng kết thúc", "summary": ""})
    machines.sync_both()

    machines.on("desktop")
    emptied_chunks = chunk_text(work_id)
    assert search_hits("chặng kết thúc") == [work_id]
    assert "Chặng kết thúc" in emptied_chunks
    for gone in ("tóm tắt mới mẻ", "ý tưởng độc đáo", "chặng cao trào", "nội dung cao trào"):
        assert search_hits(gone) == [], gone
    for gone in ("Tóm tắt mới mẻ", "Ý tưởng độc đáo", "Chặng cao trào", "Nội dung cao trào"):
        assert gone not in emptied_chunks, gone
    chunk_paths = set(Chunk.objects.filter(page_id=work_id).values_list("path", flat=True))
    assert "Tóm tắt" not in chunk_paths
    assert "Ý tưởng để học" not in chunk_paths
