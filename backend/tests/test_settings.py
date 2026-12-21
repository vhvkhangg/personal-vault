import importlib
from pathlib import Path

import pytest
from django.conf import settings

from config import env


def test_tests_never_use_the_real_data_dir() -> None:
    assert Path(settings.DATA_DIR).name == "pv-test"
    assert "PersonalVault" not in str(settings.DATABASES["default"]["NAME"])


def test_app_is_local_only_and_not_in_debug() -> None:
    # The Django test runner appends "testserver"; nothing else may be allowed.
    assert set(settings.ALLOWED_HOSTS) - {"testserver"} == {"127.0.0.1", "localhost"}
    assert settings.DEBUG is False
    assert settings.SESSION_COOKIE_HTTPONLY is True


def test_prod_settings_disable_debug(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Import prod settings against a temp data dir so the real one is never touched.
    monkeypatch.setenv("PV_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PV_SECRET_KEY", "prod-settings-test")
    prod = importlib.import_module("config.settings.prod")
    prod = importlib.reload(prod)
    assert prod.DEBUG is False
    assert Path(prod.DATA_DIR) == tmp_path
    assert prod.DATABASES["default"]["NAME"] == tmp_path / "vault.sqlite3"


@pytest.mark.parametrize(("embed", "answer"), [(None, None), ("sample-embed", "sample-answer")])
def test_dev_model_settings(
    monkeypatch: pytest.MonkeyPatch, embed: str | None, answer: str | None
) -> None:
    monkeypatch.setenv("PV_SECRET_KEY", "dev-settings-test")
    monkeypatch.setattr(env, "_DOTENV", {})
    for name, value in {"PV_EMBED_MODEL": embed, "PV_ANSWER_MODEL": answer}.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    dev = importlib.reload(importlib.import_module("config.settings.dev"))

    expected = (embed or "bge-m3", answer or "qwen3.5:4b")
    actual = (dev.EMBED_MODEL, dev.ANSWER_MODEL)
    assert actual == expected


def test_read_dotenv_parses_key_values_and_skips_comments(tmp_path: Path) -> None:
    dotenv = tmp_path / "sample.env"
    dotenv.write_text("# comment\n\nA=1\nB = 'two'\nbroken line\n", encoding="utf-8")
    assert env.read_dotenv(dotenv) == {"A": "1", "B": "two"}
    assert env.read_dotenv(tmp_path / "missing") == {}


def test_secret_key_is_created_once_and_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PV_SECRET_KEY", raising=False)
    monkeypatch.setattr(env, "_DOTENV", {})  # the owner's dotenv file must not matter
    first = env.load_or_create_secret_key(tmp_path / "data")
    assert len(first) >= 50
    assert env.load_or_create_secret_key(tmp_path / "data") == first


def test_secret_key_from_environment_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PV_SECRET_KEY", "from-env")
    assert env.load_or_create_secret_key(tmp_path) == "from-env"
    assert not (tmp_path / env.SIGNING_KEY_FILENAME).exists()


@pytest.mark.parametrize(
    ("data_rel", "sync_rel"),
    [
        ("PV", "PV"),  # equal
        ("PV", "pv"),  # another letter case
        ("PV", "PV/"),  # trailing slash
        ("PV", "PV/sub/.."),  # parent-dir segment
        ("PV/a/..", "PV"),  # parent-dir segment on data_dir
        ("PV", "PV/Drive"),  # sync inside data
        ("PV/Data", "PV"),  # data inside sync
        ("PV/Data", "pv/"),  # nested with case difference and trailing slash
    ],
)
def test_check_folders_apart_refuses_equal_or_nested_folders(
    tmp_path: Path, data_rel: str, sync_rel: str
) -> None:
    import re

    expected = (
        "Thư mục đồng bộ (PV_SYNC_DIR) và thư mục dữ liệu (PV_DATA_DIR) không được trùng hay nằm "
        "trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Sửa file .env rồi mở lại app."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        env.check_folders_apart(Path(f"{tmp_path}/{data_rel}"), Path(f"{tmp_path}/{sync_rel}"))


def test_check_folders_apart_accepts_siblings_and_missing_sync_folder(tmp_path: Path) -> None:
    env.check_folders_apart(tmp_path / "PV", tmp_path / "PV-Drive")
    env.check_folders_apart(tmp_path / "PV-Drive", tmp_path / "PV")
    env.check_folders_apart(tmp_path / "PV", None)


def test_env_uses_stdlib_only_and_prod_checks_folders_before_creating_secret_key() -> None:
    import ast
    import sys

    config_dir = Path(__file__).resolve().parents[1] / "config"
    env_tree = ast.parse((config_dir / "env.py").read_text(encoding="utf-8"))
    for node in ast.walk(env_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in sys.stdlib_module_names
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] in sys.stdlib_module_names

    prod_tree = ast.parse((config_dir / "settings" / "prod.py").read_text(encoding="utf-8"))
    check_line: int | None = None
    secret_line: int | None = None
    exits_without_traceback = False
    for node in prod_tree.body:
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "check_folders_apart"
            ):
                check_line = child.lineno
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "load_or_create_secret_key"
            ):
                secret_line = child.lineno
        if isinstance(node, ast.Try) and any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and child.func.attr == "check_folders_apart"
            for child in ast.walk(node)
        ):
            for handler in node.handlers:
                for sub in ast.walk(handler):
                    if (
                        isinstance(sub, ast.Raise)
                        and isinstance(sub.exc, ast.Call)
                        and isinstance(sub.exc.func, ast.Name)
                        and sub.exc.func.id == "SystemExit"
                    ):
                        exits_without_traceback = True
    assert check_line is not None
    assert secret_line is not None
    assert check_line < secret_line
    assert exits_without_traceback
