"""Use the machine's sync passphrase without giving it to callers."""

from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.models import Machine
from apps.sync.services.transfer import NotSetUp, SyncError, check_sealing_passphrase


class SecretCannotOpen(SyncError):
    public_message = "Không mở được tệp bằng passphrase đồng bộ hiện tại."


def machine_key_id() -> UUID:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    return machine.machine_id


@sensitive_variables()
def _credentials() -> tuple[Machine, str]:
    machine = Machine.objects.first()
    secret = adapters.keys.get()
    if machine is None or secret is None:
        raise NotSetUp
    return machine, secret


@sensitive_variables()
def seal_secret(data: bytes) -> bytes:
    machine, secret = _credentials()
    check_sealing_passphrase(machine, secret=secret)
    return adapters.seal(data, secret)


@sensitive_variables()
def open_secret(data: bytes) -> bytes:
    _, secret = _credentials()
    try:
        return adapters.unseal(data, secret)
    except adapters.CannotOpen:
        raise SecretCannotOpen from None
