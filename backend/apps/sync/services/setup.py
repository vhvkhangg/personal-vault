"""Setting up this machine for sync (docs/modules/sync.md → Slice 2): its name and the
shared passphrase, kept in `adapters.keys`."""

from __future__ import annotations

import re

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.models import MACHINE_NAME_PATTERN, Machine

MACHINE_NAME = re.compile(MACHINE_NAME_PATTERN)
PASSPHRASE_MIN_LENGTH = 12  # owner, 2026-12-01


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


class PassphraseTooShort(SetupError):
    public_message = "Passphrase cần ít nhất 12 ký tự."


def has_machine() -> bool:
    return Machine.objects.exists()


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


@sensitive_variables("secret", "cleaned")
def check_passphrase(secret: str) -> str:
    """The passphrase as kept (NFC), or PassphraseTooShort."""
    cleaned = adapters.normalized(secret)
    if len(cleaned) < PASSPHRASE_MIN_LENGTH:
        raise PassphraseTooShort
    return cleaned


@sensitive_variables("secret")
def set_passphrase(secret: str) -> None:
    """Keep the shared passphrase in the key store; it is never written anywhere else."""
    adapters.keys.set(check_passphrase(secret))
