"""Finding Google Drive's folder by name (docs/modules/sync.md → Finding Google Drive).
Temporary folders only: no test looks at a real drive."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.sync import adapters
from apps.sync.tests.fakes import FakeDriveFinder, make_unreadable


def _folders(root: Path, *relative: str) -> None:
    for name in relative:
        (root / name).mkdir(parents=True)


def test_drives_come_in_letter_order_then_home_with_both_names(tmp_path: Path) -> None:
    _folders(tmp_path, "g/My Drive", "h/Drive của tôi", "home/My Drive", "c")
    drives = [tmp_path / "c", tmp_path / "g", tmp_path / "h"]
    assert adapters.drive_candidates(drives, tmp_path / "home") == [
        tmp_path / "g" / "My Drive" / "PersonalVault",
        tmp_path / "h" / "Drive của tôi" / "PersonalVault",
        tmp_path / "home" / "My Drive" / "PersonalVault",
    ]


def test_a_drive_that_already_holds_personalvault_comes_first(tmp_path: Path) -> None:
    _folders(tmp_path, "g/My Drive", "h/My Drive", "home/Drive của tôi/PersonalVault")
    found = adapters.drive_candidates([tmp_path / "g", tmp_path / "h"], tmp_path / "home")
    assert found == [
        tmp_path / "home" / "Drive của tôi" / "PersonalVault",
        tmp_path / "g" / "My Drive" / "PersonalVault",
        tmp_path / "h" / "My Drive" / "PersonalVault",
    ]


def test_looking_creates_nothing_and_a_file_with_the_name_is_no_drive(tmp_path: Path) -> None:
    _folders(tmp_path, "g/My Drive", "h", "home")
    (tmp_path / "h" / "My Drive").write_text("a file", encoding="utf-8")
    before = sorted(tmp_path.rglob("*"))
    found = adapters.drive_candidates([tmp_path / "g", tmp_path / "h"], tmp_path / "home")
    assert found == [tmp_path / "g" / "My Drive" / "PersonalVault"]
    assert sorted(tmp_path.rglob("*")) == before


def test_a_failing_drive_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _folders(tmp_path, "g/My Drive", "h/My Drive", "home")
    make_unreadable(monkeypatch, tmp_path / "g" / "My Drive")
    found = adapters.drive_candidates([tmp_path / "g", tmp_path / "h"], tmp_path / "home")
    assert found == [tmp_path / "h" / "My Drive" / "PersonalVault"]


def test_network_and_cd_drives_are_never_looked_at() -> None:
    kinds = {"C:\\": 3, "D:\\": 5, "E:\\": 2, "N:\\": 4, "G:\\": 3}
    assert adapters.local_drives(["G:\\", "N:\\", "E:\\", "D:\\", "C:\\"], kinds.__getitem__) == [
        Path("C:\\"),
        Path("E:\\"),
        Path("G:\\"),
    ]


def test_with_a_stand_in_drive_no_drive_and_no_home_folder_is_looked_at(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _folders(tmp_path, "stand-in/My Drive")
    settings.STAND_IN_DRIVE = tmp_path / "stand-in"

    def never() -> None:
        pytest.fail("the computer's own drives or home folder were looked at")

    monkeypatch.setattr(os, "listdrives", never, raising=False)
    monkeypatch.setattr(Path, "home", never)

    found = adapters.WindowsDriveFinder().candidates()

    assert found == [tmp_path / "stand-in" / "My Drive" / "PersonalVault"]


def test_every_test_runs_with_a_finder_that_finds_nothing() -> None:
    assert isinstance(adapters.drive_finder, FakeDriveFinder)
    assert adapters.drive_finder.candidates() == []
