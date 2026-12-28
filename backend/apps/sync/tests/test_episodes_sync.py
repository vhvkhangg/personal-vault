"""Sync, conflicts, delete/purge orders, search on sync and 'Bản cũ' for episodes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.assistant.models import Chunk
from apps.film import services as film
from apps.film.models import Episode, Film
from apps.film.tests.factories import T0, make_film
from apps.sync import records, services
from apps.sync.models import Conflict, ConflictClosed, ConflictKind
from apps.sync.old_versions import State, differences, old_version
from apps.sync.services import SeenNow, Side
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import CHOSEN_AT, PRIVATE, PUBLIC, detail_of, picks, seen, settle
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange, SyncOperation
from apps.vault.selectors import search_module
from shared.plain_json import encode

pytestmark = pytest.mark.django_db(transaction=True)
EPISODE = "film.episode"


@pytest.fixture
def machines(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> TwoMachines:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    return TwoMachines(settings.DATA_DIR)


def _found(text: str) -> list[object]:
    return [
        entry.pk
        for entry in search_module(text, mode=PUBLIC, module="film", tag_ids=[], limit=10).items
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


def test_episode_travels_alone_updates_search_and_chunks_and_two_episodes_no_conflict(
    machines: TwoMachines,
) -> None:
    movie = make_film("Mùa hè năm ấy")
    [e1, e2] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=1, last=2)
    machines.sync_both()

    # On laptop: edit e1; film is NOT in the outgoing items.
    film.update_episode(
        e1.pk,
        mode=PRIVATE,
        changes={"title": "Rừng trúc", "note": "Cảnh mưa", "summary": "Sương sớm"},
    )
    _, items = records.unsent_items()
    assert [(it["entity"], it["id"]) for it in items] == [(EPISODE, str(e1.pk))]

    # On desktop: edit e2 -> no conflict on either machine.
    machines.on("desktop")
    film.update_episode(e2.pk, mode=PRIVATE, changes={"title": "Bến đò"})
    machines.on("laptop")
    machines.sync_both()
    machines.sync_both()

    # On desktop (RECEIVING machine for e1): search and chunks reflect e1, summary NOT in chunks.
    machines.on("desktop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert _found("rừng trúc") == [movie.pk]
    assert _found("cảnh mưa") == [movie.pk]
    assert _found("sương sớm") == [movie.pk]
    bodies = list(
        Chunk.objects.filter(page_id=movie.pk).order_by("order").values_list("body", flat=True)
    )
    assert bodies
    all_chunks = "\n".join(bodies)
    assert "Mùa 1 tập 1 · Rừng trúc: Cảnh mưa" in all_chunks
    assert "Sương sớm" not in all_chunks

    # On laptop (RECEIVING machine for e2): e2's title is indexed too.
    machines.on("laptop")
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert _found("bến đò") == [movie.pk]

    # Delete e1 on laptop -> on desktop (RECEIVING machine), search and chunks drop it.
    film.remove_episode(e1.pk, mode=PRIVATE)
    machines.sync_both()
    machines.on("desktop")
    assert not Episode.objects.filter(pk=e1.pk).exists()
    assert _found("rừng trúc") == []
    assert _found("cảnh mưa") == []
    assert _found("sương sớm") == []
    bodies_after = list(
        Chunk.objects.filter(page_id=movie.pk).order_by("order").values_list("body", flat=True)
    )
    assert bodies_after
    all_chunks_after = "\n".join(bodies_after)
    assert "Rừng trúc" not in all_chunks_after
    assert "Cảnh mưa" not in all_chunks_after


def test_both_machines_edit_one_episode_choices_per_field(machines: TwoMachines) -> None:
    movie = make_film("Phim xung đột")
    [ep] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=3, last=3)
    film.update_episode(ep.pk, mode=PRIVATE, changes={"title": "Ban đầu"})
    machines.sync_both()

    film.update_episode(
        ep.pk, mode=PRIVATE, changes={"title": "Bản laptop", "note": "Ghi chú laptop"}
    )
    machines.on("desktop")
    film.update_episode(ep.pk, mode=PRIVATE, changes={"summary": "Tóm tắt desktop"})
    machines.on("laptop")
    machines.sync_both()

    # Conflict on desktop: pick title & mark/note from laptop, keep summary from desktop.
    machines.on("desktop")
    conflict = Conflict.objects.get(entity=EPISODE, closed_at__isnull=True)
    detail = detail_of(conflict)
    by_field = {row.field: row for row in detail.rows}
    assert by_field["Mùa"].here == "1"
    assert by_field["Số tập"].here == "3"
    assert set(picks(conflict)) == {f"{EPISODE}.title", f"{EPISODE}.marked", f"{EPISODE}.summary"}

    settle(conflict, f"{EPISODE}.title", f"{EPISODE}.marked")
    ep.refresh_from_db()
    assert (ep.title, ep.marked, ep.note, ep.summary) == (
        "Bản laptop",
        True,
        "Ghi chú laptop",
        "Tóm tắt desktop",
    )
    machines.sync_both()
    machines.on("laptop")
    ep.refresh_from_db()
    assert (ep.title, ep.marked, ep.note, ep.summary) == (
        "Bản laptop",
        True,
        "Ghi chú laptop",
        "Tóm tắt desktop",
    )


def test_same_episode_added_on_both_machines_clashes_then_applies_once_one_deleted(
    machines: TwoMachines,
) -> None:
    movie = make_film("Phim trùng tập")
    machines.sync_both()

    [ep_laptop] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=5, last=5)
    film.update_episode(ep_laptop.pk, mode=PRIVATE, changes={"title": "Bản laptop"})
    machines.on("desktop")
    [ep_desktop] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=5, last=5)
    film.update_episode(ep_desktop.pk, mode=PRIVATE, changes={"title": "Bản desktop"})
    machines.on("laptop")
    machines.sync_both()

    machines.on("desktop")
    clash = Conflict.objects.get(entity=EPISODE, entity_id=ep_laptop.pk, closed_at__isnull=True)
    assert clash.kind == ConflictKind.CLASH

    # Delete desktop's episode and sync -> laptop's episode applies automatically.
    film.remove_episode(ep_desktop.pk, mode=PRIVATE)
    machines.sync_both()
    machines.on("desktop")
    clash.refresh_from_db()
    assert clash.closed_at is not None
    assert clash.closed_how == ConflictClosed.APPLIED_AFTER_CLASH
    assert list(Episode.objects.filter(film=movie).values_list("pk", "title")) == [
        (ep_laptop.pk, "Bản laptop")
    ]


@pytest.mark.parametrize("arrival", ["purge_first", "edit_first"])
@pytest.mark.parametrize("edit_target", ["film", "episode"])
@pytest.mark.parametrize("choice", [Side.HERE, Side.THERE])
def test_film_purged_there_while_film_or_episode_edited_here(
    machines: TwoMachines, arrival: str, edit_target: str, choice: Side
) -> None:
    movie = make_film("Phim bị xóa hẳn")
    [ep] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=1, last=1)
    film.update_episode(ep.pk, mode=PRIVATE, changes={"title": "Tập gốc"})
    machines.sync_both()

    # Desktop purges the film (taking its episode); laptop edits the film or its episode.
    machines.on("desktop")
    vault.trash_entry(movie.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(movie.pk, mode=PRIVATE)
    assert not Episode.objects.filter(pk=ep.pk).exists()

    machines.on("laptop")
    if edit_target == "film":
        edited_film = film.update_film(
            movie.pk, mode=PRIVATE, now=T0, changes={"review": "Sửa ở laptop"}
        )
        edited_entity, edited_id, edited_rev = ENTRY_ENTITY, movie.pk, edited_film.rev
    else:
        edited_ep = film.update_episode(ep.pk, mode=PRIVATE, changes={"title": "Tập sửa ở laptop"})
        edited_entity, edited_id, edited_rev = EPISODE, ep.pk, edited_ep.rev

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
        if edit_target == "film":
            assert incoming["record"]["module"]["row"]["review"] == "Sửa ở laptop"
        else:
            assert incoming["record"]["row"]["title"] == "Tập sửa ở laptop"
        services.push(now=NOW)
        machines.on("laptop")
        services.pull(now=NOW)
        services.apply_received(now=NOW)

    # Laptop has the conflict on the film (DELETED_THERE or DELETED_WITH_NEW).
    machines.on("laptop")
    conflict = Conflict.objects.get(entity=ENTRY_ENTITY, entity_id=movie.pk, closed_at__isnull=True)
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
            assert Film.objects.filter(pk=movie.pk).exists()
            saved_ep = Episode.objects.get(pk=ep.pk)
            if edit_target == "episode":
                assert saved_ep.title == "Tập sửa ở laptop"
            else:
                assert saved_ep.title == "Tập gốc"
                assert Film.objects.get(pk=movie.pk).review == "Sửa ở laptop"
        else:
            assert not Film.objects.filter(pk=movie.pk).exists()
            assert not Episode.objects.filter(pk=ep.pk).exists()


def test_film_only_trashed_there_lets_episode_edit_apply(machines: TwoMachines) -> None:
    movie = make_film("Phim vào thùng rác")
    [ep] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=1, last=1)
    film.update_episode(ep.pk, mode=PRIVATE, changes={"title": "Cũ"})
    machines.sync_both()

    machines.on("desktop")
    vault.trash_entry(movie.pk, mode=PRIVATE, now=T0)
    machines.on("laptop")
    film.update_episode(ep.pk, mode=PRIVATE, changes={"title": "Mới"})
    machines.sync_both()
    machines.sync_both()

    for machine in ("laptop", "desktop"):
        machines.on(machine)
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert Film.objects.get(pk=movie.pk).deleted_at is not None
        assert Episode.objects.get(pk=ep.pk).title == "Mới"


def test_old_versions_names_episode_brings_back_note_and_counts_purged_episodes(
    machines: TwoMachines,
) -> None:
    movie = make_film("Mùa hè năm ấy")
    [ep3] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=3, last=3)
    film.update_episode(ep3.pk, mode=PRIVATE, changes={"note": "Ghi chú cũ"})
    then = _backup()

    # Change episode note -> 'Bản cũ' names it with the film and episode and brings note back.
    film.update_episode(ep3.pk, mode=PRIVATE, changes={"note": "Ghi chú mới"})
    expected_name = "Mùa hè năm ấy \u2013 Mùa 1 tập 3"
    diff = differences(then, mode=PRIVATE)
    assert [(line.state, line.kind, line.name) for line in diff.lines] == [
        (State.CHANGED, "Tập", expected_name)
    ]
    version = old_version(then, EPISODE, ep3.pk, mode=PRIVATE)
    assert version is not None
    assert version.name == expected_name
    rows = {row.field: row for row in version.rows}
    assert rows["Mùa"].here == "1"
    assert rows["Số tập"].here == "3"
    assert rows["Ghi chú"].there == "Ghi chú cũ"
    assert rows["Ghi chú"].here == "Ghi chú mới"

    assert version.rev is not None
    services.take_back(
        then,
        EPISODE,
        ep3.pk,
        picks={f"{EPISODE}.marked": Side.THERE},
        seen=SeenNow(version.rev),
        mode=PRIVATE,
        still_private=lambda: True,
        now=NOW + timedelta(minutes=1),
    )
    ep3.refresh_from_db()
    assert (ep3.marked, ep3.note) == (True, "Ghi chú cũ")
    assert _found("ghi chú cũ") == [movie.pk]
    chunk = Chunk.objects.filter(page_id=movie.pk).order_by("order").first()
    assert chunk is not None
    assert "Mùa 1 tập 3: Ghi chú cũ" in chunk.body

    # Purging the film takes its episodes and counts them on the film's gone page.
    vault.trash_entry(movie.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(movie.pk, mode=PRIVATE)
    assert not Episode.objects.filter(pk=ep3.pk).exists()
    gone_film = old_version(then, ENTRY_ENTITY, movie.pk, mode=PRIVATE)
    assert gone_film is not None
    assert gone_film.state is State.GONE
    assert gone_film.gone_beside == {"Tập": 1}
    assert SyncChange.objects.filter(
        entity=ENTRY_ENTITY, entity_id=movie.pk, operation=SyncOperation.TOMBSTONE
    ).exists()
