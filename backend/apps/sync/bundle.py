"""The bundle file, format version 1 (docs/modules/sync.md → Slice 2): age passphrase
encryption of gzip of UTF-8 JSON. Made and read in memory only: no plain file is ever
written. Errors are fixed texts, never a value or the passphrase."""

from __future__ import annotations

import gzip
import json
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.apps import apps as django_apps
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder

from apps.sync import adapters, records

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


def _our_apps() -> set[str]:
    return {c.label for c in django_apps.get_app_configs() if c.name.startswith("apps.")}


def local_schema() -> dict[str, str]:
    """Each app's latest applied migration."""
    latest: dict[str, str] = {}
    for app, name in MigrationRecorder(connection).applied_migrations():
        if app in _our_apps() and name > latest.get(app, ""):
            latest[app] = name
    return latest


def make_bundle(
    changes: Sequence[dict[str, Any]], *, machine: str, sequence: int, now: datetime, secret: str
) -> bytes:
    payload = {
        "format": FORMAT,
        "version": VERSION,
        "machine": machine,
        "sequence": sequence,
        "created_at": now.isoformat(),
        "schema": local_schema(),
        "changes": list(changes),
    }
    text = json.dumps(payload, default=records.encode, ensure_ascii=False, separators=(",", ":"))
    return adapters.seal(gzip.compress(text.encode("utf-8")), secret)


def _known(app: str, name: str, loader: MigrationLoader) -> bool:
    return (app, name) in loader.graph.nodes


def read_bundle(data: bytes, *, secret: str) -> Bundle:
    try:
        payload = json.loads(gzip.decompress(adapters.unseal(data, secret)).decode("utf-8"))
    except adapters.CannotOpen, OSError, EOFError, zlib.error, UnicodeDecodeError, ValueError:
        raise UnreadableBundle from None
    if not isinstance(payload, dict):
        raise UnreadableBundle
    if payload.get("format") != FORMAT or payload.get("version") != VERSION:
        raise UnknownBundleFormat
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    schema = payload.get("schema", {})
    if not all(_known(app, name, loader) for app, name in schema.items()):
        raise NewerSchema  # a migration this machine does not have yet
    return Bundle(
        machine=payload["machine"],
        sequence=payload["sequence"],
        created_at=payload["created_at"],
        schema=schema,
        changes=payload["changes"],
    )
