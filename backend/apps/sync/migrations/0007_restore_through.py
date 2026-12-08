from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sync", "0006_backup_fields")]

    operations = [
        migrations.AddField(
            model_name="machine",
            name="restore_through",
            field=models.PositiveIntegerField(default=0, editable=False),
        ),
        migrations.AddField(
            model_name="receivedbundle",
            name="pending_hides",
            field=models.JSONField(default=dict, blank=True),
        ),
    ]
