import importlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

from config import env
from shared.sync_folder import SYNC_FOLDER_FILENAME, write_sync_folder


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


def test_the_restore_server_uses_the_real_data_without_sync_login_or_the_apps_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PV_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PV_SECRET_KEY", "prod-settings-test")
    for name in ("prod", "prod_restore"):
        monkeypatch.delitem(sys.modules, f"config.settings.{name}", raising=False)
    restore = importlib.import_module("config.settings.prod_restore")
    assert Path(restore.DATA_DIR) == tmp_path
    assert (restore.DEBUG, restore.SYNC_AUTOMATIC) == (False, False)
    assert restore.ALLOWED_HOSTS == ["127.0.0.1", "localhost"]
    assert (restore.ROOT_URLCONF, restore.APPEND_SLASH) == ("config.restore_urls", False)
    assert [path.rsplit(".", 1)[1] for path in restore.MIDDLEWARE] == [
        "SecurityMiddleware",
        "CommonMiddleware",
        "CsrfViewMiddleware",
        "XFrameOptionsMiddleware",
    ]


def test_the_child_that_reads_a_backup_has_nothing_of_the_owners() -> None:
    name = "config.settings.backup_copy"
    copy = importlib.import_module(name)
    assert copy.BACKUP_COPY is True
    database = copy.DATABASES["default"]
    assert database["NAME"] == ":memory:"
    assert "temp_store=MEMORY" in database["OPTIONS"]["init_command"]
    assert "WAL" not in database["OPTIONS"]["init_command"]
    assert not copy.DATA_DIR.exists()
    with pytest.raises(OSError, match=r"."):  # nor can anything make it
        copy.DATA_DIR.mkdir(parents=True)
    assert copy.REAL_DATA_DIR == copy.DATA_DIR
    assert (copy.SYNC_DIR, copy.IDEAVERSE_DIR, copy.OLLAMA_URL) == (None, None, None)
    assert copy.SYNC_KEY_SERVICE == "PersonalVault-unset"
    first = copy.SECRET_KEY
    assert first != importlib.reload(copy).SECRET_KEY  # a random one each time
    # `config.env` reads the owner's dotenv file and knows where their data is.
    code = f"import sys, {name}; print('config.env' in sys.modules)"
    child = subprocess.run(
        [sys.executable, "-c", code],
        cwd=settings.BACKEND_DIR,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert child.stdout.strip() == "False"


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
        "Thư mục đồng bộ (trong file sync-folder.txt) và thư mục dữ liệu (PV_DATA_DIR) không "
        "được trùng hay nằm trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Xóa file "
        "sync-folder.txt trong thư mục dữ liệu, hoặc sửa PV_DATA_DIR trong file .env, rồi mở "
        "lại app."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        env.check_folders_apart(Path(f"{tmp_path}/{data_rel}"), Path(f"{tmp_path}/{sync_rel}"))


def test_check_folders_apart_accepts_siblings_and_missing_sync_folder(tmp_path: Path) -> None:
    env.check_folders_apart(tmp_path / "PV", tmp_path / "PV-Drive")
    env.check_folders_apart(tmp_path / "PV-Drive", tmp_path / "PV")
    env.check_folders_apart(tmp_path / "PV", None)


@pytest.fixture
def real_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary data dir for `prod`, which must make its own secret key there."""
    monkeypatch.setattr(env, "_DOTENV", {})
    monkeypatch.setenv("PV_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("PV_SECRET_KEY", raising=False)
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def _start_prod() -> Any:
    sys.modules.pop("config.settings.prod", None)  # run the file from the top, as a start does
    return importlib.import_module("config.settings.prod")


def test_prod_keeps_no_fixed_sync_folder_and_reads_the_kept_one(
    real_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert env.prod_sync_dir() is None
    write_sync_folder(real_data, real_data.parent / "Drive")
    monkeypatch.setenv("PV_SYNC_DIR", str(real_data.parent / "ignored"))
    assert env.prod_sync_dir() == real_data.parent / "Drive"
    assert _start_prod().SYNC_DIR is None


def test_prod_exits_before_the_secret_key_when_the_folders_overlap(real_data: Path) -> None:
    write_sync_folder(real_data, real_data / "Drive")
    with pytest.raises(SystemExit) as stopped:
        _start_prod()
    assert stopped.value.code == env.FOLDERS_OVERLAP_MESSAGE
    assert not (real_data / env.SIGNING_KEY_FILENAME).exists()


def test_prod_exits_before_the_secret_key_when_the_kept_file_cannot_be_read(
    real_data: Path,
) -> None:
    (real_data / SYNC_FOLDER_FILENAME).mkdir()  # reading a directory is an OSError
    with pytest.raises(SystemExit) as stopped:
        _start_prod()
    assert stopped.value.code == (
        "Không đọc được file sync-folder.txt trong thư mục dữ liệu. Đóng chương trình đang mở "
        "file đó rồi mở lại app."
    )
    assert not (real_data / env.SIGNING_KEY_FILENAME).exists()


@pytest.fixture
def local_app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temporary %LOCALAPPDATA%, where `prod` finds its own folders; never the real one."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(env, "_DOTENV", {})
    for name in ("PV_TRY", "PV_DATA_DIR", "PV_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name in ("prod", "prod_restore"):
        monkeypatch.delitem(sys.modules, f"config.settings.{name}", raising=False)
    return tmp_path


@pytest.mark.parametrize("name", ["prod", "prod_restore"])
def test_a_try_run_has_its_own_data_key_entry_and_drive_whatever_data_dir_is_set(
    local_app_data: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    elsewhere = local_app_data / "elsewhere"
    monkeypatch.setenv("PV_TRY", "1")
    monkeypatch.setenv("PV_DATA_DIR", str(elsewhere))
    monkeypatch.setattr(env, "_DOTENV", {"PV_DATA_DIR": str(elsewhere)})

    started = importlib.import_module(f"config.settings.{name}")

    data = local_app_data / "PersonalVault-try"
    assert data == started.DATA_DIR
    assert started.DATABASES["default"]["NAME"] == data / "vault.sqlite3"
    assert started.SYNC_KEY_SERVICE == "PersonalVault-try"
    assert local_app_data / "PersonalVault-try-drive" == started.STAND_IN_DRIVE
    # Cookies ignore the port: the two apps must not share the name of any.
    assert started.SESSION_COOKIE_NAME == "sessionid-try"
    assert started.CSRF_COOKIE_NAME == "csrftoken-try"
    assert started.MESSAGE_STORAGE == "apps.users.message_storage.PinSessionStorage"
    assert not elsewhere.exists()


@pytest.mark.parametrize("is_try", [True, False])
def test_a_try_run_takes_none_of_the_owners_settings(
    local_app_data: Path, monkeypatch: pytest.MonkeyPatch, is_try: bool
) -> None:
    owners = {"PV_SECRET_KEY": "owners-key", "PV_EMBED_MODEL": "owners-embed"}
    for name, value in owners.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(env, "_DOTENV", owners | {"PV_ANSWER_MODEL": "owners-answer"})
    monkeypatch.delenv("PV_ANSWER_MODEL", raising=False)
    if is_try:
        monkeypatch.setenv("PV_TRY", "1")

    prod = importlib.import_module("config.settings.prod")

    models = (prod.EMBED_MODEL, prod.ANSWER_MODEL)
    key_file = prod.DATA_DIR / env.SIGNING_KEY_FILENAME
    if is_try:
        assert models == ("bge-m3", "qwen3.5:4b")
        assert key_file.read_text(encoding="utf-8") == prod.SECRET_KEY != "owners-key"
    else:
        assert models == ("owners-embed", "owners-answer")
        assert prod.SECRET_KEY == "owners-key"
        assert not key_file.exists()


@pytest.mark.parametrize("name", ["prod", "prod_restore"])
@pytest.mark.parametrize(("switch", "sees_the_vault"), [(None, True), ("1", False)])
def test_a_try_run_has_no_ideaverse_vault_wherever_its_path_is_set(
    local_app_data: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    switch: str | None,
    sees_the_vault: bool,
) -> None:
    notes = local_app_data / "Ideaverse"
    monkeypatch.setenv("IDEAVERSE_PATH", str(notes))
    monkeypatch.setattr(env, "_DOTENV", {"IDEAVERSE_PATH": str(local_app_data / "Notes")})
    if switch is not None:
        monkeypatch.setenv("PV_TRY", switch)

    started = importlib.import_module(f"config.settings.{name}")

    assert (notes if sees_the_vault else None) == started.IDEAVERSE_DIR


@pytest.mark.parametrize(
    ("in_dotenv", "in_environment"), [(None, None), ("1", None), (None, "0"), (None, "true")]
)
def test_only_pv_try_1_in_the_environment_makes_a_try_run(
    local_app_data: Path,
    monkeypatch: pytest.MonkeyPatch,
    in_dotenv: str | None,
    in_environment: str | None,
) -> None:
    if in_dotenv is not None:
        monkeypatch.setattr(env, "_DOTENV", {"PV_TRY": in_dotenv})
    if in_environment is not None:
        monkeypatch.setenv("PV_TRY", in_environment)

    prod = importlib.import_module("config.settings.prod")

    assert local_app_data / "PersonalVault" == prod.DATA_DIR
    assert prod.SYNC_KEY_SERVICE == "PersonalVault"
    assert prod.STAND_IN_DRIVE is None
    assert prod.MESSAGE_STORAGE == "apps.users.message_storage.PinFallbackStorage"
    # Django's own cookie names, as before.
    for name in ("SESSION_COOKIE_NAME", "CSRF_COOKIE_NAME"):
        assert not hasattr(prod, name)


def test_env_uses_stdlib_only_and_prod_checks_folders_before_creating_secret_key() -> None:
    import ast

    config_dir = Path(__file__).resolve().parents[1] / "config"
    # `env` may use the one shared module that is itself standard library only.
    for path, allowed in (
        (config_dir / "env.py", {"shared.sync_folder"}),
        (config_dir.parent / "shared" / "sync_folder.py", set[str]()),
    ):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in sys.stdlib_module_names
            elif isinstance(node, ast.ImportFrom) and node.module:
                known = node.module.split(".")[0] in sys.stdlib_module_names
                assert known or node.module in allowed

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
