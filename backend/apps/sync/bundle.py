"""The bundle file, format version 2 (docs/modules/sync.md → Slice 8): age passphrase
encryption of gzip of UTF-8 JSON. Made and read in memory only: no plain file is ever
written. Errors are fixed texts, never a value or the passphrase; the secret and the
plain text are hidden from Django's error pages (`sensitive_variables`)."""

from __future__ import annotations

import gzip
import json
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.models import MACHINE_NAME_PATTERN

FORMAT, VERSION = "pv-sync", 2
MACHINE_FORMAT, MACHINE_VERSION = "pv-sync-machine", 1

# File names in the sync folder (slice 3): a bundle, `desktop-000042.age`; a machine
# file, `desktop.machine.age`. Anything else is never opened.
_NAME = rf"(?P<machine>{MACHINE_NAME_PATTERN})"
_BUNDLE_FILE = re.compile(_NAME + r"-(?P<sequence>[0-9]{6,})\.age")
_MACHINE_FILE = re.compile(_NAME + r"\.machine\.age")


class BundleError(Exception):
    public_message = "This bundle cannot be used."


class UnreadableBundle(BundleError):
    public_message = "This bundle cannot be opened: another passphrase, or a damaged file."


class UnknownBundleFormat(BundleError):
    public_message = "This file is not a sync bundle this app knows."


class NewerSchema(BundleError):
    public_message = "This bundle was made by a newer version of the app: update this one first."


@dataclass(frozen=True)
class Bundle:
    machine: str
    sequence: int
    created_at: str
    schema: dict[str, str]
    changes: list[dict[str, Any]] = field(repr=False)  # plain records
    gives_up: int | None
    asks: dict[str, int]


def bundle_file_name(machine: str, sequence: int) -> str:
    return f"{machine}-{sequence:06d}.age"


def machine_file_name(machine: str) -> str:
    return f"{machine}.machine.age"


def parse_bundle_file_name(name: str) -> tuple[str, int] | None:
    """(machine, sequence) of a bundle file name written by this app, else None."""
    match = _BUNDLE_FILE.fullmatch(name)
    if match is None:
        return None
    machine, sequence = match["machine"], int(match["sequence"])
    # One spelling per number: `desktop-0000042.age` is not bundle 42.
    return (machine, sequence) if bundle_file_name(machine, sequence) == name else None


def parse_machine_file_name(name: str) -> str | None:
    match = _MACHINE_FILE.fullmatch(name)
    return None if match is None else match["machine"]


def encode(value: object) -> object:
    """JSON for values Django stores: ids and decimals as text, times as ISO 8601."""
    if isinstance(value, UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def _our_apps() -> set[str]:
    return {c.label for c in django_apps.get_app_configs() if c.name.startswith("apps.")}


def _applied() -> set[tuple[str, str]]:
    return set(MigrationRecorder(connection).applied_migrations())


def local_schema() -> dict[str, str]:
    """Each app's latest applied migration."""
    latest: dict[str, str] = {}
    ours = _our_apps()
    for app, name in _applied():
        if app in ours and name > latest.get(app, ""):
            latest[app] = name
    return latest


@sensitive_variables()  # every local: the secret and plain records
def make_bundle(
    changes: Sequence[dict[str, Any]],
    *,
    machine: str,
    sequence: int,
    now: datetime,
    secret: str,
    gives_up: int | None = None,
    asks: dict[str, int] | None = None,
) -> bytes:
    payload = {
        "format": FORMAT,
        "version": VERSION,
        "machine": machine,
        "sequence": sequence,
        "created_at": now.astimezone(UTC).isoformat(),
        "schema": local_schema(),
        "changes": list(changes),
        "gives_up": gives_up,
        "asks": {} if asks is None else asks,
    }
    text = json.dumps(payload, default=encode, ensure_ascii=False, separators=(",", ":"))
    return adapters.seal(gzip.compress(text.encode("utf-8")), secret)


def _shape_ok(payload: dict[str, Any]) -> bool:
    schema = payload.get("schema")
    return (
        isinstance(payload.get("machine"), str)
        and type(payload.get("sequence")) is int
        and isinstance(payload.get("created_at"), str)
        and isinstance(payload.get("changes"), list)
        and isinstance(schema, dict)
        and all(isinstance(k, str) and isinstance(v, str) for k, v in schema.items())
    )


def _recovery_header_ok(payload: dict[str, Any]) -> bool:
    if "gives_up" not in payload:
        return False
    gives_up, asks = payload["gives_up"], payload.get("asks")
    return (
        (gives_up is None or (type(gives_up) is int and 1 <= gives_up < payload["sequence"]))
        and isinstance(asks, dict)
        and all(
            re.fullmatch(MACHINE_NAME_PATTERN, name) and type(number) is int and number >= 1
            for name, number in asks.items()
        )
    )


@sensitive_variables()
def read_bundle(data: bytes, *, secret: str) -> Bundle:
    payload = _open(data, secret)
    if not isinstance(payload, dict):
        raise UnreadableBundle
    if payload.get("format") != FORMAT or payload.get("version") != VERSION:
        raise UnknownBundleFormat
    if not _shape_ok(payload) or not _recovery_header_ok(payload):
        raise UnknownBundleFormat
    # The same source as the sender's: what this database has applied, not the files on
    # disk (new code not migrated yet would otherwise accept a bundle it cannot hold).
    if not set(payload["schema"].items()) <= _applied():
        raise NewerSchema
    return Bundle(
        machine=payload["machine"],
        sequence=payload["sequence"],
        created_at=payload["created_at"],
        schema=payload["schema"],
        changes=payload["changes"],
        gives_up=payload["gives_up"],
        asks=payload["asks"],
    )


def _open(data: bytes, secret: str) -> object:
    try:
        return json.loads(gzip.decompress(adapters.unseal(data, secret)).decode("utf-8"))
    except adapters.CannotOpen, OSError, EOFError, zlib.error, ValueError, RecursionError:
        raise UnreadableBundle from None


@sensitive_variables("secret")
def make_machine_file(*, machine: str, machine_id: UUID, secret: str) -> bytes:
    """This machine's name and random id, sealed: whoever opens it shares the passphrase."""
    payload = {
        "format": MACHINE_FORMAT,
        "version": MACHINE_VERSION,
        "machine": machine,
        "machine_id": str(machine_id),
    }
    return adapters.seal(gzip.compress(json.dumps(payload).encode("utf-8")), secret)


@sensitive_variables("secret")
def read_machine_file(data: bytes, *, secret: str) -> tuple[str, UUID]:
    """(machine, machine_id), or UnreadableBundle / UnknownBundleFormat."""
    payload = _open(data, secret)
    if not isinstance(payload, dict):
        raise UnreadableBundle
    if payload.get("format") != MACHINE_FORMAT or payload.get("version") != MACHINE_VERSION:
        raise UnknownBundleFormat
    machine, machine_id = payload.get("machine"), payload.get("machine_id")
    if not isinstance(machine, str) or not isinstance(machine_id, str):
        raise UnknownBundleFormat
    try:
        return machine, UUID(machine_id)
    except ValueError:
        raise UnknownBundleFormat from None
