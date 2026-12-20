from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("finance", "0004_ledger")]

    operations = [
        migrations.AlterField(
            model_name="category",
            name="name",
            field=models.CharField(
                verbose_name="tên",
                max_length=50,
                help_text="Ví dụ: Cà phê. Tối đa 50 ký tự, không trùng tên với danh mục cùng cấp.",
            ),
        ),
    ]
