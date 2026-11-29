from datetime import UTC, datetime

import pytest
from django.core.management import call_command
from django.db import connection

from apps.vault import services
from apps.vault.models import Tag, TagGroup
from apps.vault.tests.factories import make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode


@pytest.mark.django_db(transaction=True)
def test_project_migrations_run_backward_to_zero_and_forward_again() -> None:
    for app in ("vault", "users"):
        call_command("migrate", app, "zero", verbosity=0)
    tables = connection.introspection.table_names()
    assert "vault_entry" not in tables
    assert "users_user" not in tables
    assert "fiction_fiction" not in tables  # its child table goes with vault's
    assert "people_relationship" not in tables
    call_command("migrate", verbosity=0)
    tables = connection.introspection.table_names()
    assert {"vault_entry", "users_user", "fiction_fiction", "people_relationship"} <= set(tables)


@pytest.mark.django_db(transaction=True)
def test_tag_seed_reverse_keeps_used_tags_and_forward_restores_the_same_ids() -> None:
    # transaction=True tests start from flushed tables, so apply the seed here.
    call_command("migrate", "vault", "0006", verbosity=0)
    call_command("migrate", verbosity=0)  # every app: those built on vault went back too
    seeded_ids = set(Tag.objects.values_list("pk", flat=True))
    assert len(seeded_ids) == 6
    he = Tag.objects.get(name="HE")
    services.tag_entry(
        make_entry().pk, he.pk, mode=PrivacyMode.PRIVATE, now=datetime(2026, 6, 1, tzinfo=UTC)
    )
    call_command("migrate", "vault", "0006", verbosity=0)
    assert list(Tag.objects.values_list("name", flat=True)) == ["HE"]  # in use: kept
    assert list(TagGroup.objects.values_list("name", flat=True)) == ["Kết thúc"]
    call_command("migrate", verbosity=0)  # every app: those built on vault went back too
    assert set(Tag.objects.values_list("pk", flat=True)) == seeded_ids


@pytest.mark.django_db(transaction=True)
def test_name_index_migration_maps_existing_names_and_deletes_by_rowid() -> None:
    # Before 0012 the name index rows had no rowid map; 0012 rebuilds them from the names.
    call_command("migrate", "vault", "0011", verbosity=0)
    entry = make_entry()
    name_id = new_id()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO vault_entryname (id, entry_id, text, language, normalized, is_primary) "
            "VALUES (%s, %s, 'Tên thử', 'vi', 'tên thử', 1)",
            [name_id.hex, entry.pk.hex],
        )
        for table in ("vault_name_words", "vault_name_trigram"):
            cursor.execute(
                f"INSERT INTO {table} (normalized, name_id) VALUES ('tên thử', %s)",  # noqa: S608 - fixed names
                [name_id.hex],
            )
    call_command("migrate", verbosity=0)  # every app: those built on vault went back too
    with connection.cursor() as cursor:
        cursor.execute("SELECT id FROM vault_name_document WHERE name_id = %s", [name_id.hex])
        (rowid,) = cursor.fetchone()
        cursor.execute("SELECT rowid, name_id FROM vault_name_words")
        assert cursor.fetchall() == [(rowid, name_id.hex)]
        cursor.execute("DELETE FROM vault_entryname WHERE id = %s", [name_id.hex])
        cursor.execute(
            "SELECT (SELECT count(*) FROM vault_name_words) + (SELECT count(*) FROM "
            "vault_name_trigram) + (SELECT count(*) FROM vault_name_document)"
        )
        assert cursor.fetchone()[0] == 0


@pytest.mark.django_db(transaction=True)
def test_platform_seed_reverse_keeps_used_platforms_and_forward_skips_them() -> None:
    from apps.people.models import Platform
    from apps.people.services import rename_platform
    from apps.people.tests.factories import make_account

    call_command("migrate", "people", "0002", verbosity=0)
    call_command("migrate", verbosity=0)  # transaction tests start flushed: seed again
    tiktok = Platform.objects.get(name="TikTok")
    make_account(platform=tiktok)
    rename_platform(tiktok.pk, mode=PrivacyMode.PRIVATE, name="TikTok VN")
    call_command("migrate", "people", "0002", verbosity=0)
    assert list(Platform.objects.values_list("name", flat=True)) == ["TikTok VN"]  # in use
    call_command("migrate", verbosity=0)  # the renamed row is skipped, not inserted twice
    assert Platform.objects.filter(pk=tiktok.pk).get().name == "TikTok VN"
    assert Platform.objects.filter(seeded=True).count() == 12
