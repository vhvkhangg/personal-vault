"""Drop `sensitivity_override`: only the NSFW mark hides an entry (docs/privacy.md).

No row changes otherwise. SQLite drops a check constraint by building the table again,
and the triggers on `vault_entry` (the search index cleanup here, the chunk cleanup of
`assistant`) go with the old table, so they are kept aside and put back, in both
directions.
"""

from typing import Any

from django.db import migrations, models


def keep_triggers(apps: Any, schema_editor: Any) -> None:
    schema_editor.execute(
        "CREATE TEMP TABLE pv_entry_triggers AS SELECT name, sql FROM sqlite_master "
        "WHERE type = 'trigger' AND tbl_name = 'vault_entry'"
    )


def put_triggers_back(apps: Any, schema_editor: Any) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT sql FROM pv_entry_triggers WHERE name NOT IN "
            "(SELECT name FROM sqlite_master WHERE type = 'trigger') ORDER BY name"
        )
        lost = [sql for (sql,) in cursor.fetchall()]
    for sql in lost:
        schema_editor.execute(sql, params=None)
    schema_editor.execute("DROP TABLE pv_entry_triggers")


class Migration(migrations.Migration):
    dependencies = [
        ("vault", "0021_sync_change_took"),
        # It reads the dropped column on its old rows: an older database converts them first.
        ("people", "0006_convert_typed_credits"),
    ]

    operations = [
        migrations.RunPython(keep_triggers, put_triggers_back),
        migrations.RemoveConstraint(model_name="entry", name="vault_entry_sensitivity_valid"),
        migrations.RemoveField(model_name="entry", name="sensitivity_override"),
        migrations.AlterField(
            model_name="entry",
            name="nsfw",
            field=models.BooleanField(
                default=False,
                help_text="Bật: mục này bị ẩn, chỉ thấy sau khi nhập PIN.",
                verbose_name="NSFW",
            ),
        ),
        migrations.RunPython(put_triggers_back, keep_triggers),
    ]
