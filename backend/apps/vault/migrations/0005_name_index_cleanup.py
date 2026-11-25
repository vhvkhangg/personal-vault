"""Keep the name search index in step with `vault_entryname` on every delete.

A trigger removes a name's FTS rows whenever its `EntryName` row goes away, including
through `Entry` deletion (cascade), so names of deleted entries cannot linger. The index
is rebuilt once with ids in the 32-character hex form Django stores for UUIDs in SQLite.
"""

from django.db import migrations

WORDS = "vault_name_words"
TRIGRAM = "vault_name_trigram"


def _trigger(table: str) -> str:
    return (
        f"CREATE TRIGGER {table}_cleanup AFTER DELETE ON vault_entryname BEGIN "
        f"DELETE FROM {table} WHERE name_id = OLD.id; END"
    )


def _rebuild(table: str) -> str:
    return f"INSERT INTO {table} (normalized, name_id) SELECT normalized, id FROM vault_entryname"


class Migration(migrations.Migration):
    dependencies = [("vault", "0004_name_search_index")]

    operations = [
        migrations.RunSQL(sql=f"DELETE FROM {WORDS}", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(sql=f"DELETE FROM {TRIGRAM}", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(sql=_rebuild(WORDS), reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(sql=_rebuild(TRIGRAM), reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(sql=_trigger(WORDS), reverse_sql=f"DROP TRIGGER {WORDS}_cleanup"),
        migrations.RunSQL(sql=_trigger(TRIGRAM), reverse_sql=f"DROP TRIGGER {TRIGRAM}_cleanup"),
    ]
