"""Turning sync on and naming this machine (docs/modules/sync.md → The key (S5a), Slice 2)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection
from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync import keys as sync_keys
from apps.sync.models import MACHINE_NAME_PATTERN, Machine
from apps.sync.services.secrets import SyncFolderFailed, read_key_sources, store_ring
from apps.sync.services.transfer import (
    IdentityCheckStatus,
    NoSyncFolder,
    OtherMachinePassphrase,
    check_folder_passphrase,
    claimed_machine_names,
)

MACHINE_NAME = re.compile(MACHINE_NAME_PATTERN)


class SetupError(Exception):
    public_message = "Thiết lập đồng bộ không thành công."


class InvalidMachineName(SetupError):
    public_message = (
        "Tên máy dài 1\u201320 ký tự, chỉ gồm a-z, 0-9 và dấu -, bắt đầu bằng chữ hoặc số (ví dụ: "
        "desktop, laptop)."
    )


class MachineNameLocked(SetupError):
    """Bundles already carry the old name; a new one would look like a third machine."""

    public_message = "Máy này đã gửi gói dưới tên hiện tại nên không đổi tên được nữa."


class KeyNotFoundYet(SetupError):
    public_message = (
        "Thư mục đồng bộ đã có dữ liệu nhưng chưa thấy chìa khóa. Google Drive đang tải "
        "thì đợi một lát rồi bấm lại; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia "
        "vào thư mục này."
    )


class FolderUnreadable(SetupError):
    public_message = (
        "Không đọc được thư mục đồng bộ. Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
    )

    def __init__(self, *, machine: str | None = None) -> None:
        if machine is not None:
            self.public_message = (
                f"Chưa đọc được file của máy “{machine}” trong thư mục đồng bộ. "
                "Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
            )
        super().__init__(self.public_message)


def check_machine_name(name: str) -> str:
    if not MACHINE_NAME.fullmatch(name):
        raise InvalidMachineName
    machine = Machine.objects.first()
    if machine is not None and machine.name != name and machine.sequence > 0:
        raise MachineNameLocked
    return name


@transaction.atomic
def set_machine_name(name: str) -> Machine:
    check_machine_name(name)
    machine = Machine.objects.first()
    if machine is None:
        return Machine.objects.create(name=name)
    if machine.name != name:
        machine.name = name
        machine.save(update_fields=["name"])
    return machine


def _propose_name(machine_id: UUID, *, claimed: Collection[str]) -> str:
    prefix = "laptop" if adapters.power.has_battery() else "desktop"
    hex_id = machine_id.hex
    for width in (6, 8):
        candidate = f"{prefix}-{hex_id[:width]}"
        if candidate not in claimed:
            return candidate
    return f"{prefix}-{hex_id[:10]}"


@sensitive_variables()
def turn_on(*, name: str | None = None, now: datetime) -> Machine:
    """Turn sync on: reuse or generate a key, verify folder identities, then save."""
    folder = adapters.sync_folder()
    sources = read_key_sources()
    if sources.base is None or folder is None:
        raise NoSyncFolder

    existing = Machine.objects.first()
    if existing is None and name is not None:
        check_machine_name(name)

    if not sources.folder_readable:
        raise FolderUnreadable
    try:
        claimed = claimed_machine_names(folder)
    except OSError:
        raise FolderUnreadable from None

    file_key_set = set(sources.file_keys)
    keys = sources.to_keys()

    new_key: str | None = None
    if keys is not None and sync_keys.has_generated(sync_keys.ring_lines(keys.ring)):
        check = check_folder_passphrase(keys.ring, folder=folder)
        if check.status is IdentityCheckStatus.CANNOT_OPEN:
            raise OtherMachinePassphrase
        if check.status is IdentityCheckStatus.UNREADABLE:
            raise FolderUnreadable(machine=check.machine)
    else:
        try:
            has_data = adapters.has_sync_data(sources.base)
        except OSError:
            raise FolderUnreadable from None
        if has_data:
            raise KeyNotFoundYet
        new_key = sync_keys.make_key(now)

    # Every check passed: publish a newly generated key file first, then Machine, then ring.
    if new_key is not None:
        try:
            adapters.write_key_file(
                sources.base, sync_keys.key_file_name(new_key), sync_keys.key_file_text(new_key)
            )
        except OSError:
            raise SyncFolderFailed from None
        file_key_set.add(new_key)

    with transaction.atomic():
        machine = Machine.objects.first()
        if machine is None:
            machine_id = uuid.uuid4()
            chosen = name if name is not None else _propose_name(machine_id, claimed=claimed)
            machine = Machine.objects.create(name=chosen, machine_id=machine_id)

    store_ring(sources.ring_keys, file_key_set)
    return machine
