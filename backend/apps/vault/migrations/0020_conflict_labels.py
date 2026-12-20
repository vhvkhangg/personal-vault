from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("vault", "0019_seed_topic_group")]

    operations = [
        migrations.AlterField(
            model_name="entry",
            name="created_at",
            field=models.DateTimeField(
                default=timezone.now, editable=False, verbose_name="tạo lúc"
            ),
        ),
        migrations.AlterField(
            model_name="entry",
            name="deleted_at",
            field=models.DateTimeField(
                blank=True, db_index=True, editable=False, null=True,
                verbose_name="vào thùng rác lúc",
            ),
        ),
    ]
