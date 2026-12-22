"""Sync keys: read the union of Credential Manager and key files, repair missing copies,
and seal/open without exposing raw keys to callers (docs/modules/sync.md → The key (S5a))."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync import keys as sync_keys
from apps.sync.models import Machine

logger = logging.getLogger("sync.secrets")


class SyncError(Exception):
    public_message = "Đồng bộ chưa xong."


class NotSetUp(SyncError):
    public_message = "Máy này chưa bật đồng bộ: bấm “Bật đồng bộ” ở trang Đồng bộ."


class SyncFolderFailed(SyncError):
    public_message = "Không đọc hoặc ghi được thư mục đồng bộ."


class SecretCannotOpen(SyncError):
    public_message = "Không mở được tệp bằng các chìa khóa đồng bộ đang có."


@dataclass(frozen=True)
class Keys:
    ring: str = field(repr=False)
    sealing: str | None = field(repr=False)


@dataclass(frozen=True)
class KeySources:
    base: Path | None
    ring_keys: list[str] = field(repr=False)
    file_keys: set[str] = field(repr=False)
    folder_readable: bool

    @sensitive_variables()
    def to_keys(self) -> Keys | None:
        all_keys = sync_keys.ordered([*self.ring_keys, *self.file_keys])
        if not all_keys:
            return None
        if self.base is None:
            sealing: str | None = all_keys[0]
        else:
            backed = sync_keys.ordered(self.file_keys)
            sealing = backed[0] if backed else None
        return Keys(ring=sync_keys.ring_text(all_keys), sealing=sealing)


@sensitive_variables()
def read_key_sources() -> KeySources:
    """Read Credential Manager lines and readable key files once without writing anything."""
    raw = adapters.keys.get()
    ring_keys = sync_keys.ring_lines(raw) if raw is not None else []
    base = adapters.sync_base_dir()
    if base is None:
        return KeySources(base=None, ring_keys=ring_keys, file_keys=set(), folder_readable=False)
    try:
        texts = adapters.key_file_texts(base)
    except OSError:
        return KeySources(base=base, ring_keys=ring_keys, file_keys=set(), folder_readable=False)
    file_keys = {key for text in texts for key in sync_keys.keys_in_file(text)}
    return KeySources(base=base, ring_keys=ring_keys, file_keys=file_keys, folder_readable=True)


@sensitive_variables()
def _desired_ring(ring_keys: list[str], file_key_set: set[str]) -> list[str]:
    """Keep any unbacked ring lines (so no key is lost) plus the oldest backed keys up to 15."""
    ring_only = sync_keys.ordered(key for key in ring_keys if key not in file_key_set)
    backed = sync_keys.ordered(file_key_set)
    slots = max(0, sync_keys.MAX_RING_KEYS - len(ring_only))
    return sync_keys.ordered([*ring_only, *backed[:slots]])


@sensitive_variables()
def store_ring(ring_keys: list[str], file_key_set: set[str]) -> None:
    """Rewrite Credential Manager when the stored ring differs; log failures without any key."""
    desired = _desired_ring(ring_keys, file_key_set)
    if not desired or desired == ring_keys:
        return
    try:
        adapters.keys.set(sync_keys.ring_text(desired))
    except adapters.KeyStoreError:
        logger.warning("could not update sync key ring")


@sensitive_variables()
def known_keys() -> Keys | None:
    """Read-only union of Credential Manager and readable key files, ordered."""
    return read_key_sources().to_keys()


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
            if sync_keys.is_generated(key) and key not in file_keys:
                try:
                    adapters.write_key_file(
                        sources.base,
                        sync_keys.key_file_name(key),
                        sync_keys.key_file_text(key),
                    )
                except OSError:
                    logger.warning("could not write sync key file")
                else:
                    file_keys.add(key)
        store_ring(sources.ring_keys, file_keys)
    return KeySources(
        base=sources.base,
        ring_keys=sources.ring_keys,
        file_keys=file_keys,
        folder_readable=True,
    ).to_keys()


def machine_key_id() -> UUID:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    return machine.machine_id


@sensitive_variables()
def _credentials() -> tuple[Machine, Keys]:
    machine = Machine.objects.first()
    loaded = load_keys()
    if machine is None or loaded is None:
        raise NotSetUp
    return machine, loaded


@sensitive_variables()
def seal_secret(data: bytes) -> bytes:
    from apps.sync.services.transfer import check_sealing_passphrase

    machine, loaded = _credentials()
    check_sealing_passphrase(machine, secret=loaded.ring)
    if loaded.sealing is None:
        raise SyncFolderFailed
    return adapters.seal(data, loaded.sealing)


@sensitive_variables()
def open_secret(data: bytes) -> bytes:
    _, loaded = _credentials()
    try:
        return adapters.unseal(data, loaded.ring)
    except adapters.CannotOpen:
        raise SecretCannotOpen from None
