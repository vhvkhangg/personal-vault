"""The starting platforms (docs/modules/people.md → Slice 2).

Data migration, approved by the owner with the spec (2026-11-27). It only inserts, and
skips any platform whose id or normalised name already exists, so running it twice is
harmless. The reverse removes only seeded platforms no account uses.

The ids are fixed so both machines create the same rows: two-way sync (Phase 5) then
sees one "TikTok", not two. Plain functions with `apps.get_model` (never the app's
models or services); `shared.text.normalize_name` is pure, as in the tag seed.
"""

from typing import Any
from uuid import UUID

from django.db import migrations
from django.db.models import Q

from shared.text import normalize_name

SEED: list[tuple[str, str]] = [
    ("01a21afd-4d77-7357-b526-cc311dbdfbc2", "Douyin"),
    ("01a21afd-4d77-7357-b526-cc329088ca3b", "TikTok"),
    ("01a21afd-4d77-7357-b526-cc33e81ba685", "Facebook"),
    ("01a21afd-4d77-7357-b526-cc344010ce80", "Instagram"),
    ("01a21afd-4d77-7357-b526-cc35fce8fcc5", "Weibo"),
    ("01a21afd-4d77-7357-b526-cc368632804d", "Xiaohongshu"),
    ("01a21afd-4d77-7357-b526-cc375a1a5bb4", "Bilibili"),
    ("01a21afd-4d77-7357-b526-cc3817dc6d7e", "YouTube"),
    ("01a21afd-4d77-7357-b526-cc39e29e637b", "X"),
    ("01a21afd-4d77-7357-b526-cc3aee72683d", "Patreon"),
    ("01a21afd-4d77-7357-b526-cc3b9b7ef493", "Pixiv"),
    ("01a21afd-4d77-7357-b526-cc3c605b0305", "Pixiv Fanbox"),
]


def seed(apps: Any, schema_editor: Any) -> None:
    platform_model = apps.get_model("people", "Platform")
    for platform_id, name in SEED:
        normalized = normalize_name(name)
        # Skip a row kept by an earlier reverse, even renamed since (same id), or a
        # platform the owner added with this name.
        if platform_model.objects.filter(Q(pk=UUID(platform_id)) | Q(normalized=normalized)).exists():
            continue
        platform_model.objects.create(
            id=UUID(platform_id), name=name, normalized=normalized, seeded=True
        )


def unseed(apps: Any, schema_editor: Any) -> None:
    platform_model = apps.get_model("people", "Platform")
    account_model = apps.get_model("people", "Account")
    used = account_model.objects.values("platform_id")
    ids = [UUID(platform_id) for platform_id, _name in SEED]
    platform_model.objects.filter(pk__in=ids).exclude(pk__in=used).delete()


class Migration(migrations.Migration):
    dependencies = [("people", "0002_accounts_and_platforms")]

    operations = [migrations.RunPython(seed, unseed)]
