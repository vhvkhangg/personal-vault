"""Use the machine's sync passphrase without giving it to callers."""

from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.models import Machine
from apps.sync.services.transfer import NotSetUp, SyncError


class SecretCannotOpen(SyncError):
    public_message = "Không mở được tệp bằng passphrase đồng bộ hiện tại."


def machine_key_id() -> UUID:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    return machine.machine_id


@sensitive_variables()
def _passphrase() -> str:
    machine_key_id()
    secret = adapters.keys.get()
    if secret is None:
        raise NotSetUp
    return secret


@sensitive_variables()
def seal_secret(data: bytes) -> bytes:
    return adapters.seal(data, _passphrase())


@sensitive_variables()
def open_secret(data: bytes) -> bytes:
    try:
        return adapters.unseal(data, _passphrase())
    except adapters.CannotOpen:
        raise SecretCannotOpen from None
