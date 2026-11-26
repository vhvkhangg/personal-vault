"""Name index rows found by rowid, so deleting a name never scans the FTS tables.

Owner approved (2026-11-26, Phase 2 review). Until now the cleanup triggers (0005)
deleted `WHERE name_id = OLD.id`, an unindexed FTS column: one full scan of both tables
per deleted name, inside the write lock (emptying a large trash could block the app).
Now `vault_name_document` maps each name to the rowid of its FTS rows, as the search
index does (0009). The index rows are derived data: they are rebuilt here from
`vault_entryname`, nothing else changes. The reverse restores the 0005 triggers; the
rebuilt rows stay valid for them.
"""

from django.db import migrations

WORDS = "vault_name_words"
TRIGRAM = "vault_name_trigram"
DOCUMENT = "vault_name_document"
ROWID_OF_OLD = f"(SELECT id FROM {DOCUMENT} WHERE name_id = OLD.id)"


def _old_trigger(table: str) -> str:
    return (
        f"CREATE TRIGGER {table}_cleanup AFTER DELETE ON vault_entryname BEGIN "
        f"DELETE FROM {table} WHERE name_id = OLD.id; END"
    )


def _rebuild(table: str) -> str:
    return (
        f"INSERT INTO {table} (rowid, normalized, name_id) "  # noqa: S608 - fixed names
        f"SELECT d.id, n.normalized, n.id FROM vault_entryname n "
        f"JOIN {DOCUMENT} d ON d.name_id = n.id"
    )


class Migration(migrations.Migration):
    dependencies = [("vault", "0011_load_reference_data")]

    operations = [
        migrations.RunSQL(
            sql=f"CREATE TABLE {DOCUMENT} (id INTEGER PRIMARY KEY, name_id char(32) NOT NULL UNIQUE)",
            reverse_sql=f"DROP TABLE {DOCUMENT}",
        ),
        migrations.RunSQL(sql=f"DROP TRIGGER {WORDS}_cleanup", reverse_sql=_old_trigger(WORDS)),
        migrations.RunSQL(sql=f"DROP TRIGGER {TRIGRAM}_cleanup", reverse_sql=_old_trigger(TRIGRAM)),
        migrations.RunSQL(
            sql=[
                f"DELETE FROM {WORDS}",
                f"DELETE FROM {TRIGRAM}",
                f"INSERT INTO {DOCUMENT} (name_id) SELECT id FROM vault_entryname ORDER BY id",
                _rebuild(WORDS),
                _rebuild(TRIGRAM),
            ],
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER vault_name_cleanup AFTER DELETE ON vault_entryname BEGIN "
                f"DELETE FROM {WORDS} WHERE rowid = {ROWID_OF_OLD}; "
                f"DELETE FROM {TRIGRAM} WHERE rowid = {ROWID_OF_OLD}; "
                f"DELETE FROM {DOCUMENT} WHERE name_id = OLD.id; "
                "END"
            ),
            reverse_sql="DROP TRIGGER vault_name_cleanup",
        ),
    ]
