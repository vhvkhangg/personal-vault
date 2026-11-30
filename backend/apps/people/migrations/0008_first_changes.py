"""The outbox's first changes for `people` (docs/modules/sync.md → Slice 1 → The first
changes; data migration approved by the owner, 2026-11-30).

- Seeded platforms (people 0003, fixed ids) get the fixed `SEED_REV` and no change; an
  owner's rename of one made before this migration is not carried (owner, 2026-11-30).
- Platforms the owner added, relationships and credits get a new rev and one change
  each (a new record).
- People and accounts are entries, which vault 0015 records. Django may run vault 0015
  before people 0006, whose conversion makes new people: so any entry still without a
  change gets one here, and a credit never names a person the other machine lacks.

Plain functions on the historical models (`/migration-review`). Back: these changes go.
"""

from __future__ import annotations

from typing import Any

from django.db import migrations

from shared.ids import SEED_REV, new_id

RECORDS = (("Platform", "people.platform"), ("Relationship", "people.relationship"),
           ("Credit", "people.credit"))  # fmt: skip


def first_changes(apps: Any, schema_editor: Any) -> None:
    change = apps.get_model("vault", "SyncChange")
    apps.get_model("people", "Platform").objects.filter(seeded=True).update(rev=SEED_REV)
    for model_name, entity in RECORDS:
        rows = apps.get_model("people", model_name).objects.order_by("pk")
        if model_name == "Platform":
            rows = rows.filter(seeded=False)
        for row in rows:
            row.rev = new_id()
            row.save(update_fields=["rev"])
            change.objects.create(entity=entity, entity_id=row.pk, rev=row.rev, operation="upsert")
    recorded = change.objects.filter(entity="vault.entry").values("entity_id")
    entries = apps.get_model("vault", "Entry").objects.exclude(pk__in=recorded).order_by("pk")
    for entry_id, rev in entries.values_list("pk", "rev"):
        change.objects.create(entity="vault.entry", entity_id=entry_id, rev=rev, operation="upsert")


def forget_changes(apps: Any, schema_editor: Any) -> None:
    # The entry changes stay for vault 0015 to remove on its own way back.
    entities = [entity for _, entity in RECORDS]
    apps.get_model("vault", "SyncChange").objects.filter(entity__in=entities).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("people", "0007_sync_revs"),
        ("vault", "0015_first_changes"),
    ]

    operations = [migrations.RunPython(first_changes, forget_changes)]
