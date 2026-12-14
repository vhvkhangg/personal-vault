from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from shared.files import write_new_file


def test_write_new_file_publishes_whole_and_refuses_replacement(tmp_path: Path) -> None:
    target = tmp_path / "month" / "example.age"
    write_new_file(target, b"complete sealed payload")
    with pytest.raises(FileExistsError):
        write_new_file(target, b"different payload")
    assert target.read_bytes() == b"complete sealed payload"
    assert list(target.parent.iterdir()) == [target]


def test_competing_writes_cannot_replace_the_winning_file(tmp_path: Path) -> None:
    target = tmp_path / "same-key.age"
    left, right = b"sealed left" * 1000, b"sealed right" * 1000

    def write(data: bytes) -> bytes | None:
        try:
            write_new_file(target, data)
        except FileExistsError:
            return None
        return data

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [result for result in pool.map(write, (left, right)) if result is not None]
    assert winners == [target.read_bytes()]
    assert list(tmp_path.iterdir()) == [target]
