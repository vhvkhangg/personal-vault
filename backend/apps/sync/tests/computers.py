"""A computer of the owner for tests: its own data dir, settings and key store, and every program
on it a process of its own, started as the scripts start them. Temporary folders only: no child
looks for a real Google Drive or may use another folder than its `drive`."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3]
# Real use with other places: the app keeps the folder itself, and no real Ollama can answer
# (one is set up all the same, as in real use). The computer's own `drive` is all of Google Drive
# it can find, as in a try run.
CHILD_SETTINGS = """
from config.settings.dev import *

STAND_IN_DRIVE = SYNC_DIR
SYNC_DIR = None
OLLAMA_URL = "http://127.0.0.1:0"
"""
CHILD_APP_SETTINGS = """
from child_settings import *

SYNC_AUTOMATIC = True
"""
# As `config/settings/prod_restore.py` lays them over the real ones.
CHILD_RESTORE_SETTINGS = """
from child_app_settings import *
from config.settings.restore_page import *
"""
# Stands in for Windows Credential Manager: one text per service and entry, each in a file here.
CHILD_KEY_STORE = """
from pathlib import Path

from keyring.backend import KeyringBackend


class Keyring(KeyringBackend):
    priority = 1

    def _file(self, service, entry):
        return Path(__file__).with_name(f"{service}--{entry}.key")

    def get_password(self, service, entry):
        file = self._file(service, entry)
        return file.read_text(encoding="utf-8") if file.exists() else None

    def set_password(self, service, entry, text):
        file = self._file(service, entry)
        whole = file.with_suffix(".new")
        whole.write_text(text, encoding="utf-8")
        whole.replace(file)  # a program ended half-way leaves the old text

    def delete_password(self, service, entry):
        self._file(service, entry).unlink()
"""
NO_KEY_STORE = "keyring.backends.null.Keyring"
OWN_KEY_STORE = "child_key_store.Keyring"


@dataclass
class Computer:
    drive: Path
    data: Path
    settings_dir: Path
    key_store: str = NO_KEY_STORE
    backup: str = ""  # the backup in its folder, for a test that made one before the computer

    @property
    def live(self) -> Path:
        return self.data / "vault.sqlite3"

    def kept_keys(self) -> list[str]:
        """Every text in the key store of this computer."""
        return [file.read_text(encoding="utf-8") for file in self.settings_dir.glob("*.key")]

    def _environment(self, settings_module: str) -> dict[str, str]:
        """The dev settings with their places and the key store replaced."""
        return {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": settings_module,
            "PYTHONPATH": os.pathsep.join([str(self.settings_dir), str(BACKEND)]),
            "PYTHONUTF8": "1",
            # Python's compiled files, kept beside the sync folder for the children of one test:
            # where none are written, each child would spend half its time on making them again.
            "PYTHONDONTWRITEBYTECODE": "",
            "PYTHONPYCACHEPREFIX": str(self.drive.with_name("compiled")),
            "PV_TRY": "",  # inherited, it would make the places below count for nothing
            "PV_DEV_DATA_DIR": str(self.data),
            "PV_DEV_SYNC_DIR": str(self.drive),
            "PV_SECRET_KEY": "test-only",
            "IDEAVERSE_PATH": str(self.settings_dir / "vault"),
            "PYTHON_KEYRING_BACKEND": self.key_store,
        }

    def _python(self, *arguments: str, answer: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *arguments],
            env=self._environment("child_settings"),
            cwd=self.settings_dir,
            input=answer,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )

    def run(
        self, command: str, *arguments: str, answer: str = ""
    ) -> subprocess.CompletedProcess[str]:
        """`manage.py <command>`, to its end."""
        return self._python(str(BACKEND / "manage.py"), command, *arguments, answer=answer)

    def run_module(self, module: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        """`python -m <module>`, to its end."""
        return self._python("-m", module, *arguments)

    def start_app(self) -> subprocess.Popen[str]:
        """The app as waitress loads it, with automatic sync; it runs until it is killed."""
        return subprocess.Popen(
            [sys.executable, "-c", "import config.wsgi; print('ready', flush=True); input()"],
            env=self._environment("child_app_settings"),
            cwd=self.settings_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )

    @contextmanager
    def app_running(self) -> Iterator[None]:
        """The app, from the moment it is ready to serve until Windows ends it."""
        app = self.start_app()
        try:
            assert app.stdout is not None
            assert "ready\n" in app.stdout, "the app ended"  # after what migrating says
            yield
        finally:
            app.kill()
            app.communicate(timeout=120)

    def start_restore_server(self, port: int) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-m", "waitress", f"--listen=127.0.0.1:{port}",
             "config.wsgi_restore:application"],
            env=self._environment("child_restore_settings"),
            cwd=self.settings_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        )  # fmt: skip


def new_computer(root: Path, *, drive: Path, key_store: str = NO_KEY_STORE) -> Computer:
    """A computer in the new folder `root` that has never run the app; `drive` is the folder
    Google Drive would show on it."""
    settings_dir, data = root / "child", root / "data"
    settings_dir.mkdir(parents=True)
    data.mkdir()
    for name, text in {
        "child_settings": CHILD_SETTINGS,
        "child_app_settings": CHILD_APP_SETTINGS,
        "child_restore_settings": CHILD_RESTORE_SETTINGS,
        "child_key_store": CHILD_KEY_STORE,
    }.items():
        (settings_dir / f"{name}.py").write_text(text, encoding="utf-8")
    return Computer(drive, data, settings_dir, key_store)
