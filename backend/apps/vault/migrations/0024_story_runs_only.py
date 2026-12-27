"""Reading runs are for stories only (docs/modules/vault.md → Reading runs).

Updates `WorkRun` labels and constraint messages to reading-only wording and deletes any
film runs left behind (for example from a try run). Reverse is `RunPython.noop` because
deleted rows do not come back.
"""

from typing import Any

from django.db import migrations, models


def delete_film_runs(apps: Any, schema_editor: Any) -> None:
    work_run = apps.get_model("vault", "WorkRun")
    work_run.objects.filter(entry__kind="film.film").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("vault", "0023_work_runs"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="workrun",
            options={
                "ordering": ["started_on", "ended_on", "id"],
                "verbose_name": "lần đọc",
                "verbose_name_plural": "lần đọc",
            },
        ),
        migrations.AlterField(
            model_name="workrun",
            name="status",
            field=models.CharField(
                choices=[("in_progress", "Đang đọc"), ("done", "Đã đọc"), ("dropped", "Bỏ dở")],
                max_length=20,
                verbose_name="kết quả",
            ),
        ),
        migrations.AlterConstraint(
            model_name="workrun",
            name="vault_workrun_one_open",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status", "in_progress")),
                fields=("entry",),
                name="vault_workrun_one_open",
                violation_error_message="Truyện này đang có một lần đọc chưa xong. Ghi kết quả cho lần đó trước rồi thêm lần mới.",
            ),
        ),
        migrations.AlterConstraint(
            model_name="workrun",
            name="vault_workrun_open_has_no_end",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("status", "in_progress"), _negated=True),
                    ("ended_on", ""),
                    _connector="OR",
                ),
                name="vault_workrun_open_has_no_end",
                violation_error_message="Lần đang đọc thì chưa có ngày kết thúc. Xóa ngày kết thúc, hoặc đổi kết quả thành đã đọc hay bỏ dở.",
            ),
        ),
        # Reverse is noop: deleted film runs do not come back (owner approved 2026-12-27).
        migrations.RunPython(delete_film_runs, migrations.RunPython.noop),
    ]
