"""Sync keys: read the union of Credential Manager and key files, repair missing copies,
and seal/open without exposing raw keys to callers (docs/modules/sync.md → The key (S5a))."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync import keys as sync_keys
from apps.sync.models import Machine
from shared.sealing import CannotOpen

logger = logging.getLogger("sync.secrets")


class SyncError(Exception):
    public_message = "Đồng bộ chưa xong."


class NotSetUp(SyncError):
    public_message = "Máy này chưa bật đồng bộ: bấm “Bật đồng bộ” ở trang Đồng bộ."


class KeysNotFound(NotSetUp):
    """A machine that is set up and finds no key anywhere: its page has no button to turn sync
    on."""

    public_message = (
        "Chưa thấy chìa khóa đồng bộ của máy này. Mở Google Drive, đợi nó tải xong rồi thử lại; "
        "nếu vẫn thiếu, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
    )


class SyncFolderFailed(SyncError):
    public_message = "Không đọc hoặc ghi được thư mục đồng bộ."


class SecretCannotOpen(SyncError):
    public_message = "Không mở được tệp bằng các chìa khóa đồng bộ đang có."


@contextmanager
def folder_errors() -> Iterator[None]:
    """Any `OSError` of the sync folder is the one fixed error: its own text holds the path."""
    try:
        yield
    except OSError:
        raise SyncFolderFailed from None


@dataclass(frozen=True)
class Keys:
    ring: str = field(repr=False)
    sealing: str | None = field(repr=False)


@dataclass(frozen=True)
class KeySources:
    base: Path | None  # None: no folder chosen, or not known (then not readable either)
    stored: str = field(repr=False)  # the whole text in Credential Manager; "" for none
    ring_keys: list[str] = field(repr=False)
    file_keys: set[str] = field(repr=False)
    folder_readable: bool  # False only when a folder failed to read, never for "none chosen"
    is_complete: bool  # False when the folder or a key file in it failed to read

    @sensitive_variables()
    def to_keys(self) -> Keys | None:
        all_keys = sync_keys.ordered([*self.ring_keys, *self.file_keys])
        if not all_keys:
            return None
        if self.base is None and self.folder_readable:
            sealing: str | None = all_keys[0]
        else:
            backed = sync_keys.ordered(self.file_keys)
            sealing = backed[0] if backed else None
        return Keys(ring=sync_keys.ring_text(all_keys), sealing=sealing)


@sensitive_variables()
def read_key_sources(base: Path | None = None) -> KeySources:
    """Read the keys in Credential Manager and the key files of `base` (by default the folder in
    use) once, without writing anything. A folder that is gone or unreadable gives no key to
    seal with; the ring still opens."""
    stored = adapters.keys.get() or ""
    ring_keys = sync_keys.ring_lines(stored)
    try:
        if base is None:
            base = adapters.sync_base_dir()
        texts, is_complete = ([], True) if base is None else adapters.read_key_files(base)
    except OSError:
        return KeySources(
            base=base,
            stored=stored,
            ring_keys=ring_keys,
            file_keys=set(),
            folder_readable=False,
            is_complete=False,
        )
    return KeySources(
        base=base,
        stored=stored,
        ring_keys=ring_keys,
        file_keys={key for text in texts for key in sync_keys.keys_in_file(text)},
        folder_readable=True,
        is_complete=is_complete,
    )


@sensitive_variables()
def _desired_ring(ring_keys: list[str], file_key_set: set[str]) -> list[str]:
    """Keep any unbacked ring key (so none is lost) plus the oldest backed ones that fit."""
    ring_only = sync_keys.ordered(key for key in ring_keys if key not in file_key_set)
    backed = sync_keys.ordered(file_key_set)
    slots = max(0, sync_keys.MAX_RING_KEYS - len(ring_only))
    return sync_keys.ordered([*ring_only, *backed[:slots]])


@sensitive_variables()
def store_ring(sources: KeySources, file_key_set: set[str]) -> None:
    """Rewrite Credential Manager when the text read from it differs, an ignored line included;
    log failures without any key. It is not read again: a key that another sync stored since then
    would look like a difference, and be removed."""
    desired = sync_keys.ring_text(_desired_ring(sources.ring_keys, file_key_set))
    if not desired or desired == sources.stored:
        return
    try:
        adapters.keys.set(desired)
    except adapters.KeyStoreError:
        logger.warning("could not update sync key ring")


@sensitive_variables()
def load_keys() -> Keys | None:
    """Read known keys and, once a Machine exists, repair missing key files and the ring."""
    sources = read_key_sources()
    if sources.base is None or not sources.folder_readable:
        return sources.to_keys()
    if not sources.ring_keys and not sources.file_keys:
        return None
    file_keys = set(sources.file_keys)
    if Machine.objects.exists():
        for key in sync_keys.ordered(sources.ring_keys):
            if key not in file_keys:
                try:
                    adapters.require_kept_base(sources.base)
                    adapters.write_key_file(sources.base, key)
                except OSError:
                    logger.warning("could not write sync key file")
                else:
                    file_keys.add(key)
        store_ring(sources, file_keys)
    return replace(sources, file_keys=file_keys).to_keys()


@sensitive_variables()
def require_keys() -> Keys:
    """The keys of a machine that is set up, or why there are none: a folder or a key file
    that could not be read is the folder error, never "not set up"."""
    loaded = load_keys()
    if loaded is not None:
        return loaded
    if not read_key_sources().is_complete:
        raise SyncFolderFailed
    raise KeysNotFound if Machine.objects.exists() else NotSetUp


def machine_key_id() -> UUID:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    return machine.machine_id


@sensitive_variables()
def _credentials() -> tuple[Machine, Keys]:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    return machine, require_keys()


@sensitive_variables()
def seal_secret(data: bytes) -> bytes:
    from apps.sync.services.transfer import check_sealing_passphrase

    machine, loaded = _credentials()
    check_sealing_passphrase(machine, secret=loaded.ring)
    if loaded.sealing is None:
        raise SyncFolderFailed
    return adapters.seal(data, loaded.sealing)


@sensitive_variables()
def _opened_with(data: bytes, ring: str) -> bytes | None:
    try:
        return adapters.unseal(data, ring)
    except CannotOpen:
        return None


@sensitive_variables()
def open_secret(data: bytes) -> bytes:
    """Open with this machine's own keys, and read the sync folder only when none of them does:
    a stalled Google Drive never holds up what this machine can open. It writes nothing; every
    sync and backup repairs the ring and the key files (`load_keys`)."""
    if not Machine.objects.exists():
        raise NotSetUp
    opened = _opened_with(data, adapters.keys.get() or "")
    if opened is not None:
        return opened
    sources = read_key_sources()
    if not sources.ring_keys and not sources.file_keys:
        raise KeysNotFound if sources.is_complete else SyncFolderFailed
    opened = _opened_with(data, sync_keys.ring_text(sync_keys.ordered(sources.file_keys)))
    if opened is None:
        raise SecretCannotOpen
    return opened
