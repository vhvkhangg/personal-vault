"""FTS5 search documents, one per entry (docs/modules/vault.md → Slice 7 → Index).

Schema only (no data migration): `vault.indexing` fills the rows on every entry write and
`manage.py rebuild_search_index` rebuilds them. Each FTS row holds the entry's normalized
names, its other text (tags, module text) and its id; no sensitivity, since every search
filters the candidate ids through the visibility filter. `vault_search_document` maps an
entry to the rowid of its FTS rows, so updates and deletes never scan the FTS tables. A
trigger drops an entry's rows when the entry is deleted (purge), so nothing of a purged
entry stays searchable.
"""

from django.db import migrations

WORDS = "vault_search_words"
TRIGRAM = "vault_search_trigram"
DOCUMENT = "vault_search_document"
COLUMNS = "names, other, entry_id UNINDEXED"
ROWID_OF_OLD = f"(SELECT id FROM {DOCUMENT} WHERE entry_id = old.id)"


class Migration(migrations.Migration):
    dependencies = [("vault", "0008_entry_trash")]

    operations = [
        migrations.RunSQL(
            sql=(
                f"CREATE TABLE {DOCUMENT} ("
                "id INTEGER PRIMARY KEY, entry_id char(32) NOT NULL UNIQUE)"
            ),
            reverse_sql=f"DROP TABLE {DOCUMENT}",
        ),
        migrations.RunSQL(
            sql=(
                f"CREATE VIRTUAL TABLE {WORDS} USING fts5("
                f"{COLUMNS}, tokenize='unicode61 remove_diacritics 0')"
            ),
            reverse_sql=f"DROP TABLE {WORDS}",
        ),
        migrations.RunSQL(
            sql=f"CREATE VIRTUAL TABLE {TRIGRAM} USING fts5({COLUMNS}, tokenize='trigram')",
            reverse_sql=f"DROP TABLE {TRIGRAM}",
        ),
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER vault_search_cleanup AFTER DELETE ON vault_entry BEGIN "
                f"DELETE FROM {WORDS} WHERE rowid = {ROWID_OF_OLD}; "
                f"DELETE FROM {TRIGRAM} WHERE rowid = {ROWID_OF_OLD}; "
                f"DELETE FROM {DOCUMENT} WHERE entry_id = old.id; "
                "END"
            ),
            reverse_sql="DROP TRIGGER vault_search_cleanup",
        ),
    ]
