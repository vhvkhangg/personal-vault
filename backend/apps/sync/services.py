"""Setting up this machine for sync (docs/modules/sync.md → Slice 2): its name and the
shared passphrase, kept in `adapters.keys`."""

from __future__ import annotations

import re

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.models import MACHINE_NAME_MAX_LENGTH, Machine

MACHINE_NAME = re.compile(rf"[a-z0-9][a-z0-9-]{{0,{MACHINE_NAME_MAX_LENGTH - 1}}}")
PASSPHRASE_MIN_LENGTH = 12  # owner, 2026-12-01


class SetupError(Exception):
    public_message = "Sync setup failed."


class InvalidMachineName(SetupError):
    public_message = (
        "A machine name is 1-20 of a-z, 0-9 and '-', starting with a letter or digit"
        " (e.g. desktop, laptop)."
    )


class MachineNameLocked(SetupError):
    """Bundles already carry the old name; a new one would look like a third machine."""

    public_message = "This machine has sent bundles under its name; it cannot change now."


class PassphraseTooShort(SetupError):
    public_message = "The passphrase needs at least 12 characters."


@transaction.atomic
def set_machine_name(name: str) -> Machine:
    if not MACHINE_NAME.fullmatch(name):
        raise InvalidMachineName
    machine = Machine.objects.first()
    if machine is None:
        return Machine.objects.create(name=name)
    if machine.name != name:
        if machine.sequence > 0:
            raise MachineNameLocked
        machine.name = name
        machine.save(update_fields=["name"])
    return machine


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
