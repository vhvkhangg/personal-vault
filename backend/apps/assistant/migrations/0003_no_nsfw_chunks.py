"""The index holds no NSFW entry, so a chunk needs no level and one word table is enough
(docs/privacy.md). Chunks are derived data: nothing the owner typed is touched.

Plain SQL for the column because of the way back: Django drops a plain column in place, but
to add a NOT NULL one it builds the table again and loses the trigger. Back: every chunk is
PUBLIC, because no hidden one is left.
"""

from django.db import migrations

_WORDS_ALL = "DELETE FROM assistant_words_all WHERE rowid = old.number; END"
_WORDS_PUBLIC = "DELETE FROM assistant_words_public WHERE rowid = old.number; "
_TRIGGER = "CREATE TRIGGER assistant_chunk_cleanup AFTER DELETE ON assistant_chunk BEGIN "


class Migration(migrations.Migration):
    dependencies = [("assistant", "0002_chunk_cleanup")]

    operations = [
        migrations.RunSQL(
            # The trigger of 0002 deletes their words too.
            sql="DELETE FROM assistant_chunk WHERE page_id IN "
            "(SELECT id FROM vault_entry WHERE nsfw)",
            # The next index step of an entry writes its chunks again.
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql="ALTER TABLE assistant_chunk DROP COLUMN sensitivity",
            reverse_sql="ALTER TABLE assistant_chunk "
            "ADD COLUMN sensitivity varchar(7) NOT NULL DEFAULT 'PUBLIC'",
            state_operations=[migrations.RemoveField(model_name="chunk", name="sensitivity")],
        ),
        migrations.RunSQL(
            sql=["DROP TRIGGER assistant_chunk_cleanup", _TRIGGER + _WORDS_ALL],
            reverse_sql=[
                "DROP TRIGGER assistant_chunk_cleanup",
                _TRIGGER + _WORDS_PUBLIC + _WORDS_ALL,
            ],
        ),
        migrations.RunSQL(
            sql="DROP TABLE assistant_words_public",
            reverse_sql=[
                "CREATE VIRTUAL TABLE assistant_words_public USING fts5("
                "title, path, body, tokenize='unicode61 remove_diacritics 0')",
                # `assistant_words_all` holds the normalised words of every chunk.
                "INSERT INTO assistant_words_public (rowid, title, path, body) "
                "SELECT rowid, title, path, body FROM assistant_words_all "
                "WHERE rowid IN (SELECT number FROM assistant_chunk)",
            ],
        ),
    ]
