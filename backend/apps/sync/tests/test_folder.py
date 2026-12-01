"""The sync folder adapter: new files only, written whole, never replaced
(docs/modules/sync.md → Slice 3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.sync.adapters import SyncFolder


def test_a_new_file_is_written_whole_with_no_temporary_file_left(tmp_path: Path) -> None:
    folder = SyncFolder(tmp_path / "PV-Sync")
    folder.write_new("desktop-000001.age", b"sealed")
    assert folder.names() == ["desktop-000001.age"]
    assert folder.read("desktop-000001.age") == b"sealed"


def test_an_existing_file_is_never_replaced(tmp_path: Path) -> None:
    folder = SyncFolder(tmp_path / "PV-Sync")
    folder.write_new("desktop-000001.age", b"first")
    with pytest.raises(FileExistsError):
        folder.write_new("desktop-000001.age", b"second")
    assert folder.read("desktop-000001.age") == b"first"
    assert folder.names() == ["desktop-000001.age"]  # the refused temporary file is gone


def test_a_missing_folder_lists_nothing(tmp_path: Path) -> None:
    assert SyncFolder(tmp_path / "not-yet").names() == []
