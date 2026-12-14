from pathlib import Path
from typing import Any

import pytest

from apps.media.tests.factories import configure_drive


@pytest.fixture
def drive(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return configure_drive(settings, tmp_path / "drive", monkeypatch)
