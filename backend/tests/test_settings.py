from pathlib import Path

import pytest
from django.conf import settings

from config import env


def test_tests_never_use_the_real_data_dir() -> None:
    assert Path(settings.DATA_DIR).name.startswith("pv-test-")
    assert "PersonalVault" not in str(settings.DATABASES["default"]["NAME"])


def test_app_is_local_only_and_not_in_debug() -> None:
    # The Django test runner appends "testserver"; nothing else may be allowed.
    assert set(settings.ALLOWED_HOSTS) - {"testserver"} == {"127.0.0.1", "localhost"}
    assert settings.DEBUG is False
    assert settings.SESSION_COOKIE_HTTPONLY is True


def test_read_dotenv_parses_key_values_and_skips_comments(tmp_path: Path) -> None:
    dotenv = tmp_path / "sample.env"
    dotenv.write_text("# comment\n\nA=1\nB = 'two'\nbroken line\n", encoding="utf-8")
    assert env.read_dotenv(dotenv) == {"A": "1", "B": "two"}
    assert env.read_dotenv(tmp_path / "missing") == {}


def test_secret_key_is_created_once_and_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PV_SECRET_KEY", raising=False)
    first = env.load_or_create_secret_key(tmp_path / "data")
    assert len(first) >= 50
    assert env.load_or_create_secret_key(tmp_path / "data") == first


def test_secret_key_from_environment_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PV_SECRET_KEY", "from-env")
    assert env.load_or_create_secret_key(tmp_path) == "from-env"
    assert not (tmp_path / env.SIGNING_KEY_FILENAME).exists()
