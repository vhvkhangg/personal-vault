"""The bundle file, format version 1 (docs/modules/sync.md → Slice 2): age passphrase
encryption of gzip of UTF-8 JSON. Made and read in memory only: no plain file is ever
written. Errors are fixed texts, never a value or the passphrase; the secret and the
plain text are hidden from Django's error pages (`sensitive_variables`)."""

from __future__ import annotations

import gzip
import json
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters

FORMAT, VERSION = "pv-sync", 1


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
    changes: list[dict[str, Any]]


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
    changes: Sequence[dict[str, Any]], *, machine: str, sequence: int, now: datetime, secret: str
) -> bytes:
    payload = {
        "format": FORMAT,
        "version": VERSION,
        "machine": machine,
        "sequence": sequence,
        "created_at": now.astimezone(UTC).isoformat(),
        "schema": local_schema(),
        "changes": list(changes),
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


@sensitive_variables()
def read_bundle(data: bytes, *, secret: str) -> Bundle:
    try:
        payload = json.loads(gzip.decompress(adapters.unseal(data, secret)).decode("utf-8"))
    except adapters.CannotOpen, OSError, EOFError, zlib.error, ValueError, RecursionError:
        raise UnreadableBundle from None
    if not isinstance(payload, dict):
        raise UnreadableBundle
    if payload.get("format") != FORMAT or payload.get("version") != VERSION:
        raise UnknownBundleFormat
    if not _shape_ok(payload):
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
    )
