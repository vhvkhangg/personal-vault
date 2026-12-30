from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest

from apps.media.services import check, check_run
from apps.media.tests.factories import configure_drive


@pytest.fixture
def drive(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return configure_drive(settings, tmp_path / "drive", monkeypatch)


@pytest.fixture(autouse=True)
def _nothing_checked_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    """ "Kiểm tra ảnh" remembers in memory until the app closes; each test is a new start."""
    monkeypatch.setattr(check, "_verdicts", {})
    monkeypatch.setattr(check_run, "_run", check_run.Run())


@pytest.fixture
def inline(
    monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> Callable[[], AbstractContextManager[Any]]:
    """A block whose end is the end of the request: what it started is then done at once, in
    this thread, by the worker's own code."""
    monkeypatch.setattr(check_run, "_spawn", check_run.work)
    return lambda: django_capture_on_commit_callbacks(execute=True)
