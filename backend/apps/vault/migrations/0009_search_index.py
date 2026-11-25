"""FTS5 search documents, one row per entry (docs/modules/vault.md → Slice 7 → Index).

Schema only (no data migration): `vault.indexing` fills the rows on every entry write and
`manage.py rebuild_search_index` rebuilds them. Each row holds the entry's normalized
names, its other text (tags, module text) and its id; no sensitivity, since every search
filters the candidate ids through the visibility filter. A trigger drops an entry's rows
when the entry is deleted (purge), so nothing of a purged entry stays searchable.
"""

from django.db import migrations

WORDS = "vault_search_words"
TRIGRAM = "vault_search_trigram"
COLUMNS = "names, other, entry_id UNINDEXED"


class Migration(migrations.Migration):
    dependencies = [("vault", "0008_entry_trash")]

    operations = [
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
                f"DELETE FROM {WORDS} WHERE entry_id = old.id; "
                f"DELETE FROM {TRIGRAM} WHERE entry_id = old.id; "
                "END"
            ),
            reverse_sql="DROP TRIGGER vault_search_cleanup",
        ),
    ]
