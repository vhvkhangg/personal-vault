"""Insert the shared topic group with the same id and revision on both machines."""

from typing import Any
from uuid import UUID

from django.db import migrations
from django.db.models import Max

from shared.ids import SEED_REV
from shared.text import normalize_name

TOPIC_ID = UUID("01a26fd4-862a-77e5-8384-771c8e18ad80")
TOPIC_NAME = "Chủ đề"


def seed(apps: Any, schema_editor: Any) -> None:
    groups = apps.get_model("vault", "TagGroup").objects.using(schema_editor.connection.alias)
    last = groups.aggregate(position=Max("position"))["position"]
    groups.get_or_create(
        normalized=normalize_name(TOPIC_NAME),
        defaults={
            "id": TOPIC_ID,
            "name": TOPIC_NAME,
            "single_choice": False,
            "position": 0 if last is None else last + 1,
            "rev": SEED_REV,
        },
    )


def unseed(apps: Any, schema_editor: Any) -> None:
    groups = apps.get_model("vault", "TagGroup").objects.using(schema_editor.connection.alias)
    groups.filter(pk=TOPIC_ID, tags__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("vault", "0018_review_vietnamese")]

    operations = [migrations.RunPython(seed, unseed)]
