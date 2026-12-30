""" "Kiểm tra ảnh": what the look finds and what a repair writes (docs/modules/small-gaps.md →
4. Pictures)."""

from __future__ import annotations

import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, selectors, services
from apps.media.models import ContentType, Media
from apps.media.services import check
from apps.media.services.check import CheckState, Home, Outcome
from apps.media.services.repair import mend_file, repair
from apps.media.tests.factories import T0, drop_copies, picture_bytes, upload
from apps.sync import adapters as sync_adapters
from apps.sync import services as sync
from apps.sync.models import Machine
from apps.sync.services.lock import changing_folder
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder
from tests.helpers import FakeClock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
DAY = timedelta(days=1)
SMALL = pytest.mark.parametrize("small", [False, True], ids=["original", "small"])
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _two_days_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pictures of these tests, added at `T0`, are no new ones."""
    monkeypatch.setattr(vault, "clock", FakeClock(T0 + 2 * DAY))


@pytest.fixture
def here(drive: Path, settings: Any) -> Path:
    return Path(settings.DATA_DIR) / "media"


def _add(
    name: str = "Synthetic story", *, color: str = "red", nsfw: bool = False, now: datetime = T0,
    size: tuple[int, int] = (24, 18),
) -> Media:  # fmt: skip
    [row] = services.add_media(
        make_fiction(name, nsfw=nsfw).pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color=color, size=size))],
        now=now,
    )
    return row


def _path(row: Media, *, small: bool) -> str:
    return services.small_path(row) if small else services.original_path(row)


def _found(*, mode: PrivacyMode = PRIVATE, only_nsfw: bool = False) -> dict[str, CheckState]:
    """What the look says, by file name."""
    look = services.quick_look(mode=mode, only_nsfw=only_nsfw)
    return {_path(line.row, small=line.small): line.state for line in look.lines}


def _mend(*, mode: PrivacyMode = PRIVATE, only_nsfw: bool = False) -> dict[Any, Outcome]:
    return {
        step.media_id: step.outcome
        for step in repair(mode=mode, only_nsfw=only_nsfw)
        if step.media_id is not None and step.outcome is not None
    }


def _check_all() -> None:
    assert list(check.check_all())


def _check_all_while_locked(here: Path, rel: str) -> None:
    """ "Kiểm tra kỹ" while another program holds one file here for a moment."""

    class Locked(adapters.LocalPictures):
        def read(self, name: str) -> bytes:
            if name == rel:
                raise PermissionError("synthetic lock")
            return super().read(name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "local_pictures", lambda: Locked(here))
        _check_all()


def _put(path: Path, data: bytes | None) -> None:
    if data is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(data)


def _files(root: Path) -> dict[str, tuple[bytes, int]]:
    """The bytes and the time of every file below `root`."""
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def _bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _lose_folder(settings: Any) -> None:
    settings.SYNC_DIR = None
    write_sync_folder(Path(settings.DATA_DIR), Path(settings.DATA_DIR).parent / "gone")


class Unreadable(adapters.MediaFolder):
    """Google Drive whose files nobody may open."""

    def read(self, rel: str) -> bytes:
        raise AssertionError("a file on Google Drive was opened")


class Acting(adapters.MediaFolder):
    """Google Drive where something happens once, just as a file has been read."""

    def __init__(self, path: Path, act: Callable[[], object]) -> None:
        super().__init__(path)
        self._act: Callable[[], object] | None = act

    def read(self, rel: str) -> bytes:
        data = super().read(rel)
        act, self._act = self._act, None
        if act is not None:
            act()
        return data


# --- every state of a file here with every state on Google Drive -----------------------------

KINDS = ("none", "good", "damaged", "empty", "cut", "other")
N, MD, DD, DH, MH = (
    CheckState.NO_GOOD_COPY,
    CheckState.MISSING_ON_DRIVE,
    CheckState.DAMAGED_ON_DRIVE,
    CheckState.DAMAGED_HERE,
    CheckState.MISSING_HERE,
)
# Here (the key) and Google Drive (as `KINDS`). "damaged" has the size of the good file, "cut" and
# "other" (the file of another picture, which opens) have not.
QUICK: dict[str, tuple[CheckState | None, ...]] = {
    "none": (N, MH, MH, N, MH, MH),
    "good": (MD, None, None, DD, DD, DD),
    "damaged": (MD, None, None, N, DH, DH),
    "empty": (N, DH, DH, N, DH, DH),
    "cut": (MD, DH, DH, N, None, DH),
    "other": (MD, DH, DH, N, DH, None),
}
# After "Kiểm tra kỹ", which opened every file here.
THOROUGH = {
    **QUICK,
    "damaged": (N, DH, DH, N, DH, DH),
    "cut": (N, DH, DH, N, DH, DH),
    "other": (N, DH, DH, N, DH, DH),
}
# A small picture has no `sha256`, so the one of another picture is as good as any that opens.
SMALL_OTHER = (MD, DD, DD, DD, DD, None)

# (here, Google Drive) → the kind each home holds after "Sửa"; every pair left out stays as it was.
AFTER = {
    ("none", "good"): ("good", "good"),
    ("good", "none"): ("good", "good"),
    ("good", "empty"): ("good", "good"),
    ("good", "cut"): ("good", "good"),
    ("empty", "good"): ("good", "good"),
    ("cut", "good"): ("good", "good"),
    ("other", "good"): ("good", "good"),
}
AFTER_SMALL = {
    **AFTER,
    # Both open and they differ: nothing tells which one is right, so neither is written.
    ("good", "other"): ("good", "other"),
    ("other", "good"): ("other", "good"),
    ("none", "other"): ("other", "other"),
    ("damaged", "other"): ("other", "other"),
    ("empty", "other"): ("other", "other"),
    ("cut", "other"): ("other", "other"),
    ("other", "none"): ("other", "other"),
    ("other", "damaged"): ("other", "other"),
    ("other", "empty"): ("other", "other"),
    ("other", "cut"): ("other", "other"),
}
AFTER_THOROUGH = {("damaged", "good"): ("good", "good")}


def _kinds(drive: Path, row: Media, *, small: bool) -> dict[str, bytes | None]:
    """The bytes of each of `KINDS` for one file of `row`."""
    good = (drive / _path(row, small=small)).read_bytes()
    bigger = _add("Synthetic other story", color="blue", size=(300, 200))
    other = (drive / _path(bigger, small=small)).read_bytes()
    assert len(other) not in (len(good), len(good) - 7)
    return {
        "none": None,
        "good": good,
        "damaged": bytes(len(good)),
        "empty": b"",
        "cut": good[:-7],
        "other": other,
    }


@SMALL
@pytest.mark.parametrize("kind_here", KINDS)
@pytest.mark.parametrize("thorough", [False, True], ids=["quick", "thorough"])
def test_every_pair_of_files_is_told_and_mended_from_a_good_copy_only(
    drive: Path, here: Path, small: bool, kind_here: str, thorough: bool
) -> None:
    row = _add()
    kinds, rel = _kinds(drive, row, small=small), _path(row, small=small)
    states = (THOROUGH if thorough else QUICK)[kind_here]
    after = AFTER_SMALL if small else AFTER
    if small and kind_here == "other":
        states = SMALL_OTHER
    if thorough:
        after = {**after, **AFTER_THOROUGH}

    for kind_there, state in zip(KINDS, states, strict=True):
        pair = (kind_here, kind_there)
        _put(here / rel, kinds[kind_here])
        _put(drive / rel, kinds[kind_there])
        check._verdicts.clear()
        if thorough:
            _check_all()
        assert _found() == ({} if state is None else {rel: state}), pair

        before = _files(here), _files(drive)
        _mend()
        held_here, held_there = after.get(pair, pair)
        assert _bytes(here / rel) == kinds[held_here], pair
        assert _bytes(drive / rel) == kinds[held_there], pair
        # Whatever keeps its bytes keeps its time too: it was not written again.
        for root, old in zip((here, drive), before, strict=True):
            now = _files(root)
            assert {n for n in now if n in old and now[n] != old[n]} <= {rel}
            if rel in old and rel in now and old[rel][0] == now[rel][0]:
                assert old[rel] == now[rel], pair

        # After it no line claims a copy that is not good: the owner would press "Sửa" for ever.
        good = {"good", "other"} if small else {"good"}
        if state is None or (held_here == held_there and held_here in good):
            assert _found() == {}, pair  # without a line before, nothing was opened
        else:
            assert _found() == {rel: DD if held_here in good else N}, pair


@SMALL
def test_the_quick_look_opens_no_file_on_drive(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, small: bool
) -> None:
    row = _add()
    kinds, rel = _kinds(drive, row, small=small), _path(row, small=small)
    monkeypatch.setattr(adapters, "media_folder", lambda: Unreadable(drive))
    for kind_here in KINDS:
        for kind_there in KINDS:
            _put(here / rel, kinds[kind_here])
            _put(drive / rel, kinds[kind_there])
            check._verdicts.clear()
            services.quick_look(mode=PRIVATE)
            _check_all()
            services.quick_look(mode=PRIVATE)


def test_the_look_opens_a_copy_here_once_until_the_file_changes(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _add()
    rel = services.original_path(row)
    (drive / rel).write_bytes(b"synthetic damage")
    opened: list[str] = []

    class Counting(adapters.LocalPictures):
        def read(self, name: str) -> bytes:
            opened.append(name)
            return super().read(name)

    monkeypatch.setattr(adapters, "local_pictures", lambda: Counting(here))
    for _ in range(3):
        assert _found() == {rel: DD}
    assert opened == [rel]
    (here / rel).write_bytes(b"synthetic damage of the other file")
    assert _found() == {rel: DH}
    assert opened == [rel, rel]


def test_a_repair_that_finds_both_damaged_says_so_until_the_next_thorough_check(
    drive: Path, here: Path
) -> None:
    row = _add()
    rel = services.original_path(row)
    (drive / rel).write_bytes(b"synthetic damage")
    (here / rel).unlink()
    assert _found() == {rel: MH}
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert _found() == {rel: N}
    _check_all()  # a missing key may have come meanwhile
    assert _found() == {rel: MH}


@SMALL
def test_a_read_that_failed_once_is_forgotten_by_the_repair(
    drive: Path, here: Path, small: bool
) -> None:
    """The kept answer must not outlive the fault."""
    row = _add()
    rel = _path(row, small=small)
    _check_all_while_locked(here, rel)
    assert _found() == {rel: DH}
    before = _files(here), _files(drive)
    assert _mend() == {row.pk: Outcome.FINE}
    assert _found() == {}
    assert (_files(here), _files(drive)) == before


@SMALL
@pytest.mark.parametrize("kept_meanwhile", [False, True])
def test_a_key_that_comes_after_a_repair_clears_the_file_on_drive(
    drive: Path, here: Path, small: bool, kept_meanwhile: bool
) -> None:
    row = _add()
    rel = _path(row, small=small)
    (here / rel).unlink()

    def no_key(sealed: bytes) -> bytes:
        raise sync.SecretCannotOpen

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sync, "open_secret", no_key)
        assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert _found() == {rel: N}
    if kept_meanwhile:
        services.keep_pictures()  # in the background, with the key that came
        assert _found() == {rel: DD}
    assert _mend() == {row.pk: Outcome.FINE if kept_meanwhile else Outcome.MENDED}
    assert _found() == {}


@SMALL
@pytest.mark.parametrize("there", ["missing", "noted bad", "good"])
def test_a_repair_remembers_that_the_copy_here_is_not_good(
    drive: Path, here: Path, small: bool, there: str
) -> None:
    """Damage of the same size shows only when the file is opened, and no "Kiểm tra kỹ" ran."""
    row = _add()
    rel = _path(row, small=small)
    good = (here / rel).read_bytes()
    if there == "noted bad":
        (drive / rel).write_bytes(bytes(len(good)))
        (here / rel).unlink()
        assert _mend() == {row.pk: Outcome.NOT_MENDED}
    elif there == "missing":
        (drive / rel).unlink()
    (here / rel).write_bytes(bytes(len(good)))
    if there == "good":
        check.note_verdict(  # as another repair may have, before the key came
            Home.DRIVE, rel, adapters.media_folder().files()[rel], is_good=False
        )
    assert _found() == {rel: MD if there == "missing" else DD}  # "máy này còn giữ"

    if there == "good":
        assert _mend() == {row.pk: Outcome.MENDED}
        assert (here / rel).read_bytes() == good
        assert _found() == {}
        return
    before = _files(here), _files(drive)
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert _found() == {rel: N}
    assert not services.quick_look(mode=PRIVATE).can_mend
    assert (_files(here), _files(drive)) == before


@SMALL
def test_two_files_that_open_and_differ_are_left_and_still_listed(
    drive: Path, here: Path, small: bool
) -> None:
    row = _add()
    kinds, rel = _kinds(drive, row, small=small), _path(row, small=small)
    _put(drive / rel, kinds["other"])
    before = _files(here), _files(drive)
    for _ in range(2):  # told each time, and never written
        assert _found() == {rel: DD}
        assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert (_files(here), _files(drive)) == before


@SMALL
def test_two_files_of_one_size_that_differ_are_listed_once_a_repair_has_seen_it(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, small: bool
) -> None:
    """Else "1 ảnh chưa sửa được" would stand beside "không thấy ảnh nào thiếu hay hỏng"."""

    class SameSizes(adapters.MediaFolder):
        """`age` seals with a random length, so files of one size cannot be made at will."""

        def files(self) -> dict[str, adapters.FileStamp]:
            return {
                name: replace(stamp, size=(here / name).stat().st_size)
                for name, stamp in super().files().items()
            }

    row = _add()
    rel = _path(row, small=small)
    (drive / rel).write_bytes(sync.seal_secret(b"synthetic other picture"))
    monkeypatch.setattr(adapters, "media_folder", lambda: SameSizes(drive))
    assert _found() == {}  # nothing is opened on Drive to look
    _check_all_while_locked(here, rel)
    assert _found() == {rel: DH}
    before = _files(here), _files(drive)
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert _found() == {rel: DD}
    assert (_files(here), _files(drive)) == before


# --- which pictures, in what order ------------------------------------------------------------


def test_which_pictures_are_looked_at_and_under_which_name(drive: Path) -> None:
    """Every combination: NSFW, the entry in the trash, the picture in the trash; by mode."""
    made: dict[Any, tuple[bool, str]] = {}
    for nsfw, entry_gone, picture_gone in product((False, True), repeat=3):
        mark = " CANARY-PRIVATE" if nsfw else ""
        name = f"Synthetic {entry_gone} {picture_gone}{mark}"
        row = _add(name, nsfw=nsfw)
        if picture_gone:
            services.trash_media(row.pk, mode=PRIVATE, now=T0)
        if entry_gone:
            vault.trash_entry(row.entry_id, mode=PRIVATE, now=T0)
        made[row.pk] = (nsfw, name)

    def looked_at(*, mode: PrivacyMode, only_nsfw: bool) -> dict[Any, str]:
        rows = list(selectors.images_to_check(mode=mode, only_nsfw=only_nsfw))
        names = {row.pk: getattr(row, vault_reads.PRIMARY_NAME) for row in rows}
        assert len(names) == len(rows)  # none twice
        return names

    normal = {pk: name for pk, (nsfw, name) in made.items() if not nsfw}
    hidden = {pk: name for pk, (nsfw, name) in made.items() if nsfw}
    assert len(normal) == len(hidden) == 4
    assert looked_at(mode=PUBLIC, only_nsfw=False) == normal
    assert looked_at(mode=PUBLIC, only_nsfw=True) == {}
    assert looked_at(mode=PRIVATE, only_nsfw=False) == {**normal, **hidden}
    assert looked_at(mode=PRIVATE, only_nsfw=True) == hidden


@pytest.mark.parametrize(
    ("age", "state"), [(DAY - timedelta(seconds=1), CheckState.STILL_COMING), (DAY, N)]
)
def test_a_new_picture_without_any_file_is_not_called_lost(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, age: timedelta, state: CheckState
) -> None:
    row = _add()
    for root in (here, drive):
        (root / services.original_path(row)).unlink()
    monkeypatch.setattr(vault, "clock", FakeClock(T0 + age))
    assert _found() == {services.original_path(row): state}
    # Of a waiting one a repair says nothing, neither "đã ổn" nor "chưa sửa được".
    assert _mend() == ({} if state is CheckState.STILL_COMING else {row.pk: Outcome.NOT_MENDED})


def test_pictures_in_the_trash_are_looked_at_and_marked(drive: Path) -> None:
    alone, with_entry, live = (
        _add("Synthetic a", color="red"),
        _add("Synthetic b", color="blue"),
        _add("Synthetic c", color="green"),
    )
    services.trash_media(alone.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(with_entry.entry_id, mode=PRIVATE, now=T0)
    for row in (alone, with_entry, live):
        (drive / services.small_path(row)).unlink()
    lines = services.quick_look(mode=PUBLIC).lines
    assert [(line.row.pk, line.in_trash) for line in lines] == [
        (alone.pk, True),
        (with_entry.pk, True),  # named although its entry is in the trash
        (live.pk, False),
    ]
    assert set(_mend().values()) == {Outcome.MENDED}
    assert _found() == {}


def test_lines_stand_worst_first_then_by_entry_name(drive: Path, here: Path) -> None:
    lost, no_copy_here, bad_here, bad_there, gone_there_b, gone_there_a = (
        _add(name, color=color)
        for name, color in (
            ("Synthetic a", "red"),
            ("Synthetic a", "blue"),
            ("Synthetic a", "green"),
            ("Synthetic d", "yellow"),
            ("Synthetic ă", "purple"),
            ("Synthetic a", "orange"),
        )
    )
    for root, row, data in (
        (here, lost, None), (drive, lost, None), (here, no_copy_here, None),
        (here, bad_here, b""), (drive, bad_there, b""), (drive, gone_there_a, None),
        (drive, gone_there_b, None),
    ):  # fmt: skip
        _put(root / services.original_path(row), data)
    look = services.quick_look(mode=PRIVATE)
    assert [(line.row.pk, line.state, line.home) for line in look.lines] == [
        (lost.pk, N, None),
        (gone_there_a.pk, MD, Home.DRIVE),
        (gone_there_b.pk, MD, Home.DRIVE),
        (bad_there.pk, DD, Home.DRIVE),
        (bad_here.pk, DH, Home.HERE),
        (no_copy_here.pk, MH, Home.HERE),
    ]
    assert look.pictures == 6
    assert [look.count(state) for state in (N, MD, DD, DH, MH)] == [1, 2, 1, 1, 1]


def test_a_picture_with_two_bad_files_counts_once(drive: Path) -> None:
    row = _add()
    for small in (False, True):
        (drive / _path(row, small=small)).unlink()
    look = services.quick_look(mode=PRIVATE)
    assert len(look.lines) == 2
    assert look.count(MD) == 1


def test_three_thousand_pictures_take_a_fixed_number_of_queries(
    drive: Path, here: Path, django_assert_num_queries: Any
) -> None:
    entry = make_fiction("Synthetic album")

    def fill(count: int) -> int:
        Media.objects.bulk_create(
            Media(entry_id=entry.pk, sha256=f"{number:064x}", content_type=ContentType.PNG,
                  size=1, width=1, height=1, created_at=T0)
            for number in range(count)
        )  # fmt: skip
        with CaptureQueriesContext(connection) as queries:
            look = services.quick_look(mode=PRIVATE)
        assert len(look.lines) == 2 * count
        Media.objects.all().delete()
        return len(queries)

    assert fill(3000) == fill(1)


# --- the two modes ----------------------------------------------------------------------------


def test_each_mode_looks_at_and_mends_its_own_pictures(drive: Path) -> None:
    normal = _add()
    hidden = _add("Synthetic CANARY-PRIVATE story", color="blue", nsfw=True)
    names = {row.pk: services.original_path(row) for row in (normal, hidden)}

    def lose_both() -> None:
        for name in names.values():
            (drive / name).unlink(missing_ok=True)

    lose_both()
    assert _found(mode=PUBLIC) == {names[normal.pk]: MD}
    assert services.quick_look(mode=PUBLIC).pictures == 1
    assert _found(mode=PRIVATE).keys() == set(names.values())
    assert _found(mode=PRIVATE, only_nsfw=True) == {names[hidden.pk]: MD}
    assert _found(mode=PUBLIC, only_nsfw=True) == {}

    assert _mend(mode=PUBLIC) == {normal.pk: Outcome.MENDED}
    assert not (drive / names[hidden.pk]).exists()
    lose_both()
    assert _mend(mode=PRIVATE, only_nsfw=True) == {hidden.pk: Outcome.MENDED}
    assert not (drive / names[normal.pk]).exists()
    lose_both()
    assert _mend(mode=PRIVATE).keys() == names.keys()


# --- sync off, no folder, no key ----------------------------------------------------------------


@pytest.mark.parametrize("why", ["not on", "none chosen", "gone", "unreadable"])
def test_without_the_folder_only_this_machine_is_looked_at(
    drive: Path, here: Path, settings: Any, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    fine, missing, empty = _add(), _add(color="blue"), _add(color="green")
    (here / services.original_path(missing)).unlink()
    (here / services.original_path(empty)).write_bytes(b"")
    expected: type[sync.SyncError] = sync.SyncFolderFailed
    if why == "not on":
        Machine.objects.all().delete()
        expected = sync.NotSetUp
    elif why == "none chosen":
        settings.SYNC_DIR = None
        expected = sync.NoSyncFolder
    elif why == "gone":
        _lose_folder(settings)
    else:

        def refuse(self: adapters.MediaFolder) -> dict[str, adapters.FileStamp]:
            raise PermissionError("synthetic private path")

        monkeypatch.setattr(adapters.MediaFolder, "files", refuse)
    look = services.quick_look(mode=PRIVATE)
    assert look.problem == expected.public_message
    assert not look.drive_seen
    assert not look.can_mend
    assert {_path(line.row, small=line.small): line.state for line in look.lines} == {
        services.original_path(missing): MH,
        services.original_path(empty): DH,
    }
    assert services.original_path(fine) not in _found()


def test_a_key_that_cannot_be_read_calls_no_file_damaged(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _add()
    (drive / services.original_path(row)).write_bytes(b"synthetic damage")

    class NoKeys:
        def get(self) -> str | None:
            raise sync_adapters.KeyStoreError

        def set(self, passphrase: str) -> None:
            raise sync_adapters.KeyStoreError

    monkeypatch.setattr(sync_adapters, "keys", NoKeys())
    monkeypatch.setattr(sync_adapters, "read_key_files", lambda base: ([], True))
    look = services.quick_look(mode=PRIVATE)
    assert look.lines == ()
    assert look.problem == sync.KeyStoreUnreadable.public_message
    assert not look.can_mend
    with pytest.raises(sync.KeyStoreUnreadable):
        list(check.check_all())
    assert check._verdicts == {}


# --- between looking and writing ----------------------------------------------------------------


def _purge(row: Media) -> None:
    if row.deleted_at is None:
        services.trash_media(row.pk, mode=PRIVATE, now=T0)
    services.purge_media(row.pk, mode=PRIVATE)


@pytest.mark.parametrize("wrong", ["missing there", "damaged there", "missing here"])
def test_a_picture_deleted_for_good_meanwhile_does_not_come_back(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    row = _add()
    rel = services.original_path(row)
    if wrong == "missing here":
        (here / rel).unlink()
    elif wrong == "missing there":
        (drive / rel).unlink()
    else:
        (drive / rel).write_bytes(b"synthetic damage")
    if wrong == "missing there":
        # Nothing is read there: the picture goes while the copy here is read.
        class Going(adapters.LocalPictures):
            def read(self, name: str) -> bytes:
                data = super().read(name)
                _purge(row)
                return data

        monkeypatch.setattr(adapters, "local_pictures", lambda: Going(here))
    else:
        folder = Acting(drive, lambda: _purge(row))
        monkeypatch.setattr(adapters, "media_folder", lambda: folder)
    before = _files(here), _files(drive)
    assert _mend() == {row.pk: Outcome.FINE}
    assert (_files(here), _files(drive)) == before


def test_a_picture_marked_nsfw_meanwhile_is_left_alone_without_the_pin(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _add("Synthetic CANARY-PRIVATE story")
    rel = services.original_path(row)
    (here / rel).unlink()
    folder = Acting(drive, lambda: vault.set_nsfw(row.entry_id, mode=PRIVATE, nsfw=True, now=T0))
    monkeypatch.setattr(adapters, "media_folder", lambda: folder)
    assert _mend(mode=PUBLIC) == {row.pk: Outcome.FINE}
    assert not (here / rel).exists()


def test_a_delete_during_a_repair_still_clears_the_files(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delete falls between the last question about the row and the write."""
    row = _add()
    rel = services.original_path(row)
    (drive / rel).unlink()

    class Late(adapters.MediaFolder):
        def write_new(self, name: str, data: bytes) -> None:
            _purge(row)
            super().write_new(name, data)

    monkeypatch.setattr(adapters, "media_folder", lambda: Late(drive))
    _mend()
    assert (drive / rel).exists()
    sync.push(now=T0)
    services.delete_files_of_deleted(now=T0 + 30 * DAY)
    assert _files(drive) == {}
    assert _files(here) == {}


def test_the_folder_chosen_now_is_written_to(
    drive: Path, here: Path, settings: Any, tmp_path: Path
) -> None:
    row, other = _add(), _add(color="blue")
    for picture in (row, other):
        (drive / services.original_path(picture)).unlink()
    moved = tmp_path / "moved"
    moved.mkdir()
    steps = repair(mode=PRIVATE)
    first = next(steps)
    settings.SYNC_DIR = moved
    rest = list(steps)
    assert [step.outcome for step in (first, *rest)] == [Outcome.MENDED] * 2
    done_first, done_last = first.media_id, rest[-1].media_id
    by_id = {picture.pk: services.original_path(picture) for picture in (row, other)}
    assert done_first is not None
    assert done_last is not None
    assert (drive / by_id[done_first]).is_file()
    assert not (drive / by_id[done_last]).exists()
    assert _files(moved / "PV-Media").keys() == {by_id[done_last]}


def test_the_folder_gone_stops_the_repair_and_is_never_made_again(
    drive: Path, here: Path, settings: Any
) -> None:
    for color in ("red", "blue"):
        (drive / services.original_path(_add(color=color))).unlink()
    steps = repair(mode=PRIVATE)
    next(steps)
    _lose_folder(settings)
    with pytest.raises(sync.SyncFolderFailed):
        next(steps)
    assert not (Path(settings.DATA_DIR).parent / "gone").exists()


def test_a_file_mended_by_the_other_machine_is_left_alone(drive: Path, here: Path) -> None:
    row = _add()
    rel = services.original_path(row)
    good = (drive / rel).read_bytes()
    (drive / rel).write_bytes(b"synthetic damage")
    [line] = services.quick_look(mode=PRIVATE).lines
    assert line.state is DD
    (drive / rel).write_bytes(good)
    before = _files(drive)
    assert mend_file(line, is_still_shown=lambda: True) is Outcome.FINE
    assert _files(drive) == before


@SMALL
def test_the_folder_is_held_for_one_file_at_a_time(drive: Path, here: Path, small: bool) -> None:
    rows = [_add(color=color) for color in ("red", "blue")]
    for row in rows:
        (drive / _path(row, small=small)).unlink()

    class Asking(adapters.MediaFolder):
        def write_new(self, rel: str, data: bytes) -> None:
            with pytest.raises(sync.SyncBusy), changing_folder():
                raise AssertionError("the folder was changed during a write")
            super().write_new(rel, data)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "media_folder", lambda: Asking(drive))
        for step in repair(mode=PRIVATE):
            assert step.outcome is Outcome.MENDED
            with changing_folder():
                pass  # free again between two files


# --- what cannot be written -------------------------------------------------------------------


@pytest.mark.parametrize("wrong", ["missing there", "damaged there", "missing here"])
def test_a_failed_write_leaves_the_old_file_whole_and_goes_on(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, wrong: str,
) -> None:  # fmt: skip
    rows = [_add(color=color) for color in ("red", "blue")]
    for row in rows:
        rel = services.original_path(row)
        if wrong == "missing here":
            (here / rel).unlink()
        elif wrong == "missing there":
            (drive / rel).unlink()
        else:
            (drive / rel).write_bytes(b"synthetic damage")
    before = _files(here), _files(drive)

    def full_disk(descriptor: int) -> None:
        raise OSError(28, "synthetic full disk")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", full_disk)
        with caplog.at_level(logging.INFO):
            assert _mend() == {row.pk: Outcome.NOT_MENDED for row in rows}
    assert (_files(here), _files(drive)) == before  # no half-written file either
    assert str(rows[0].pk) in caplog.text
    assert "OSError" in caplog.text
    assert "full disk" not in caplog.text
    assert _mend() == {row.pk: Outcome.MENDED for row in rows}


def test_without_room_nothing_is_downloaded_and_drive_is_still_mended(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_here, not_there = _add(), _add(color="blue")
    (here / services.original_path(not_here)).unlink()
    (drive / services.original_path(not_there)).unlink()
    monkeypatch.setattr(adapters, "free_bytes", lambda path: 0)
    monkeypatch.setattr(adapters, "media_folder", lambda: Unreadable(drive))
    assert _mend() == {not_here.pk: Outcome.NO_ROOM, not_there.pk: Outcome.MENDED}
    assert not (here / services.original_path(not_here)).exists()


def test_an_unreadable_file_on_drive_is_no_damaged_one(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google Drive that cannot fetch a file now: only a file that was read is replaced."""
    row = _add()
    (drive / services.original_path(row)).write_bytes(b"synthetic damage")

    class Offline(adapters.MediaFolder):
        def read(self, rel: str) -> bytes:
            raise OSError("synthetic offline")

    monkeypatch.setattr(adapters, "media_folder", lambda: Offline(drive))
    before = _files(drive)
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert _files(drive) == before


def test_a_copy_here_that_the_disk_cannot_read_is_damaged(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _add()
    rel = services.original_path(row)

    class Worn(adapters.LocalPictures):
        def read(self, name: str) -> bytes:
            if name == rel:
                raise OSError("synthetic bad sector")
            return super().read(name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "local_pictures", lambda: Worn(here))
        _check_all()
        assert _found() == {rel: DH}
        assert _mend() == {row.pk: Outcome.MENDED}
    assert _found() == {}


# --- names that are no picture ----------------------------------------------------------------


def test_strange_names_and_folders_are_never_read_or_written(drive: Path, here: Path) -> None:
    row = _add()
    original, small = services.original_path(row), services.small_path(row)
    for root in (here, drive):
        (root / "2026-12" / "notes.txt").write_bytes(b"synthetic")
        (root / "2026-13").mkdir()
        (root / "2026-13" / Path(original).name).write_bytes(b"synthetic")
        (root / "loose.age").write_bytes(b"synthetic")
    (drive / original).unlink()
    (drive / original).mkdir()  # a folder with a picture's name
    (here / small).unlink()
    (here / small).mkdir()
    before = _files(here), _files(drive)
    assert _found() == {original: MD, small: MH}
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert (_files(here), _files(drive)) == before
    assert (drive / original).is_dir()
    assert (here / small).is_dir()


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this Windows account may not make links")


@pytest.mark.parametrize("home", list(Home))
def test_a_link_is_never_read_or_written(drive: Path, here: Path, home: Home) -> None:
    row = _add()
    rel = services.original_path(row)
    root = here if home is Home.HERE else drive
    outside = drive.parent / "outside.bin"
    outside.write_bytes((root / rel).read_bytes())
    (root / rel).unlink()
    _link(root / rel, outside)
    assert _found() == {rel: MH if home is Home.HERE else MD}
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert (root / rel).is_symlink()


@pytest.mark.parametrize("home", list(Home))
def test_a_month_folder_that_is_a_junction_is_never_read_or_written(
    drive: Path, here: Path, tmp_path: Path, home: Home
) -> None:
    """A link to a folder that every Windows account may make."""
    winapi = pytest.importorskip("_winapi")  # Windows only
    row = _add()
    original, small = services.original_path(row), services.small_path(row)
    root = here if home is Home.HERE else drive
    month, outside = (root / original).parent, tmp_path / "outside"
    month.rename(outside)
    winapi.CreateJunction(str(outside), str(month))
    (outside / Path(original).name).unlink()  # what a repair would write there
    before = _files(outside)
    state = MH if home is Home.HERE else MD
    assert _found() == {original: state, small: state}
    assert _mend() == {row.pk: Outcome.NOT_MENDED}
    assert _files(outside) == before


def test_replace_takes_only_a_picture_file_that_is_there(drive: Path, settings: Any) -> None:
    row = _add()
    folder, rel = adapters.media_folder(), services.original_path(row)
    for name in ("../outside.age", "2026-12/notes.txt", "2026-13/" + Path(rel).name, rel.upper()):
        with pytest.raises(ValueError, match="picture"):
            folder.replace(name, b"sealed")
    with pytest.raises(FileNotFoundError):
        folder.replace(f"2026-12/{new_id()}.age", b"sealed")
    folder_name = f"2026-12/{new_id()}.age"
    (drive / folder_name).mkdir()
    with pytest.raises(IsADirectoryError):
        folder.replace(folder_name, b"sealed")
    folder.replace(rel, b"sealed")
    assert (drive / rel).read_bytes() == b"sealed"
    assert list(drive.rglob("*.tmp")) == []
    _lose_folder(settings)
    with pytest.raises(sync.SyncFolderFailed):
        folder.replace(rel, b"again")
    assert (drive / rel).read_bytes() == b"sealed"


def test_the_logs_of_a_repair_hold_ids_only(
    drive: Path, here: Path, caplog: pytest.LogCaptureFixture
) -> None:
    row = _add("Synthetic CANARY-PRIVATE story", nsfw=True)
    (drive / services.original_path(row)).write_bytes(b"synthetic damage")
    (here / services.original_path(row)).write_bytes(b"synthetic damage here")
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        _check_all()
        _mend()
    logged = [r.getMessage() for r in caplog.records if r.name.startswith("media")]
    assert logged
    for text in logged:
        assert str(row.pk) in text
        assert "CANARY" not in text
        assert str(drive.parent) not in text


def test_the_thorough_check_counts_every_picture_and_skips_what_is_not_here(
    drive: Path, here: Path
) -> None:
    rows = [_add(color=color) for color in ("red", "blue", "green")]
    drop_copies()
    services.read_picture(rows[0].pk, mode=PRIVATE, small=False)  # kept again
    steps = list(check.check_all())
    assert [(step.done, step.total) for step in steps] == [(1, 3), (2, 3), (3, 3)]
    assert Counter(_found().values()) == {MH: 5}
