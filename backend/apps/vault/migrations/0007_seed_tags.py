"""Starting tag groups and tags (docs/modules/vault.md → Slice 5 → Seed data).

Data migration, approved by the owner with the spec (2026-11-25). It only inserts, and
skips anything that already exists, so running it twice is harmless. The reverse
removes only seeded tags that no entry uses, and seeded groups left empty.
Plain functions with `apps.get_model` (never the app's models or services).
"""

from typing import Any

from django.db import migrations

from shared.ids import new_id
from shared.text import capitalize_words, normalize_name

# (group, single choice, tags)
SEED = [
    ("Kết thúc", True, ["HE", "BE", "OE"]),
    ("Cặp đôi", False, ["1v1"]),
    ("Bối cảnh", False, ["cổ trang", "hiện đại"]),
    ("Thể loại", False, []),
    ("Khác", False, []),
]


def seed(apps: Any, schema_editor: Any) -> None:
    group_model = apps.get_model("vault", "TagGroup")
    tag_model = apps.get_model("vault", "Tag")
    for position, (group_name, single_choice, tag_names) in enumerate(SEED):
        group, _created = group_model.objects.get_or_create(
            normalized=normalize_name(group_name),
            defaults={
                "id": new_id(),
                "name": group_name,
                "single_choice": single_choice,
                "position": position,
            },
        )
        for tag_name in tag_names:
            name = capitalize_words(tag_name)
            tag_model.objects.get_or_create(
                group=group,
                normalized=normalize_name(name),
                defaults={"id": new_id(), "name": name},
            )


def unseed(apps: Any, schema_editor: Any) -> None:
    group_model = apps.get_model("vault", "TagGroup")
    tag_model = apps.get_model("vault", "Tag")
    for group_name, _single_choice, tag_names in SEED:
        group = group_model.objects.filter(normalized=normalize_name(group_name)).first()
        if group is None:
            continue
        normalized_tags = [normalize_name(capitalize_words(name)) for name in tag_names]
        tag_model.objects.filter(
            group=group, normalized__in=normalized_tags, entry_tags__isnull=True
        ).delete()
        if not tag_model.objects.filter(group=group).exists():
            group.delete()


class Migration(migrations.Migration):
    dependencies = [("vault", "0006_tags")]

    operations = [migrations.RunPython(seed, unseed)]
