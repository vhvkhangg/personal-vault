from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from shared.files import write_new_file


def test_write_new_file_publishes_whole_and_refuses_replacement(tmp_path: Path) -> None:
    target = tmp_path / "month" / "example.age"
    write_new_file(target, b"complete sealed payload", base=tmp_path)
    with pytest.raises(FileExistsError):
        write_new_file(target, b"different payload", base=tmp_path)
    assert target.read_bytes() == b"complete sealed payload"
    assert list(target.parent.iterdir()) == [target]


def test_competing_writes_cannot_replace_the_winning_file(tmp_path: Path) -> None:
    target = tmp_path / "same-key.age"
    left, right = b"sealed left" * 1000, b"sealed right" * 1000

    def write(data: bytes) -> bytes | None:
        try:
            write_new_file(target, data, base=tmp_path)
        except FileExistsError:
            return None
        return data

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [result for result in pool.map(write, (left, right)) if result is not None]
    assert winners == [target.read_bytes()]
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("rel", ["a.age", "PV-Sync/a.age", "PV-Media/2026-12/a.age"])
def test_only_folders_below_the_base_are_made(tmp_path: Path, rel: str) -> None:
    base = tmp_path / "drive" / "PersonalVault"
    with pytest.raises(FileNotFoundError):
        write_new_file(base / rel, b"sealed", base=base)
    assert list(tmp_path.iterdir()) == []
    base.mkdir(parents=True)
    write_new_file(base / rel, b"sealed", base=base)
    assert (base / rel).read_bytes() == b"sealed"


def test_a_file_outside_the_base_is_a_bug(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="base"):
        write_new_file(tmp_path / "a.age", b"sealed", base=tmp_path / "base")
    assert list(tmp_path.iterdir()) == []
