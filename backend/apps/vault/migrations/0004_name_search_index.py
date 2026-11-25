"""FTS5 tables for similar-name matching (docs/modules/vault.md → Matching).

Each row holds a name's normalized text and its `EntryName` id; `vault.adapters` keeps
them in step. `unicode61` with remove_diacritics 0 keeps diacritics (owner: no accent-free search);
`trigram` serves Chinese, Japanese and Korean, which have no spaces between words.
"""

from django.db import migrations

WORDS = "vault_name_words"
TRIGRAM = "vault_name_trigram"


class Migration(migrations.Migration):
    dependencies = [("vault", "0003_entry_names")]

    operations = [
        migrations.RunSQL(
            sql=(
                f"CREATE VIRTUAL TABLE {WORDS} USING fts5("
                "normalized, name_id UNINDEXED, tokenize='unicode61 remove_diacritics 0')"
            ),
            reverse_sql=f"DROP TABLE {WORDS}",
        ),
        migrations.RunSQL(
            sql=(
                f"CREATE VIRTUAL TABLE {TRIGRAM} USING fts5("
                "normalized, name_id UNINDEXED, tokenize='trigram')"
            ),
            reverse_sql=f"DROP TABLE {TRIGRAM}",
        ),
    ]
