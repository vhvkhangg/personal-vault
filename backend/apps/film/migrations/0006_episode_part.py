# Generated manually to give each existing episode its own distinct rev (WorkPart).

from typing import Any

from django.db import migrations, models

import shared.ids


def set_episode_revs(apps: Any, schema_editor: Any) -> None:
    """Give each existing episode its own UUIDv7 rev instead of one shared default."""
    episode_model = apps.get_model("film", "Episode")
    for episode in episode_model.objects.filter(rev__isnull=True).iterator():
        episode.rev = shared.ids.new_id()
        episode.save(update_fields=["rev"])


class Migration(migrations.Migration):

    dependencies = [
        ("film", "0005_drop_watched_progress"),
    ]

    operations = [
        migrations.AddField(
            model_name="episode",
            name="marked",
            field=models.BooleanField(
                default=False,
                help_text="Tick khi tập này có đoạn đáng nhớ. Viết ghi chú thì app tự tick.",
                verbose_name="có đoạn hay",
            ),
        ),
        migrations.AddField(
            model_name="episode",
            name="note",
            field=models.TextField(
                blank=True,
                default="",
                help_text="Vì sao đáng nhớ. Hiện ngay dưới Nhận xét của phim.",
                verbose_name="ghi chú",
            ),
        ),
        migrations.AddField(
            model_name="episode",
            name="summary",
            field=models.TextField(blank=True, default="", verbose_name="tóm tắt"),
        ),
        migrations.AddField(
            model_name="episode",
            name="rev",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.RunPython(
            set_episode_revs,
            # Reversing the AddField just above drops the `rev` column completely.
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="episode",
            name="rev",
            field=models.UUIDField(default=shared.ids.new_id, editable=False),
        ),
        migrations.AddConstraint(
            model_name="episode",
            constraint=models.CheckConstraint(
                condition=models.Q(("marked", True), ("note", ""), _connector="OR"),
                name="film_episode_note_needs_mark",
                violation_error_message="Tập này đang có ghi chú. Xóa ghi chú trước rồi bỏ tick.",
            ),
        ),
    ]
