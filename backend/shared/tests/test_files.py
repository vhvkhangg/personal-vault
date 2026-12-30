"""`replace_file`: a complete file or the old one, never half of one."""

import os
from pathlib import Path

import pytest

from shared.files import overwrite_file, replace_file


def test_overwriting_makes_no_folder(tmp_path: Path) -> None:
    path = tmp_path / "gone" / "a.age"
    with pytest.raises(FileNotFoundError):
        overwrite_file(path, b"sealed")
    assert list(tmp_path.iterdir()) == []
    path.parent.mkdir()
    path.write_bytes(b"a longer old content")
    overwrite_file(path, b"new")
    assert path.read_bytes() == b"new"
    assert list(path.parent.iterdir()) == [path]


def test_a_new_file_is_written_with_its_folders(tmp_path: Path) -> None:
    path = tmp_path / "media" / "2026-12" / "a.age"
    replace_file(path, b"sealed")
    assert path.read_bytes() == b"sealed"
    assert list(path.parent.iterdir()) == [path]


def test_an_old_file_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "a.age"
    path.write_bytes(b"a longer old content")
    replace_file(path, b"new")
    assert path.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [path]


def test_what_a_killed_app_left_is_overwritten(tmp_path: Path) -> None:
    path, left = tmp_path / "a.age", tmp_path / ".a.age.tmp"
    left.write_bytes(b"half of a much longer content")
    replace_file(path, b"new")
    assert path.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [path]


def test_a_failed_write_leaves_the_old_file_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.age"
    path.write_bytes(b"old")

    def full_disk(descriptor: int) -> None:
        raise OSError("synthetic full disk")

    monkeypatch.setattr(os, "fsync", full_disk)
    with pytest.raises(OSError, match="full disk"):
        replace_file(path, b"new")
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]
