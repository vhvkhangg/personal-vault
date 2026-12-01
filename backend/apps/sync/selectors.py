"""This machine's sync status for admin (docs/modules/sync.md → Slice 2)."""

from __future__ import annotations

from dataclasses import dataclass

from apps.sync import adapters
from apps.sync.models import Machine
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class MachineStatus:
    name: str | None
    passphrase_set: bool
    waiting: int  # changes not sent yet


def _has_passphrase() -> bool:
    return adapters.keys.get() is not None


def machine_status(*, mode: PrivacyMode) -> MachineStatus:
    machine = Machine.objects.first()
    waiting = vault.list_changes(mode=mode).filter(sent_at__isnull=True).count()
    return MachineStatus(
        name=None if machine is None else machine.name,
        passphrase_set=_has_passphrase(),
        waiting=waiting,
    )
