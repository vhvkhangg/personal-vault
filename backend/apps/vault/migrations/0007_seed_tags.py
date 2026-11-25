"""Starting tag groups and tags (docs/modules/vault.md → Slice 5 → Seed data).

Data migration, approved by the owner with the spec (2026-11-25). It only inserts, and
skips anything that already exists, so running it twice is harmless. The reverse
removes only seeded tags that no entry uses, and seeded groups left empty.

The ids are fixed so both machines create the same rows: two-way sync (Phase 5) then
sees one "HE", not two. Plain functions with `apps.get_model` (never the app's models
or services). It imports `shared.text`, which is pure (no models): a later change to
`normalize_name` would also change what this seed computes, but these short names
normalise the same under any sane rule, and the app rebuilds `normalized` anyway when
the rule changes (as slice 4 did for names).
"""

from typing import Any
from uuid import UUID

from django.db import migrations

from shared.text import capitalize_words, normalize_name

# (group id, group, single choice, [(tag id, tag)])
SEED: list[tuple[str, str, bool, list[tuple[str, str]]]] = [
    (
        "01a21261-aef7-76da-9745-1523f11a7015",
        "Kết thúc",
        True,
        [
            ("01a21261-aef7-76da-9745-1528787655e6", "HE"),
            ("01a21261-aef7-76da-9745-1529885df25d", "BE"),
            ("01a21261-aef7-76da-9745-152af011ad71", "OE"),
        ],
    ),
    (
        "01a21261-aef7-76da-9745-152401441d7b",
        "Cặp đôi",
        False,
        [("01a21261-aef7-76da-9745-152bc9e6feec", "1v1")],
    ),
    (
        "01a21261-aef7-76da-9745-1525a3108545",
        "Bối cảnh",
        False,
        [
            ("01a21261-aef7-76da-9745-152c72905837", "cổ trang"),
            ("01a21261-aef7-76da-9745-152d04ebf9d6", "hiện đại"),
        ],
    ),
    ("01a21261-aef7-76da-9745-152678d65b84", "Thể loại", False, []),
    ("01a21261-aef7-76da-9745-1527b6fa64a8", "Khác", False, []),
]


def seed(apps: Any, schema_editor: Any) -> None:
    group_model = apps.get_model("vault", "TagGroup")
    tag_model = apps.get_model("vault", "Tag")
    for position, (group_id, group_name, single_choice, tags) in enumerate(SEED):
        group, _created = group_model.objects.get_or_create(
            normalized=normalize_name(group_name),
            defaults={
                "id": UUID(group_id),
                "name": group_name,
                "single_choice": single_choice,
                "position": position,
            },
        )
        for tag_id, tag_name in tags:
            name = capitalize_words(tag_name)
            tag_model.objects.get_or_create(
                group=group,
                normalized=normalize_name(name),
                defaults={"id": UUID(tag_id), "name": name},
            )


def unseed(apps: Any, schema_editor: Any) -> None:
    group_model = apps.get_model("vault", "TagGroup")
    tag_model = apps.get_model("vault", "Tag")
    for group_id, _name, _single_choice, tags in SEED:
        tag_model.objects.filter(
            pk__in=[UUID(tag_id) for tag_id, _tag in tags], entry_tags__isnull=True
        ).delete()
        if not tag_model.objects.filter(group_id=UUID(group_id)).exists():
            group_model.objects.filter(pk=UUID(group_id)).delete()


class Migration(migrations.Migration):
    dependencies = [("vault", "0006_tags")]

    operations = [migrations.RunPython(seed, unseed)]
