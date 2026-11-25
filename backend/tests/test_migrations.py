from datetime import UTC, datetime

import pytest
from django.core.management import call_command
from django.db import connection

from apps.vault import services
from apps.vault.models import Tag, TagGroup
from apps.vault.tests.factories import make_entry
from shared.privacy import PrivacyMode


@pytest.mark.django_db(transaction=True)
def test_project_migrations_run_backward_to_zero_and_forward_again() -> None:
    for app in ("vault", "users"):
        call_command("migrate", app, "zero", verbosity=0)
    tables = connection.introspection.table_names()
    assert "vault_entry" not in tables
    assert "users_user" not in tables
    call_command("migrate", verbosity=0)
    tables = connection.introspection.table_names()
    assert {"vault_entry", "users_user"} <= set(tables)


@pytest.mark.django_db(transaction=True)
def test_tag_seed_reverse_keeps_used_tags_and_forward_restores_the_same_ids() -> None:
    # transaction=True tests start from flushed tables, so apply the seed here.
    call_command("migrate", "vault", "0006", verbosity=0)
    call_command("migrate", "vault", verbosity=0)
    seeded_ids = set(Tag.objects.values_list("pk", flat=True))
    assert len(seeded_ids) == 6
    he = Tag.objects.get(name="HE")
    services.tag_entry(
        make_entry().pk, he.pk, mode=PrivacyMode.PRIVATE, now=datetime(2026, 6, 1, tzinfo=UTC)
    )
    call_command("migrate", "vault", "0006", verbosity=0)
    assert list(Tag.objects.values_list("name", flat=True)) == ["HE"]  # in use: kept
    assert list(TagGroup.objects.values_list("name", flat=True)) == ["Kết thúc"]
    call_command("migrate", "vault", verbosity=0)
    assert set(Tag.objects.values_list("pk", flat=True)) == seeded_ids
