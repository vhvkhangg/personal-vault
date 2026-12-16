"""Keep local chunks and word rows in step with deletes."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("assistant", "0001_initial"), ("vault", "0019_seed_topic_group")]

    operations = [
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER assistant_entry_cleanup AFTER DELETE ON vault_entry BEGIN "
                "DELETE FROM assistant_chunk WHERE page_id = old.id; END"
            ),
            reverse_sql="DROP TRIGGER assistant_entry_cleanup",
        ),
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER assistant_chunk_cleanup AFTER DELETE ON assistant_chunk BEGIN "
                "DELETE FROM assistant_words_public WHERE rowid = old.number; "
                "DELETE FROM assistant_words_all WHERE rowid = old.number; END"
            ),
            reverse_sql="DROP TRIGGER assistant_chunk_cleanup",
        ),
    ]
