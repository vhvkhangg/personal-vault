"""The sync folder this computer keeps in its data dir (docs/modules/sync.md → Turning on
from the page (S5b))."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from shared.sync_folder import (
    SYNC_FOLDER_FILENAME,
    folders_overlap,
    is_same_or_inside,
    parse_full_path,
    read_sync_folder,
    same_folder,
    write_sync_folder,
)


def test_the_kept_folder_reads_back_with_vietnamese_and_spaces(tmp_path: Path) -> None:
    chosen = tmp_path / "Drive của tôi" / "Kho riêng"
    write_sync_folder(tmp_path, chosen)
    assert read_sync_folder(tmp_path) == chosen
    assert (tmp_path / SYNC_FOLDER_FILENAME).read_text(encoding="utf-8") == f"{chosen}\n"


def test_a_file_saved_by_notepad_with_a_bom_is_read(tmp_path: Path) -> None:
    chosen = tmp_path / "Drive"
    (tmp_path / SYNC_FOLDER_FILENAME).write_text(f"{chosen}\r\n", encoding="utf-8-sig")
    assert read_sync_folder(tmp_path) == chosen


@pytest.mark.parametrize(
    "raw", [b"", b"\n", b"My Drive\\PersonalVault\n", b"\xff\xfe\x00", b"C:\\a\nC:\\b\n"]
)
def test_an_empty_relative_or_broken_line_means_no_folder(tmp_path: Path, raw: bytes) -> None:
    assert read_sync_folder(tmp_path) is None
    (tmp_path / SYNC_FOLDER_FILENAME).write_bytes(raw)
    assert read_sync_folder(tmp_path) is None


def test_a_file_that_cannot_be_read_surfaces(tmp_path: Path) -> None:
    (tmp_path / SYNC_FOLDER_FILENAME).mkdir()  # reading a directory is an OSError
    with pytest.raises(OSError):  # noqa: PT011 - the type is the rule, its text is Windows'
        read_sync_folder(tmp_path)


def test_a_new_choice_replaces_the_whole_file_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    write_sync_folder(tmp_path, tmp_path / ("long-name" * 5))
    write_sync_folder(tmp_path, tmp_path / "b")
    assert read_sync_folder(tmp_path) == tmp_path / "b"
    assert [path.name for path in tmp_path.iterdir()] == [SYNC_FOLDER_FILENAME]


def test_a_failed_replace_keeps_the_old_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_sync_folder(tmp_path, tmp_path / "a")

    def refuse(self: Path, target: Any) -> Path:
        raise PermissionError("held open")

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError):
        write_sync_folder(tmp_path, tmp_path / "b")
    assert read_sync_folder(tmp_path) == tmp_path / "a"
    assert [path.name for path in tmp_path.iterdir()] == [SYNC_FOLDER_FILENAME]


@pytest.mark.parametrize(
    ("text", "full"),
    [
        ("G:\\My Drive\\PersonalVault", True),
        ("E:/Dong bo", True),
        ("", False),
        ("PersonalVault", False),
        ("G:PersonalVault", False),
        ("\\PersonalVault", False),
        ("G:\\a\tb", False),
        ("G:\\a\x00b", False),
        # `resolve` keeps these prefixes, so nothing would see that they lie in the vault.
        ("\\\\?\\C:\\a", False),
        ("//?/C:/a", False),
        ("\\\\.\\C:\\a", False),
        ("\\\\server\\share\\a", False),
    ],
)
def test_only_a_full_path_without_control_characters_is_accepted(text: str, full: bool) -> None:
    assert parse_full_path(text) == (Path(text) if full else None)


def test_comparing_folders_on_a_failing_disk_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(self: Path, strict: bool = False) -> Path:
        raise OSError(1117, "I/O device error", str(self))

    monkeypatch.setattr(Path, "resolve", failing)
    outer = tmp_path / "PV"
    assert same_folder(outer, tmp_path / "x" / ".." / "pv")
    assert is_same_or_inside(tmp_path / "x" / ".." / "pv" / "Drive", outer)
    assert folders_overlap(outer, tmp_path)
    assert not folders_overlap(outer, tmp_path / "Drive")


@pytest.mark.parametrize("prefix", ["\\\\?\\", "//?/", "\\\\.\\"])
@pytest.mark.parametrize("is_failing", [False, True])
def test_a_long_path_prefix_on_either_side_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str, is_failing: bool
) -> None:
    """`IDEAVERSE_PATH` and `PV_DATA_DIR` are the owner's own text."""
    if is_failing:

        def failing(self: Path, strict: bool = False) -> Path:
            raise OSError(1117, "I/O device error", str(self))

        monkeypatch.setattr(Path, "resolve", failing)
    notes, inside = tmp_path / "Notes", tmp_path / "Notes" / "Sync"
    long_notes, long_inside = Path(f"{prefix}{notes}"), Path(f"{prefix}{inside}")
    assert same_folder(notes, long_notes)
    assert same_folder(long_notes, notes)
    assert is_same_or_inside(inside, long_notes)
    assert is_same_or_inside(long_inside, notes)
    assert folders_overlap(long_notes, inside)
    assert folders_overlap(inside, long_notes)
    assert is_same_or_inside(Path(f"{prefix}{tmp_path}\\x\\..\\Notes\\Sync"), notes)
    assert not folders_overlap(long_notes, tmp_path / "Other")


def test_names_windows_keeps_apart_are_two_folders(tmp_path: Path) -> None:
    assert not same_folder(tmp_path / "Straße", tmp_path / "Strasse")
    assert same_folder(tmp_path / "ĐỒNG BỘ", tmp_path / "đồng bộ")


def test_same_inside_and_overlap_ignore_case_and_parent_segments(tmp_path: Path) -> None:
    outer, inner = tmp_path / "PV", tmp_path / "pv" / "Drive"
    assert same_folder(outer, tmp_path / "x" / ".." / "pv")
    assert not same_folder(outer, inner)
    assert is_same_or_inside(outer, outer)
    assert is_same_or_inside(inner, outer)
    assert not is_same_or_inside(outer, inner)
    assert folders_overlap(outer, inner)
    assert folders_overlap(inner, outer)
    assert not folders_overlap(outer, tmp_path / "PV-Drive")
