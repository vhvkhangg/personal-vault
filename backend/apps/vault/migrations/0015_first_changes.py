"""The outbox's first changes for `vault` (docs/modules/sync.md → Slice 1 → The first
changes; data migration approved by the owner, 2026-11-30).

- Seeded tag groups and tags (vault 0007, fixed ids) and every reference row (from
  `reference_data.json`, fixed ids) get the fixed `SEED_REV`: the same rows with the same
  rev on both machines, so they never look changed and get no change. An owner's edit of
  one made before this migration is not carried (owner, 2026-11-30).
- Groups and tags the owner made get a new rev and one change (a new record).
- Every existing entry gets one change (a new record, with its current rev).

Plain functions on the historical models (`/migration-review`). Back: the changes go;
the rev columns go with the schema migration before this one.
"""

from __future__ import annotations

import importlib
from typing import Any

from django.db import migrations

from shared.ids import SEED_REV, new_id

REFERENCE = ("Country", "Language", "Currency")


def _seeded_tag_ids() -> tuple[set[str], set[str]]:
    seed = importlib.import_module("apps.vault.migrations.0007_seed_tags").SEED
    groups = {group_id for group_id, *_ in seed}
    tags = {tag_id for *_, tags in seed for tag_id, _name in tags}
    return groups, tags


def first_changes(apps: Any, schema_editor: Any) -> None:
    change = apps.get_model("vault", "SyncChange")
    seeded_groups, seeded_tags = _seeded_tag_ids()
    for name in REFERENCE:
        apps.get_model("vault", name).objects.update(rev=SEED_REV)
    for model_name, entity, seeded in (
        ("TagGroup", "vault.taggroup", seeded_groups),
        ("Tag", "vault.tag", seeded_tags),
    ):
        for row in apps.get_model("vault", model_name).objects.order_by("pk"):
            if str(row.pk) in seeded:
                row.rev = SEED_REV
                row.save(update_fields=["rev"])
                continue
            row.rev = new_id()
            row.save(update_fields=["rev"])
            change.objects.create(entity=entity, entity_id=row.pk, rev=row.rev, operation="upsert")
    for entry_id, rev in (
        apps.get_model("vault", "Entry").objects.order_by("pk").values_list("pk", "rev")
    ):
        change.objects.create(entity="vault.entry", entity_id=entry_id, rev=rev, operation="upsert")


def forget_changes(apps: Any, schema_editor: Any) -> None:
    apps.get_model("vault", "SyncChange").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("vault", "0014_sync_revs")]

    operations = [migrations.RunPython(first_changes, forget_changes)]
