from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("sync", "0007_restore_through")]

    operations = [
        migrations.RemoveField(model_name="machine", name="restore_through"),
    ]
