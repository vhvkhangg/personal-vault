from datetime import UTC, datetime
from importlib import import_module
from typing import Any
from uuid import UUID

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from apps.vault import services
from apps.vault.models import Tag, TagGroup
from apps.vault.tests.factories import make_entry
from shared.ids import SEED_REV, new_id
from shared.privacy import PrivacyMode
from shared.text import normalize_name


@pytest.mark.django_db(transaction=True)
def test_project_migrations_run_backward_to_zero_and_forward_again() -> None:
    for app in ("vault", "users", "reader", "assistant"):
        call_command("migrate", app, "zero", verbosity=0)
    tables = connection.introspection.table_names()
    assert "vault_entry" not in tables
    assert "users_user" not in tables
    assert "fiction_fiction" not in tables  # its child table goes with vault's
    assert "people_relationship" not in tables
    assert "people_personrelationship" not in tables
    assert "finance_wallet" not in tables
    assert "finance_category" not in tables
    assert "finance_ledgerentry" not in tables
    assert "finance_walletcheck" not in tables
    assert "finance_budget" not in tables
    assert "knowledge_note" not in tables
    assert "collection_collection" not in tables
    assert "collection_collectionitem" not in tables
    assert "media_media" not in tables
    assert "location_place" not in tables
    assert {"feed_source", "feed_article", "feed_item", "feed_fetchstate"}.isdisjoint(tables)
    assert {"reader_page", "reader_pageheading", "reader_pagelink"}.isdisjoint(tables)
    assert {"assistant_chunk", "assistant_words_all", "assistant_words_public"}.isdisjoint(tables)
    call_command("migrate", verbosity=0)
    tables = connection.introspection.table_names()
    assert {
        "vault_entry",
        "vault_workarc",
        "users_user",
        "fiction_fiction",
        "people_personrelationship",
        "finance_wallet",
        "finance_category",
        "finance_ledgerentry",
        "finance_walletcheck",
        "finance_budget",
        "knowledge_note",
        "collection_collection",
        "collection_collectionitem",
        "media_media",
        "location_place",
        "location_province",
        "location_ward",
        "feed_source",
        "feed_article",
        "feed_item",
        "feed_fetchstate",
        "reader_page",
        "reader_pageheading",
        "reader_pagelink",
        "assistant_chunk",
        "assistant_words_all",
    } <= set(tables)
    assert "people_relationship" not in tables
    assert "assistant_words_public" not in tables
    assert "vault_workrun" not in tables


@pytest.mark.django_db(transaction=True)
def test_location_data_migration_can_be_reversed_and_applied_again() -> None:
    previous = ("location", "0001_initial")
    call_command("migrate", *previous, verbosity=0)
    apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    province = apps.get_model("location", "Province")
    ward = apps.get_model("location", "Ward")
    try:
        call_command("migrate", "location", "zero", verbosity=0)
        call_command("migrate", *previous, verbosity=0)
        assert not ward.objects.exists()
        call_command("migrate", "location", verbosity=0)
        ids = set(ward.objects.values_list("id", flat=True))
        assert len(ids) == 3321
        assert province.objects.count() == 34
        call_command("migrate", *previous, verbosity=0)
        assert set(ward.objects.values_list("id", flat=True)) == ids
    finally:
        call_command("migrate", "location", verbosity=0)
    assert set(ward.objects.values_list("id", flat=True)) == ids


@pytest.mark.django_db(transaction=True)
def test_sync_backup_fields_migrate_forward_and_backward() -> None:
    from apps.sync.models import Machine

    previous = ("sync", "0005_resolve_conflicts")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old = old_apps.get_model("sync", "Machine")
    machine_id = old.objects.create(name="test-machine", sequence=8).pk
    try:
        call_command("migrate", "sync", verbosity=0)
        machine = Machine.objects.get(pk=machine_id)
        assert (machine.sequence, machine.last_backup_at, machine.last_backup_name) == (8, None, "")
        assert not machine.backup_problem
        assert machine.backup_problem_at is None
        call_command("migrate", *previous, verbosity=0)
        assert old.objects.get(pk=machine_id).sequence == 8
    finally:
        call_command("migrate", "sync", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_removing_restore_through_keeps_machine_sequence_and_pending_hides() -> None:
    from apps.sync.models import Machine, ReceivedBundle

    previous = ("sync", "0007_restore_through")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old = old_apps.get_model("sync", "Machine")
    machine_id = old.objects.create(name="test-machine", sequence=8, restore_through=12).pk
    hides = {str(new_id()): True}
    old_receipt = old_apps.get_model("sync", "ReceivedBundle")
    old_receipt.objects.create(
        machine="peer", sequence=9, received_at=datetime(2026, 12, 8, tzinfo=UTC),
        pending_hides=hides,
    )  # fmt: skip
    try:
        call_command("migrate", "sync", "0008", verbosity=0)
        assert old_receipt.objects.get(machine="peer").pending_hides == hides
        call_command("migrate", "sync", verbosity=0)
        assert Machine.objects.get(pk=machine_id).sequence == 8
        assert ReceivedBundle.objects.get(machine="peer").sequence == 9
        call_command("migrate", *previous, verbosity=0)
        assert old.objects.get(pk=machine_id).restore_through == 0
    finally:
        call_command("migrate", "sync", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_sync_taken_hides_migrates_without_changing_existing_pending_hides() -> None:
    previous, added = ("sync", "0010_give_up"), ("sync", "0011_taken_hides")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old = old_apps.get_model("sync", "ReceivedBundle")
    hides = {str(new_id()): True}
    pk = old.objects.create(
        machine="peer", sequence=5, received_at=datetime(2026, 12, 9, tzinfo=UTC),
        pending_hides=hides,
    ).pk  # fmt: skip
    try:
        call_command("migrate", *added, verbosity=0)
        new_apps = MigrationExecutor(connection).loader.project_state([added]).apps
        receipt = new_apps.get_model("sync", "ReceivedBundle").objects.get(pk=pk)
        assert receipt.pending_hides == hides
        assert receipt.taken_hides == {}
        receipt.taken_hides = hides
        receipt.save(update_fields=["taken_hides"])
        call_command("migrate", *previous, verbosity=0)
        assert old.objects.get(pk=pk).pending_hides == hides
    finally:
        call_command("migrate", "sync", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_sync_seen_bundle_migrates_forward_and_backward() -> None:
    from apps.sync.models import ReceivedBundle, SeenBundle

    previous = ("sync", "0014_outgoing_bundle")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_receipt = old_apps.get_model("sync", "ReceivedBundle")
    pk = old_receipt.objects.create(
        machine="peer", sequence=1, received_at=datetime(2026, 12, 22, tzinfo=UTC),
    ).pk  # fmt: skip
    try:
        call_command("migrate", "sync", verbosity=0)
        assert "sync_seenbundle" in connection.introspection.table_names()
        row = SeenBundle.objects.create(
            machine="peer",
            sequence=3,
            digest="a" * 64,
            gives_up=None,
        )
        assert SeenBundle.objects.get(pk=row.pk).sequence == 3
        assert ReceivedBundle.objects.filter(pk=pk).exists()
        call_command("migrate", *previous, verbosity=0)
        assert "sync_seenbundle" not in connection.introspection.table_names()
        assert old_receipt.objects.filter(pk=pk).exists()
    finally:
        call_command("migrate", "sync", verbosity=0)
    assert "sync_seenbundle" in connection.introspection.table_names()


@pytest.mark.django_db(transaction=True)
def test_dropping_the_early_hides_keeps_receipts_and_seen_bundles() -> None:
    from apps.sync.models import ReceivedBundle, SeenBundle

    previous = ("sync", "0019_folder_label")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_receipt = old_apps.get_model("sync", "ReceivedBundle")
    old_seen = old_apps.get_model("sync", "SeenBundle")
    received_at, hides = datetime(2026, 12, 22, tzinfo=UTC), {str(new_id()): True}
    receipt_id = old_receipt.objects.create(
        machine="peer", sequence=4, received_at=received_at, pending_hides=hides, taken_hides=hides
    ).pk
    seen_id = old_seen.objects.create(
        machine="peer", sequence=6, digest="a" * 64, gives_up=5, hides=hides, replaced=True
    ).pk
    try:
        call_command("migrate", "sync", verbosity=0)
        receipt = ReceivedBundle.objects.get(pk=receipt_id)
        assert (receipt.machine, receipt.sequence, receipt.received_at) == ("peer", 4, received_at)
        assert (receipt.applied_at, receipt.given_up_at) == (None, None)
        seen = SeenBundle.objects.get(pk=seen_id)
        assert (seen.machine, seen.sequence, seen.digest, seen.gives_up) == ("peer", 6, "a" * 64, 5)

        call_command("migrate", *previous, verbosity=0)
        back = old_receipt.objects.get(pk=receipt_id)
        assert (back.sequence, back.pending_hides, back.taken_hides) == (4, {}, {})
        seen_back = old_seen.objects.get(pk=seen_id)
        assert (seen_back.gives_up, seen_back.hides, seen_back.replaced) == (5, {}, False)
    finally:
        call_command("migrate", "sync", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_delete_list_migrations_run_forward_and_backward() -> None:
    from apps.sync.models import Tombstone
    from apps.vault.models import SyncChange

    prev_vault = ("vault", "0020_conflict_labels")
    prev_sync = ("sync", "0015_seen_bundle")
    call_command("migrate", *prev_sync, verbosity=0)
    call_command("migrate", *prev_vault, verbosity=0)
    old_vault = MigrationExecutor(connection).loader.project_state([prev_vault]).apps
    old_sync = MigrationExecutor(connection).loader.project_state([prev_sync]).apps
    change_id = (
        old_vault.get_model("vault", "SyncChange")
        .objects.create(
            entity="vault.entry",
            entity_id=new_id(),
            base_rev=None,
            rev=new_id(),
            operation="tombstone",
        )
        .pk
    )
    tombstone_id = (
        old_sync.get_model("sync", "Tombstone")
        .objects.create(
            entity="vault.entry",
            entity_id=new_id(),
            rev=new_id(),
            deleted_at=datetime(2026, 12, 22, tzinfo=UTC),
        )
        .pk
    )
    try:
        call_command("migrate", verbosity=0)
        change = SyncChange.objects.get(pk=change_id)
        assert change.took is None
        change.took = [{"entity": "media.media", "id": str(new_id()), "rev": str(new_id())}]
        change.save(update_fields=["took"])
        tombstone = Tombstone.objects.get(pk=tombstone_id)
        assert tombstone.took == []
        tombstone.took = [{"entity": "media.media", "id": str(new_id()), "revs": [str(new_id())]}]
        tombstone.save(update_fields=["took"])

        call_command("migrate", *prev_sync, verbosity=0)
        call_command("migrate", *prev_vault, verbosity=0)
        assert old_vault.get_model("vault", "SyncChange").objects.filter(pk=change_id).exists()
        assert old_sync.get_model("sync", "Tombstone").objects.filter(pk=tombstone_id).exists()
    finally:
        call_command("migrate", verbosity=0)
    assert SyncChange.objects.get(pk=change_id).took is None
    assert Tombstone.objects.get(pk=tombstone_id).took == []


@pytest.mark.django_db(transaction=True)
def test_sync_machine_fresh_from_migrates_forward_and_backward() -> None:
    from apps.sync.models import Machine

    previous = ("sync", "0016_delete_list")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_machine = old_apps.get_model("sync", "Machine")
    machine_id = old_machine.objects.create(name="test-machine", sequence=4).pk
    try:
        call_command("migrate", "sync", verbosity=0)
        machine = Machine.objects.get(pk=machine_id)
        assert (machine.sequence, machine.fresh_from) == (4, 0)
        machine.fresh_from = 28_890_000
        machine.save(update_fields=["fresh_from"])
        call_command("migrate", *previous, verbosity=0)
        assert old_machine.objects.get(pk=machine_id).sequence == 4
    finally:
        call_command("migrate", "sync", verbosity=0)
    assert Machine.objects.get(pk=machine_id).fresh_from == 0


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
def test_topic_group_seed_is_fixed_insert_only_and_reversible_if_empty() -> None:
    previous = ("vault", "0018_review_vietnamese")
    topic_id = UUID("01a26fd4-862a-77e5-8384-771c8e18ad80")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_group = old_apps.get_model("vault", "TagGroup")
    old_tag = old_apps.get_model("vault", "Tag")
    last = old_group.objects.create(
        name="Nhóm thử", normalized=normalize_name("Nhóm thử"), position=25
    )
    try:
        call_command("migrate", verbosity=0)
        group = TagGroup.objects.get(pk=topic_id)
        assert (group.name, group.single_choice, group.position, group.rev) == (
            "Chủ đề",
            False,
            last.position + 1,
            SEED_REV,
        )
        assert not group.tags.exists()
        assert TagGroup.objects.filter(normalized=normalize_name("Chủ đề")).count() == 1

        migration = import_module("apps.vault.migrations.0019_seed_topic_group")
        latest = ("vault", "0019_seed_topic_group")
        state = MigrationExecutor(connection).loader.project_state([latest]).apps
        with connection.schema_editor() as schema_editor:
            migration.seed(state, schema_editor)
        assert TagGroup.objects.filter(normalized=normalize_name("Chủ đề")).count() == 1

        call_command("migrate", *previous, verbosity=0)
        assert not old_group.objects.filter(pk=topic_id).exists()
        call_command("migrate", verbosity=0)
        tag = services.create_tag(topic_id, mode=PrivacyMode.PRIVATE, name="Ẩm thực")
        call_command("migrate", *previous, verbosity=0)
        assert old_tag.objects.filter(pk=tag.pk, group_id=topic_id).exists()
        call_command("migrate", verbosity=0)
        assert TagGroup.objects.get(normalized=normalize_name("Chủ đề")).pk == topic_id
    finally:
        call_command("migrate", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_topic_seed_leaves_a_preexisting_group_with_its_own_id_and_settings() -> None:
    previous = ("vault", "0018_review_vietnamese")
    call_command("migrate", *previous, verbosity=0)
    old_group = (
        MigrationExecutor(connection)
        .loader.project_state([previous])
        .apps.get_model("vault", "TagGroup")
    )
    group = old_group.objects.create(
        name="Chủ đề",
        normalized=normalize_name("Chủ đề"),
        single_choice=True,
        position=2,
    )
    try:
        call_command("migrate", verbosity=0)
        seeded = TagGroup.objects.get(normalized=group.normalized)
        assert (seeded.pk, seeded.single_choice, seeded.position, seeded.rev) == (
            group.pk,
            True,
            2,
            group.rev,
        )
        call_command("migrate", *previous, verbosity=0)
        assert old_group.objects.filter(pk=group.pk).exists()
    finally:
        call_command("migrate", verbosity=0)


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


BEFORE_CONVERSION = [
    ("people", "0005_credits"),
    ("fiction", "0001_initial"),
    ("film", "0002_adapted_from"),
]
CONVERTED = [("people", "0006_convert_typed_credits")]


def _typed_work(apps: Any, app: str, model: str, *, nsfw: bool = False, **fields: str) -> Any:
    """A story or film as the conversion finds it: typed names, a primary name."""
    work = apps.get_model(app, model).objects.create(
        kind=f"{app}.{model.lower()}", nsfw=nsfw, format="other",
        **({"style": "live_action"} if app == "film" else {}), **fields,
    )  # fmt: skip
    apps.get_model("vault", "EntryName").objects.create(
        entry_id=work.pk, text=f"Tác phẩm {work.pk}", language="vi",
        normalized=f"tac pham {work.pk.hex}", is_primary=True,
    )  # fmt: skip
    return work


def _typed(table: str, work_id: UUID) -> tuple[str, ...]:
    columns = "creators_text, cast_text" if table == "film_film" else "creators_text"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {columns} FROM {table} WHERE entry_ptr_id = %s", [work_id.hex])  # noqa: S608 - fixed names
        return tuple(cursor.fetchone())


@pytest.mark.django_db(transaction=True)
def test_typed_authors_and_cast_become_credits_and_come_back() -> None:
    from apps.people import selectors as people
    from apps.people.models import Credit, Person
    from apps.vault import selectors as vault

    call_command("migrate", "people", "0005", verbosity=0)  # the drops go back first
    apps = MigrationExecutor(connection).loader.project_state(BEFORE_CONVERSION).apps

    def person(name: str) -> Any:
        made = apps.get_model("people", "Person").objects.create(
            kind="people.person", role="creator"
        )
        apps.get_model("vault", "EntryName").objects.create(
            entry_id=made.pk, text=name, language="vi", normalized=normalize_name(name),
            is_primary=True,
        )  # fmt: skip
        return made

    known = person("Đạo diễn C")
    person("Nguyễn Văn A")
    person("Nguyễn Văn A")  # two namesakes: neither is chosen, one new person is made
    story = _typed_work(
        apps, "fiction", "Fiction", creators_text="Tác giả A, Tác giả B/ Tác giả A", review="Hay"
    )
    hidden = _typed_work(
        apps, "fiction", "Fiction", nsfw=True, creators_text="Tác giả A",
        review="synthetic CANARY-PRIVATE",
    )  # fmt: skip
    film = _typed_work(
        apps, "film", "Film", creators_text="Đạo diễn C", cast_text="Diễn viên D;\nDiễn viên E; ★"
    )  # "★" has no letter or digit: no person
    for _ in range(2):
        _typed_work(apps, "fiction", "Fiction", creators_text="Nguyễn Văn A")
    trashed = _typed_work(apps, "fiction", "Fiction", creators_text="Tác giả T")
    apps.get_model("vault", "Entry").objects.filter(pk=trashed.pk).update(
        deleted_at=datetime(2026, 6, 1, tzinfo=UTC)
    )
    call_command("migrate", "people", "0006", verbosity=0)
    converted = MigrationExecutor(connection).loader.project_state(CONVERTED).apps

    def level(work_id: UUID) -> str | None:
        credit = converted.get_model("people", "Credit").objects.get(work_id=work_id)
        found: str | None = credit.person.sensitivity_override
        return found

    # A trashed or hidden work's names made PRIVATE people; vault 0022 drops that level.
    assert (level(trashed.pk), level(hidden.pk)) == ("PRIVATE", "PRIVATE")
    call_command("migrate", verbosity=0)

    def credited(work_id: UUID, mode: PrivacyMode = PrivacyMode.PRIVATE) -> list[tuple[str, str]]:
        return [(c.person.name, c.role) for c in people.list_credits(work_id, mode=mode)]

    assert credited(story.pk) == [("Tác giả A", "author"), ("Tác giả B", "author")]
    assert credited(film.pk) == [
        ("Đạo diễn C", "director"), ("Diễn viên D", "actor"), ("Diễn viên E", "actor"),
    ]  # fmt: skip
    assert Person.objects.filter(names__normalized=normalize_name("Nguyễn Văn A")).count() == 3
    assert Credit.objects.get(work_id=film.pk, role="director").person_id == known.pk  # reused
    # The same name on a hidden story is another person, whose credit stays hidden with it.
    assert Person.objects.filter(names__normalized="tác giả a").count() == 2
    assert credited(hidden.pk) == [("Tác giả A", "author")]
    with pytest.raises(vault.EntryNotFound):
        credited(hidden.pk, PrivacyMode.PUBLIC)
    # New people are in the name index (dedup) and the search index, as services would do.
    exact = vault.find_duplicates("Tác giả B", mode=PrivacyMode.PUBLIC, kind="people.person")
    assert len(exact.exact) == 1
    found = vault.search_global("diễn viên d", mode=PrivacyMode.PUBLIC, tag_ids=[])
    actor = Credit.objects.get(work_id=film.pk, position=2).person_id
    assert actor in [e.pk for g in found.groups for e in g.items]

    # The work's own document is rewritten: its review, no longer the typed names.
    def in_fiction(text: str) -> list[UUID]:
        page = vault.search_module(
            text, mode=PrivacyMode.PUBLIC, module="fiction", tag_ids=[], limit=10
        )
        return [e.pk for e in page.items]

    assert in_fiction("hay") == [story.pk]
    assert in_fiction("tác giả b") == []
    people_before = Person.objects.count()

    call_command("migrate", "people", "0005", verbosity=0)
    assert _typed("fiction_fiction", story.pk) == ("Tác giả A, Tác giả B",)
    assert _typed("film_film", film.pk) == ("Đạo diễn C", "Diễn viên D, Diễn viên E")
    call_command("migrate", verbosity=0)  # and forward again: the same people, no copies,
    # except for a name several people share (docstring: a known limit of a re-run). The way
    # back brings no level back, so the two hidden works' people are PUBLIC to the re-run:
    # one new person each for them, and one for "Tác giả A", now on two PUBLIC people.
    assert Person.objects.count() == people_before + 4
    assert credited(story.pk) == [("Tác giả A", "author"), ("Tác giả B", "author")]


def _triggers(table: str) -> dict[str, str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = %s", [table]
        )
        return dict(cursor.fetchall())


def _columns(table: str) -> set[str]:
    with connection.cursor() as cursor:
        return {c.name for c in connection.introspection.get_table_description(cursor, table)}


@pytest.mark.django_db(transaction=True)
def test_dropping_the_entry_level_keeps_rows_and_triggers_both_ways() -> None:
    from apps.vault.models import Entry

    previous = ("vault", "0021_sync_change_took")
    triggers = _triggers("vault_entry")
    assert {"vault_search_cleanup", "assistant_entry_cleanup"} <= set(triggers)
    call_command("migrate", *previous, verbosity=0)
    assert _triggers("vault_entry") == triggers
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old = old_apps.get_model("vault", "Entry")
    old_name = old_apps.get_model("vault", "EntryName")
    rows: tuple[dict[str, object], ...] = (
        {"nsfw": True, "rating": 9},
        {"sensitivity_override": "PRIVATE", "favorite": True},
        {"sensitivity_override": "PUBLIC", "nsfw": True},
        {"deleted_at": datetime(2026, 12, 22, tzinfo=UTC)},
    )
    for number, fields in enumerate(rows):
        row = old.objects.create(kind="fiction.fiction", **fields)
        old_name.objects.create(
            entry_id=row.pk, text=f"Mục thử {number}", normalized=f"mục thử {number}",
            language="vi", is_primary=True,
        )  # fmt: skip
    kept = ("id", "kind", "nsfw", "rating", "favorite", "deleted_at", "rev", "created_at",
            "updated_at", "names__text")  # fmt: skip
    before = list(old.objects.order_by("pk").values(*kept))
    try:
        call_command("migrate", "vault", verbosity=0)
        assert "sensitivity_override" not in _columns("vault_entry")
        assert list(Entry.objects.order_by("pk").values(*kept)) == before
        assert _triggers("vault_entry") == triggers

        call_command("migrate", *previous, verbosity=0)
        assert list(old.objects.order_by("pk").values(*kept)) == before
        assert not old.objects.filter(sensitivity_override__isnull=False).exists()
        assert _triggers("vault_entry") == triggers
        with pytest.raises(IntegrityError):  # the constraint is back too
            old.objects.update(sensitivity_override="other")
    finally:
        call_command("migrate", verbosity=0)
    assert list(Entry.objects.order_by("pk").values(*kept)) == before
    assert _triggers("vault_entry") == triggers


def _media_at(migration: str) -> Any:
    """Migrate `media` there; its historical picture model."""
    call_command("migrate", "media", migration, verbosity=0)
    state = MigrationExecutor(connection).loader.project_state([("media", migration)])
    return state.apps.get_model("media", "Media")


@pytest.mark.django_db(transaction=True)
def test_dropping_the_picture_mark_keeps_every_picture_both_ways() -> None:
    old = _media_at("0002_mediakey")
    entry = make_entry()
    for number, (primary, private) in enumerate(((True, False), (False, True), (False, False))):
        old.objects.create(
            entry_id=entry.pk, is_primary=primary, is_private=private, key=new_id(),
            content_type="image/png", size=100, width=24, height=18, sha256=f"{number:064x}",
            created_at=datetime(2026, 12, 22, tzinfo=UTC),
        )  # fmt: skip
    kept = [f.name for f in old._meta.fields if f.name != "is_private"]
    before = list(old.objects.order_by("pk").values(*kept))
    try:
        new = _media_at("0003_only_nsfw_hides")
        assert "is_private" not in _columns("media_media")
        assert list(new.objects.order_by("pk").values(*kept)) == before

        _media_at("0002_mediakey")
        assert list(old.objects.order_by("pk").values(*kept)) == before
        assert not old.objects.filter(is_private=True).exists()
        with pytest.raises(IntegrityError):  # the constraint is back too
            old.objects.update(is_private=True)
    finally:
        call_command("migrate", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_dropping_the_picture_key_keeps_every_picture() -> None:
    old = _media_at("0003_only_nsfw_hides")
    entry = make_entry()
    for number in range(2):
        old.objects.create(
            entry_id=entry.pk, is_primary=number == 0, key=new_id(),
            content_type="image/png", size=100, width=24, height=18, sha256=f"{number:064x}",
            created_at=datetime(2026, 12, 22, tzinfo=UTC),
        )  # fmt: skip
    kept = [f.name for f in old._meta.fields if f.name != "key"]
    before = list(old.objects.order_by("pk").values(*kept))
    try:
        new = _media_at("0004_sync_key_seals_pictures")
        assert {f.name for f in new._meta.fields} == set(kept)
        assert "key" not in _columns("media_media")
        assert "media_mediakey" not in connection.introspection.table_names()
        assert list(new.objects.order_by("pk").values(*kept)) == before
    finally:
        call_command("migrate", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_adding_media_trash_keeps_existing_pictures_live_and_main() -> None:
    old = _media_at("0004_sync_key_seals_pictures")
    entry = make_entry()
    first = old.objects.create(
        entry_id=entry.pk, is_primary=True,
        content_type="image/png", size=100, width=24, height=18, sha256="a" * 64,
        created_at=datetime(2026, 12, 22, tzinfo=UTC),
    )  # fmt: skip
    second = old.objects.create(
        entry_id=entry.pk, is_primary=False,
        content_type="image/png", size=100, width=24, height=18, sha256="b" * 64,
        created_at=datetime(2026, 12, 22, tzinfo=UTC),
    )  # fmt: skip
    try:
        new = _media_at("0005_media_trash")
        assert "deleted_at" in _columns("media_media")
        live_first = new.objects.get(pk=first.pk)
        live_second = new.objects.get(pk=second.pk)
        assert (live_first.deleted_at, live_first.is_primary) == (None, True)
        assert (live_second.deleted_at, live_second.is_primary) == (None, False)
        with pytest.raises(IntegrityError):
            new.objects.filter(pk=first.pk).update(deleted_at=datetime(2026, 12, 29, tzinfo=UTC))
        _media_at("0004_sync_key_seals_pictures")
        assert "deleted_at" not in _columns("media_media")
    finally:
        call_command("migrate", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_adding_media_caption_migrates_forward_and_backward() -> None:
    old = _media_at("0005_media_trash")
    entry = make_entry()
    picture = old.objects.create(
        entry_id=entry.pk, is_primary=True,
        content_type="image/png", size=100, width=24, height=18, sha256="c" * 64,
        created_at=datetime(2026, 12, 29, tzinfo=UTC),
    )  # fmt: skip
    try:
        new = _media_at("0006_media_caption")
        assert "caption" in _columns("media_media")
        row = new.objects.get(pk=picture.pk)
        assert row.caption == ""
        new.objects.filter(pk=picture.pk).update(caption="Bàn cạnh cửa sổ")
        assert new.objects.get(pk=picture.pk).caption == "Bàn cạnh cửa sổ"

        _media_at("0005_media_trash")
        assert "caption" not in _columns("media_media")
        assert old.objects.get(pk=picture.pk).is_primary is True
    finally:
        call_command("migrate", verbosity=0)


BEFORE_FIRST_CHANGES = [("vault", "0013_sync_changes"), ("people", "0007_sync_revs")]
SEEDED_TAG = UUID("01a21261-aef7-76da-9745-1528787655e6")  # "HE" (vault 0007)


@pytest.mark.django_db(transaction=True)
def test_first_changes_record_every_existing_record_but_seeded_rows() -> None:
    from apps.people.models import Platform
    from apps.vault.models import Country, SyncChange, Tag
    from shared.ids import SEED_REV

    # transaction=True tests start from flushed tables: seed again, then step back.
    call_command("migrate", "vault", "0006", verbosity=0)
    call_command("migrate", verbosity=0)
    call_command("migrate", "vault", "0013", verbosity=0)  # people 0008 goes back too
    apps = MigrationExecutor(connection).loader.project_state(BEFORE_FIRST_CHANGES).apps
    entry = apps.get_model("vault", "Entry").objects.create(kind="fiction.fiction")
    group = apps.get_model("vault", "TagGroup").objects.get(name="Khác")
    own_tag = apps.get_model("vault", "Tag").objects.create(
        group=group, name="Tag riêng", normalized="tag riêng"
    )
    own_platform = apps.get_model("people", "Platform").objects.create(
        name="Nền tảng riêng", normalized="nền tảng riêng"
    )
    person = apps.get_model("people", "Person")
    a, b = (person.objects.create(kind="people.person", role="creator") for _ in range(2))
    link = apps.get_model("people", "Relationship").objects.create(
        person_a=min(a, b, key=lambda p: p.pk), person_b=max(a, b, key=lambda p: p.pk),
        kind="friend",
    )  # fmt: skip
    credit = apps.get_model("people", "Credit").objects.create(
        work_id=entry.pk, person=a, role="author", position=1
    )
    # An entry made after vault 0015 ran (as people 0006 can): people 0008 records it.
    call_command("migrate", "vault", "0021", verbosity=0)  # `apps` still knows the old columns
    late = apps.get_model("vault", "Entry").objects.create(kind="fiction.fiction")
    call_command("migrate", verbosity=0)

    def recorded(entity: str) -> set[UUID]:
        return set(SyncChange.objects.filter(entity=entity).values_list("entity_id", flat=True))

    assert recorded("vault.entry") == {entry.pk, a.pk, b.pk, late.pk}
    assert SyncChange.objects.get(entity_id=entry.pk).rev == entry.rev  # its current rev
    assert recorded("people.relationship") == {link.pk}
    assert recorded("people.credit") == {credit.pk}
    assert recorded("vault.tag") == {own_tag.pk}
    assert recorded("people.platform") == {own_platform.pk}
    assert not SyncChange.objects.filter(base_rev__isnull=False).exists()  # all new records
    # Seeded rows: the same fixed rev on both machines, and no change.
    assert Tag.objects.get(pk=SEEDED_TAG).rev == SEED_REV
    assert set(Country.objects.values_list("rev", flat=True)) == {SEED_REV}
    assert set(Platform.objects.filter(seeded=True).values_list("rev", flat=True)) == {SEED_REV}
    assert Tag.objects.get(pk=own_tag.pk).rev == SyncChange.objects.get(entity_id=own_tag.pk).rev

    call_command("migrate", "vault", "0014", verbosity=0)  # back: the changes go
    assert not SyncChange.objects.exists()
    call_command("migrate", "vault", "0012", verbosity=0)  # and the rev columns
    call_command("migrate", "people", "0006", verbosity=0)
    tables = {
        table: {
            c.name
            for c in connection.introspection.get_table_description(connection.cursor(), table)
        }
        for table in ("vault_tag", "people_credit")
    }
    assert all("rev" not in columns for columns in tables.values())
    call_command("migrate", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_finance_seeds_are_fixed_and_idempotent() -> None:
    from apps.finance.models import Category
    from apps.vault.models import SyncChange
    from shared.ids import SEED_REV

    call_command("migrate", "finance", "0001", verbosity=0)
    call_command("migrate", "finance", verbosity=0)
    baseline = set(Category.objects.values_list("pk", "name", "flow", "seeded", "rev"))
    assert len(baseline) == 15
    assert {name for _, name, flow, _, _ in baseline if flow == "expense"} == {
        "Ăn uống",
        "Đi lại",
        "Nhà ở",
        "Hóa đơn",
        "Mua sắm",
        "Giải trí",
        "Sức khỏe",
        "Giáo dục",
        "Quà tặng",
        "Khác",
    }
    assert {name for _, name, flow, _, _ in baseline if flow == "income"} == {
        "Lương",
        "Thưởng",
        "Lãi",
        "Được cho",
        "Khác",
    }
    assert all(pk.version == 7 and seeded and rev == SEED_REV for pk, _, _, seeded, rev in baseline)
    assert not SyncChange.objects.filter(entity="finance.category").exists()

    call_command("migrate", "finance", "zero", verbosity=0)
    assert {"finance_wallet", "finance_category"}.isdisjoint(connection.introspection.table_names())
    call_command("migrate", "finance", "0001", verbosity=0)
    old_category = (
        MigrationExecutor(connection)
        .loader.project_state([("finance", "0001_initial")])
        .apps.get_model("finance", "Category")
    )
    own = old_category.objects.create(
        name="Đi lại", normalized=normalize_name("Đi lại"), flow="expense"
    )
    first_id = UUID("01a26cdb-d37f-7551-a269-f33a2b7be60b")
    old_category.objects.create(
        pk=first_id, name="Thử CANARY-PRIVATE", normalized="thử canary-private", flow="expense"
    )
    count = SyncChange.objects.count()
    for _ in range(2):
        call_command("migrate", "finance", verbosity=0)
        assert Category.objects.count() == 15
        assert Category.objects.filter(pk=own.pk, name="Đi lại", seeded=False).exists()
        assert Category.objects.get(pk=first_id).name == "Thử CANARY-PRIVATE"
        call_command("migrate", "finance", "0001", verbosity=0)
    assert SyncChange.objects.count() == count
    call_command("migrate", "finance", "zero", verbosity=0)
    call_command("migrate", "finance", verbosity=0)
    assert set(Category.objects.values_list("pk", "name", "flow", "seeded", "rev")) == baseline


@pytest.mark.django_db(transaction=True)
def test_finance_not_duplicate_migrates_forward_and_backward() -> None:
    from datetime import date

    from apps.finance.models import Category, LedgerEntry, Wallet
    from apps.vault.models import Currency

    currency = Currency.objects.create(
        code="TST", name_vi="Thử", name_en="Test", symbol="T", minor_units=0
    )
    wallet = Wallet.objects.create(
        kind="finance.wallet",
        wallet_type="cash",
        currency=currency,
        opening_balance=0,
        opened_on=date(2026, 1, 1),
    )
    category = Category.objects.create(name="Thử", normalized="thử", flow="expense")
    previous = ("finance", "0006_wallet_help_texts")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_ledger = old_apps.get_model("finance", "LedgerEntry")
    entry_id = old_ledger.objects.create(
        flow="expense",
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount=45_000,
        occurred_on=date(2026, 12, 1),
        note="Ghi chú thử",
    ).pk
    try:
        call_command("migrate", "finance", verbosity=0)
        migrated = LedgerEntry.objects.get(pk=entry_id)
        assert (migrated.amount, migrated.note, migrated.not_duplicate) == (
            45_000,
            "Ghi chú thử",
            False,
        )
        call_command("migrate", *previous, verbosity=0)
        reverted = old_ledger.objects.get(pk=entry_id)
        assert (reverted.amount, reverted.note) == (45_000, "Ghi chú thử")
    finally:
        call_command("migrate", "finance", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_finance_wallet_check_migrates_forward_and_backward() -> None:
    from datetime import date

    from apps.finance.models import Wallet, WalletCheck
    from apps.vault.models import Currency

    currency = Currency.objects.create(
        code="TCK", name_vi="Thử đối chiếu", name_en="Check test", symbol="T", minor_units=0
    )
    wallet = Wallet.objects.create(
        kind="finance.wallet",
        wallet_type="cash",
        currency=currency,
        opening_balance=100_000,
        opened_on=date(2026, 1, 1),
    )
    previous = ("finance", "0007_ledgerentry_not_duplicate")
    check_id = WalletCheck.objects.create(
        wallet=wallet, checked_on=date(2026, 12, 1), balance=100_000
    ).pk
    assert WalletCheck.objects.filter(pk=check_id).exists()
    try:
        call_command("migrate", *previous, verbosity=0)
        assert "finance_walletcheck" not in connection.introspection.table_names()
        assert Wallet.objects.filter(pk=wallet.pk).exists()
        call_command("migrate", "finance", verbosity=0)
        assert "finance_walletcheck" in connection.introspection.table_names()
        recreated = WalletCheck.objects.create(
            wallet=wallet, checked_on=date(2026, 12, 2), balance=-50_000
        )
        assert recreated.balance == -50_000
    finally:
        call_command("migrate", "finance", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_finance_budget_migrates_forward_and_backward() -> None:
    from datetime import date

    from apps.finance.models import Budget, Category, CategoryFlow
    from apps.vault.models import Currency

    currency = Currency.objects.create(
        code="TBG", name_vi="Thử ngân sách", name_en="Budget test", symbol="B", minor_units=0
    )
    category = Category.objects.create(
        name="Thử ngân sách", normalized="thu ngan sach", flow=CategoryFlow.EXPENSE
    )
    previous = ("finance", "0008_wallet_check")
    budget_id = Budget.objects.create(
        category=category, currency=currency, month=date(2026, 12, 1), amount=100_000
    ).pk
    assert Budget.objects.filter(pk=budget_id).exists()
    try:
        call_command("migrate", *previous, verbosity=0)
        assert "finance_budget" not in connection.introspection.table_names()
        assert Category.objects.filter(pk=category.pk).exists()
        call_command("migrate", "finance", verbosity=0)
        assert "finance_budget" in connection.introspection.table_names()
        recreated = Budget.objects.create(
            category=category, currency=currency, month=date(2027, 1, 1), month_amount=50_000
        )
        assert recreated.month_amount == 50_000
        with pytest.raises(IntegrityError):
            Budget.objects.create(
                category=category, currency=currency, month=date(2027, 1, 15), amount=10_000
            )
    finally:
        call_command("migrate", "finance", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_finance_repeats_migrates_forward_and_backward() -> None:
    from datetime import date

    from apps.finance.models import (
        Category,
        CategoryFlow,
        LedgerEntry,
        LedgerFlow,
        LedgerSource,
        Recurring,
        RecurringTurn,
        RepeatUnit,
        TurnState,
        Wallet,
    )
    from apps.vault.models import Currency

    currency = Currency.objects.create(
        code="TRP", name_vi="Thử lặp lại", name_en="Repeat test", symbol="R", minor_units=0
    )
    wallet = Wallet.objects.create(
        kind="finance.wallet",
        wallet_type="cash",
        currency=currency,
        opening_balance=100_000,
        opened_on=date(2026, 1, 1),
    )
    category = Category.objects.create(
        name="Thử lặp lại", normalized="thu lap lai", flow=CategoryFlow.EXPENSE
    )
    previous = ("finance", "0009_budget")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_ledger = old_apps.get_model("finance", "LedgerEntry")
    entry_id = old_ledger.objects.create(
        flow="expense",
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount=45_000,
        occurred_on=date(2026, 12, 1),
        note="Giao dịch trước lặp lại",
    ).pk
    try:
        assert "finance_recurring" not in connection.introspection.table_names()
        assert "finance_recurringturn" not in connection.introspection.table_names()

        call_command("migrate", "finance", verbosity=0)
        assert "finance_recurring" in connection.introspection.table_names()
        assert "finance_recurringturn" in connection.introspection.table_names()
        migrated = LedgerEntry.objects.get(pk=entry_id)
        assert migrated.source == LedgerSource.MANUAL

        repeat = Recurring.objects.create(
            name="Tiền nhà",
            flow=LedgerFlow.EXPENSE,
            wallet=wallet,
            category=category,
            amount=4_000_000,
            unit=RepeatUnit.MONTH,
            every=1,
            first_on=date(2027, 1, 5),
            remind_from=date(2027, 1, 1),
        )
        turn = RecurringTurn.objects.create(
            recurring=repeat,
            due_on=date(2027, 1, 5),
            state=TurnState.RECORDED,
            entry=migrated,
        )
        assert turn.entry_id == migrated.pk
        with pytest.raises(IntegrityError), transaction.atomic():
            RecurringTurn.objects.create(
                recurring=repeat,
                due_on=date(2027, 2, 5),
                state=TurnState.SKIPPED,
                entry=migrated,
            )

        call_command("migrate", *previous, verbosity=0)
        assert "finance_recurring" not in connection.introspection.table_names()
        assert "finance_recurringturn" not in connection.introspection.table_names()
        assert old_ledger.objects.filter(pk=entry_id).exists()
    finally:
        call_command("migrate", "finance", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_finance_bank_mail_migrates_forward_and_backward() -> None:
    from datetime import UTC, date, datetime

    from apps.finance.models import (
        BankMail,
        BankMailKind,
        Category,
        CategoryFlow,
        LedgerEntry,
        LedgerFlow,
        LedgerSource,
        MailProblem,
        MailState,
        Wallet,
    )
    from apps.vault.models import Currency

    currency = Currency.objects.create(
        code="TBM", name_vi="Thử thư ngân hàng", name_en="Bank mail test", symbol="B", minor_units=0
    )
    wallet = Wallet.objects.create(
        kind="finance.wallet",
        wallet_type="bank",
        currency=currency,
        opening_balance=100_000,
        opened_on=date(2026, 1, 1),
    )
    category = Category.objects.create(
        name="Thử thư ngân hàng", normalized="thu thu ngan hang", flow=CategoryFlow.EXPENSE
    )
    previous = ("finance", "0010_repeats")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old_ledger = old_apps.get_model("finance", "LedgerEntry")
    entry_id = old_ledger.objects.create(
        flow="expense",
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount=45_000,
        occurred_on=date(2026, 12, 1),
        note="Giao dịch trước thư ngân hàng",
    ).pk
    try:
        assert "finance_bankmail" not in connection.introspection.table_names()

        call_command("migrate", "finance", verbosity=0)
        assert "finance_bankmail" in connection.introspection.table_names()
        migrated_wallet = Wallet.objects.get(pk=wallet.pk)
        assert migrated_wallet.mail_tails == ""
        migrated_entry = LedgerEntry.objects.get(pk=entry_id)
        assert (migrated_entry.mail_id, migrated_entry.remember) == (None, False)

        mail = BankMail.objects.create(
            kind=BankMailKind.MB_CARD,
            message_id="mig123",
            mailbox="a" * 64,
            sent_at=datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
            occurred_at=datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
            amount_text="45000",
            currency_code="VND",
            payee="TIEM THU",
            tail="4321",
            problem=MailProblem.NONE,
            state=MailState.SETTLED,
            round=0,
        )
        mail_entry = LedgerEntry.objects.create(
            flow=LedgerFlow.EXPENSE,
            wallet=wallet,
            category=category,
            amount=45_000,
            occurred_on=date(2026, 12, 25),
            note="TIEM THU",
            source=LedgerSource.MAIL,
            mail=mail,
            remember=True,
        )
        assert mail_entry.mail_id == mail.pk
        with pytest.raises(IntegrityError), transaction.atomic():
            BankMail.objects.create(
                kind=BankMailKind.MB_CARD,
                message_id="mig124",
                mailbox="a" * 64,
                sent_at=datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
                subject="Tiêu đề sai trạng thái",
                problem=MailProblem.NONE,
                state=MailState.WAITING,
                round=0,
            )

        call_command("migrate", *previous, verbosity=0)
        assert "finance_bankmail" not in connection.introspection.table_names()
        assert old_ledger.objects.filter(pk=entry_id).exists()
    finally:
        call_command("migrate", "finance", verbosity=0)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("app", "number"),
    [
        ("fiction", "0003"),
        ("film", "0004"),
        ("finance", "0003"),
        ("people", "0009"),
        ("sync", "0012"),
        ("users", "0004"),
        ("vault", "0017"),
        ("vault", "0018"),
        ("vault", "0020"),
        ("people", "0010"),
        ("sync", "0013"),
        ("sync", "0018"),
    ],
)
def test_vietnamese_migration_has_no_sql_in_either_direction(app: str, number: str) -> None:
    from io import StringIO

    for backwards in (False, True):
        sql = StringIO()
        call_command("sqlmigrate", app, number, backwards=backwards, stdout=sql)
        assert all(
            not line.strip() or line.startswith("--") or line in {"BEGIN;", "COMMIT;"}
            for line in sql.getvalue().splitlines()
        ), sql.getvalue()


@pytest.mark.django_db(transaction=True)
def test_assistant_chunk_cleanup_triggers_are_reversible() -> None:
    def installed() -> set[str]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
            return {name for (name,) in cursor.fetchall()} & {
                "assistant_entry_cleanup",
                "assistant_chunk_cleanup",
            }

    expected = {"assistant_entry_cleanup", "assistant_chunk_cleanup"}
    assert installed() == expected
    try:
        call_command("migrate", "assistant", "0001", verbosity=0)
        assert not installed()
    finally:
        call_command("migrate", "assistant", verbosity=0)
    assert installed() == expected


def _word_rows(table: str) -> dict[int, tuple[str, str, str]]:
    sql = {
        "all": "SELECT rowid, title, path, body FROM assistant_words_all",
        "public": "SELECT rowid, title, path, body FROM assistant_words_public",
    }
    with connection.cursor() as cursor:
        cursor.execute(sql[table])
        return {number: (title, path, body) for number, title, path, body in cursor.fetchall()}


@pytest.mark.django_db(transaction=True)
def test_dropping_the_chunk_level_drops_nsfw_chunks_and_keeps_the_rest_both_ways() -> None:
    from apps.assistant.models import Chunk

    previous = ("assistant", "0002_chunk_cleanup")
    call_command("migrate", *previous, verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state([previous]).apps
    old = old_apps.get_model("assistant", "Chunk")
    normal, other, nsfw = make_entry(), make_entry(), make_entry(nsfw=True)
    page_id = new_id()  # a page of a source no longer configured, PRIVATE until now
    owners = ((normal.pk, "PUBLIC"), (other.pk, "PUBLIC"), (nsfw.pk, "PRIVATE"),
              (nsfw.pk, "PRIVATE"), (page_id, "PRIVATE"))  # fmt: skip
    for number, (owner, level) in enumerate(owners, 1):
        text = f"{'CANARY-PRIVATE' if owner == nsfw.pk else 'normal'} {number}"
        old.objects.create(
            number=number, page_id=owner, source="fixture", order=number, title=text,
            path="path", body="body", sha256=f"{number:064x}", sensitivity=level,
            vector=b"test", vector_model="sample",
        )  # fmt: skip
        row = (number, normalize_name(text), "path", "body")
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO assistant_words_all (rowid, title, path, body) "
                           "VALUES (%s, %s, %s, %s)", row)  # fmt: skip
            if level == "PUBLIC":
                cursor.execute("INSERT INTO assistant_words_public (rowid, title, path, body) "
                               "VALUES (%s, %s, %s, %s)", row)  # fmt: skip
    kept = [field.name for field in Chunk._meta.fields]
    assert "sensitivity" not in kept
    before = list(old.objects.exclude(page_id=nsfw.pk).order_by("number").values(*kept))
    words = {number: (f"normal {number}", "path", "body") for number in (1, 2, 5)}
    try:
        call_command("migrate", "assistant", verbosity=0)
        assert "sensitivity" not in _columns("assistant_chunk")
        assert "assistant_words_public" not in connection.introspection.table_names()
        assert list(Chunk.objects.order_by("number").values(*kept)) == before
        assert _word_rows("all") == words

        call_command("migrate", *previous, verbosity=0)
        assert list(old.objects.order_by("number").values(*kept)) == before
        assert set(old.objects.values_list("sensitivity", flat=True)) == {"PUBLIC"}
        assert _word_rows("public") == _word_rows("all") == words
        # The old triggers: a chunk takes its words along, an entry its chunks.
        old.objects.get(number=1).delete()
        assert set(_word_rows("public")) == set(_word_rows("all")) == {2, 5}
        other.delete()
        assert set(_word_rows("public")) == set(_word_rows("all")) == {5}
    finally:
        call_command("migrate", verbosity=0)
    assert list(Chunk.objects.values_list("number", flat=True)) == [5]
    Chunk.objects.all().delete()  # the new trigger
    assert not _word_rows("all")


@pytest.mark.django_db(transaction=True)
def test_removing_film_progress_watched_and_runs_keeps_story_and_episodes() -> None:
    from datetime import date

    from apps.fiction.models import Fiction
    from apps.film.models import Episode, Film

    previous = [
        ("vault", "0023_work_runs"),
        ("film", "0004_vietnamese"),
        ("fiction", "0003_vietnamese"),
    ]
    call_command("migrate", "film", "0004_vietnamese", verbosity=0)
    call_command("migrate", "fiction", "0003_vietnamese", verbosity=0)
    call_command("migrate", "vault", "0023_work_runs", verbosity=0)
    old_apps = MigrationExecutor(connection).loader.project_state(previous).apps
    old_film = old_apps.get_model("film", "Film")
    old_episode = old_apps.get_model("film", "Episode")
    old_fiction = old_apps.get_model("fiction", "Fiction")
    old_run = old_apps.get_model("vault", "WorkRun")

    movie = old_film.objects.create(
        kind="film.film",
        format="series",
        style="animation",
        status="in_progress",
        progress="S1E2",
        review="Nhận xét phim",
    )
    ep = old_episode.objects.create(
        film_id=movie.pk,
        season=1,
        number=1,
        title="Tập mở đầu",
        watched=True,
        watched_on=date(2026, 5, 1),
    )
    film_run = old_run.objects.create(
        entry_id=movie.pk, status="done", started_on="2025", ended_on="2026-05-01", note="Lần xem"
    )
    story = old_fiction.objects.create(
        kind="fiction.fiction",
        format="text",
        status="in_progress",
        progress="Chương 15.5",
        review="Nhận xét truyện",
    )
    story_run = old_run.objects.create(
        entry_id=story.pk, status="done", started_on="2019", ended_on="2020-05", note="Lần đọc"
    )

    try:
        after_film = [
            ("vault", "0024_story_runs_only"),
            ("film", "0005_drop_watched_progress"),
            ("fiction", "0003_vietnamese"),
        ]
        call_command("migrate", "vault", "0024_story_runs_only", verbosity=0)
        call_command("migrate", "film", "0005_drop_watched_progress", verbosity=0)
        assert "progress" not in _columns("film_film")
        assert {"watched", "watched_on"}.isdisjoint(_columns("film_episode"))
        assert "progress" in _columns("fiction_fiction")

        migrated_apps = MigrationExecutor(connection).loader.project_state(after_film).apps
        migrated_story_model = migrated_apps.get_model("fiction", "Fiction")
        migrated_film_model = migrated_apps.get_model("film", "Film")
        migrated_ep_model = migrated_apps.get_model("film", "Episode")
        migrated_run_model = migrated_apps.get_model("vault", "WorkRun")

        migrated_film = migrated_film_model.objects.get(pk=movie.pk)
        assert (migrated_film.format, migrated_film.style, migrated_film.review) == (
            "series",
            "animation",
            "Nhận xét phim",
        )
        migrated_ep = migrated_ep_model.objects.get(pk=ep.pk)
        assert (migrated_ep.film_id, migrated_ep.season, migrated_ep.number, migrated_ep.title) == (
            movie.pk,
            1,
            1,
            "Tập mở đầu",
        )
        assert not migrated_run_model.objects.filter(pk=film_run.pk).exists()

        migrated_story = migrated_story_model.objects.get(pk=story.pk)
        assert (migrated_story.progress, migrated_story.review) == (
            "Chương 15.5",
            "Nhận xét truyện",
        )
        migrated_run = migrated_run_model.objects.get(pk=story_run.pk)
        assert (
            migrated_run.entry_id,
            migrated_run.status,
            migrated_run.started_on,
            migrated_run.ended_on,
            migrated_run.note,
        ) == (story.pk, "done", "2019", "2020-05", "Lần đọc")

        # Reversing both migrations restores the old columns while keeping the story and episode;
        # deleted film runs do not come back (RunPython.noop).
        call_command("migrate", "film", "0004_vietnamese", verbosity=0)
        call_command("migrate", "vault", "0023_work_runs", verbosity=0)
        assert "progress" in _columns("film_film")
        assert {"watched", "watched_on"} <= _columns("film_episode")
        assert old_film.objects.filter(pk=movie.pk).exists()
        assert old_episode.objects.filter(pk=ep.pk, title="Tập mở đầu").exists()
        assert not old_run.objects.filter(pk=film_run.pk).exists()
        assert old_fiction.objects.get(pk=story.pk).progress == "Chương 15.5"
        assert old_run.objects.filter(pk=story_run.pk).exists()
    finally:
        call_command("migrate", verbosity=0)
    assert Film.objects.filter(pk=movie.pk).exists()
    assert Episode.objects.filter(pk=ep.pk).exists()
    assert Fiction.objects.get(pk=story.pk).review == "Nhận xét truyện"


@pytest.mark.django_db(transaction=True)
def test_fiction_chapters_and_progress_migration_drops_old_progress_and_keeps_chapter_count() -> (
    None
):
    from apps.fiction.models import Chapter, Fiction

    before = ("fiction", "0003_vietnamese")
    call_command("migrate", *before, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [node for node in executor.loader.graph.leaf_nodes() if node[0] != "fiction"] + [
        before
    ]
    old_apps = executor.loader.project_state(targets).apps
    old_fiction = old_apps.get_model("fiction", "Fiction")
    story = old_fiction.objects.create(
        kind="fiction.fiction",
        format="text",
        chapter_count=120,
        progress="Chương 15.5",
        review="Nhận xét giữ nguyên",
    )

    try:
        call_command("migrate", verbosity=0)
        cols = _columns("fiction_fiction")
        assert "progress" not in cols
        assert {"volume_chapters", "progress_volume", "progress_kind", "progress_number"} <= cols
        assert "fiction_chapter" in set(connection.introspection.table_names())

        migrated = Fiction.objects.get(pk=story.pk)
        assert (
            migrated.chapter_count,
            migrated.volume_chapters,
            migrated.progress_volume,
            migrated.progress_kind,
            migrated.progress_number,
            migrated.progress_place,
            migrated.review,
        ) == (120, "", 0, "", None, None, "Nhận xét giữ nguyên")
        assert not Chapter.objects.exists()

        # Reversing drops fiction_chapter and the new columns, keeping chapter_count.
        call_command("migrate", *before, verbosity=0)
        assert "progress" in _columns("fiction_fiction")
        assert "fiction_chapter" not in set(connection.introspection.table_names())
        restored = old_fiction.objects.get(pk=story.pk)
        assert (restored.chapter_count, restored.progress) == (120, "")
    finally:
        call_command("migrate", verbosity=0)
    assert Fiction.objects.get(pk=story.pk).chapter_count == 120


@pytest.mark.django_db(transaction=True)
def test_person_relationships_migration_drops_old_table_and_keeps_people_as_strangers() -> None:
    from apps.people import selectors
    from apps.people.models import Person, PersonRelationship, RelationshipKind

    before = ("people", "0010_review_vietnamese")
    call_command("migrate", *before, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [node for node in executor.loader.graph.leaf_nodes() if node[0] != "people"] + [
        before
    ]
    old_apps = executor.loader.project_state(targets).apps
    old_person = old_apps.get_model("people", "Person")
    old_relationship = old_apps.get_model("people", "Relationship")
    a = old_person.objects.create(kind="people.person", role="acquaintance")
    b = old_person.objects.create(kind="people.person", role="creator")
    old_relationship.objects.create(
        person_a=min(a, b, key=lambda p: p.pk),
        person_b=max(a, b, key=lambda p: p.pk),
        kind="friend",
        in_contact=True,
        description="bạn cũ",
    )

    try:
        call_command("migrate", verbosity=0)
        tables = set(connection.introspection.table_names())
        assert "people_relationship" not in tables
        assert "people_personrelationship" in tables
        assert not PersonRelationship.objects.exists()
        for pk in (a.pk, b.pk):
            person = selectors.get_person(pk, mode=PrivacyMode.PRIVATE)
            assert (person.relationship_note, person.lost_contact) == ("", False)
            assert selectors.relationship_kinds(person) == [RelationshipKind.STRANGER]
            assert selectors.relationship_text(person) == "Người lạ"

        # Reversing recreates the old table and drops the new columns while keeping both people.
        call_command("migrate", *before, verbosity=0)
        reversed_tables = set(connection.introspection.table_names())
        assert "people_relationship" in reversed_tables
        assert "people_personrelationship" not in reversed_tables
        assert old_person.objects.filter(pk__in=[a.pk, b.pk]).count() == 2
    finally:
        call_command("migrate", verbosity=0)
    assert Person.objects.filter(pk__in=[a.pk, b.pk]).count() == 2


@pytest.mark.django_db(transaction=True)
def test_film_episode_part_migration_keeps_episodes_with_distinct_revs() -> None:
    from apps.film.models import Episode, Film

    before = ("film", "0005_drop_watched_progress")
    call_command("migrate", *before, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [node for node in executor.loader.graph.leaf_nodes() if node[0] != "film"] + [before]
    old_apps = executor.loader.project_state(targets).apps
    old_film = old_apps.get_model("film", "Film")
    old_episode = old_apps.get_model("film", "Episode")
    movie = old_film.objects.create(
        kind="film.film",
        format="series",
        style="live_action",
        review="Nhận xét giữ nguyên",
    )
    ep1 = old_episode.objects.create(film=movie, season=1, number=1, title="Tập một")
    ep2 = old_episode.objects.create(film=movie, season=1, number=2, title="Tập hai")

    try:
        call_command("migrate", verbosity=0)
        assert {"rev", "marked", "note", "summary"} <= _columns("film_episode")
        migrated = list(Episode.objects.filter(film_id=movie.pk).order_by("season", "number"))
        assert [
            (e.pk, e.season, e.number, e.title, e.marked, e.note, e.summary) for e in migrated
        ] == [
            (ep1.pk, 1, 1, "Tập một", False, "", ""),
            (ep2.pk, 1, 2, "Tập hai", False, "", ""),
        ]
        assert migrated[0].rev != migrated[1].rev
        assert all(e.rev.version == 7 for e in migrated)

        # Reversing drops the new columns and keeps both episodes with their ids and titles.
        call_command("migrate", *before, verbosity=0)
        assert {"rev", "marked", "note", "summary"}.isdisjoint(_columns("film_episode"))
        restored = list(old_episode.objects.filter(film_id=movie.pk).order_by("season", "number"))
        assert [(e.pk, e.title) for e in restored] == [(ep1.pk, "Tập một"), (ep2.pk, "Tập hai")]
    finally:
        call_command("migrate", verbosity=0)
    assert Film.objects.filter(pk=movie.pk).exists()
    assert Episode.objects.filter(film_id=movie.pk).count() == 2


@pytest.mark.django_db(transaction=True)
def test_work_summary_ideas_and_workarc_migrations_keep_existing_works_with_empty_new_texts() -> (
    None
):
    from decimal import Decimal

    from apps.fiction.models import Fiction
    from apps.film.models import Film
    from apps.vault.models import WorkArc

    prev_vault = ("vault", "0024_story_runs_only")
    prev_fiction = ("fiction", "0004_chapters_and_progress")
    prev_film = ("film", "0006_episode_part")
    call_command("migrate", *prev_fiction, verbosity=0)
    call_command("migrate", *prev_film, verbosity=0)
    call_command("migrate", *prev_vault, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [
        node
        for node in executor.loader.graph.leaf_nodes()
        if node[0] not in {"vault", "fiction", "film"}
    ] + [prev_vault, prev_fiction, prev_film]
    old_apps = executor.loader.project_state(targets).apps
    old_fiction = old_apps.get_model("fiction", "Fiction")
    old_film = old_apps.get_model("film", "Film")

    story = old_fiction.objects.create(
        kind="fiction.fiction",
        format="text",
        chapter_count=120,
        volume_chapters="40, 80",
        progress_volume=1,
        progress_kind="chapter",
        progress_number=Decimal("15.5"),
        review="Nhận xét truyện giữ nguyên",
    )
    movie = old_film.objects.create(
        kind="film.film",
        format="series",
        style="animation",
        review="Nhận xét phim giữ nguyên",
    )

    try:
        call_command("migrate", verbosity=0)
        assert "vault_workarc" in set(connection.introspection.table_names())
        assert {"summary", "ideas"} <= _columns("fiction_fiction")
        assert {"summary", "ideas"} <= _columns("film_film")

        migrated_story = Fiction.objects.get(pk=story.pk)
        assert (
            migrated_story.chapter_count,
            migrated_story.volume_chapters,
            migrated_story.progress_volume,
            migrated_story.progress_kind,
            migrated_story.progress_number,
            migrated_story.review,
            migrated_story.summary,
            migrated_story.ideas,
        ) == (
            120,
            "40, 80",
            1,
            "chapter",
            Decimal("15.50"),
            "Nhận xét truyện giữ nguyên",
            "",
            "",
        )
        migrated_film = Film.objects.get(pk=movie.pk)
        assert (
            migrated_film.format,
            migrated_film.style,
            migrated_film.review,
            migrated_film.summary,
            migrated_film.ideas,
        ) == ("series", "animation", "Nhận xét phim giữ nguyên", "", "")
        arc = WorkArc.objects.create(
            entry=migrated_story,
            name="Đại hội tông môn",
            normalized="đại hội tông môn",
            first_group=0,
            first=Decimal("40"),
            last_group=0,
            last=Decimal("62"),
            summary="Tóm tắt",
        )
        assert WorkArc.objects.filter(pk=arc.pk).exists()

        # Reversing drops vault_workarc and the new columns while keeping both works intact.
        call_command("migrate", *prev_fiction, verbosity=0)
        call_command("migrate", *prev_film, verbosity=0)
        call_command("migrate", *prev_vault, verbosity=0)
        assert "vault_workarc" not in set(connection.introspection.table_names())
        assert {"summary", "ideas"}.isdisjoint(_columns("fiction_fiction"))
        assert {"summary", "ideas"}.isdisjoint(_columns("film_film"))
        assert old_fiction.objects.get(pk=story.pk).review == "Nhận xét truyện giữ nguyên"
        assert old_film.objects.get(pk=movie.pk).review == "Nhận xét phim giữ nguyên"
    finally:
        call_command("migrate", verbosity=0)
    assert Fiction.objects.get(pk=story.pk).review == "Nhận xét truyện giữ nguyên"
    assert Film.objects.get(pk=movie.pk).review == "Nhận xét phim giữ nguyên"


@pytest.mark.django_db(transaction=True)
def test_removing_work_runs_drops_table_and_keeps_story_progress_and_chapters() -> None:
    from decimal import Decimal

    from apps.fiction.models import Chapter, Fiction

    before = ("vault", "0025_work_arc")
    call_command("migrate", *before, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [node for node in executor.loader.graph.leaf_nodes() if node[0] != "vault"] + [before]
    old_apps = executor.loader.project_state(targets).apps
    old_fiction = old_apps.get_model("fiction", "Fiction")
    old_chapter = old_apps.get_model("fiction", "Chapter")
    old_run = old_apps.get_model("vault", "WorkRun")

    story = old_fiction.objects.create(
        kind="fiction.fiction",
        format="text",
        status="in_progress",
        chapter_count=120,
        volume_chapters="40, 80",
        progress_volume=2,
        progress_kind="chapter",
        progress_number=Decimal("15.5"),
        review="Nhận xét giữ nguyên",
    )
    chapter = old_chapter.objects.create(
        story_id=story.pk,
        volume=2,
        kind="chapter",
        number=Decimal("15.5"),
        title="Chương hay",
        marked=True,
        note="Đoạn đáng nhớ giữ nguyên",
    )
    old_run.objects.create(
        entry_id=story.pk,
        status="done",
        started_on="2019",
        ended_on="2020-05",
        note="Lần đọc cũ",
    )

    try:
        call_command("migrate", verbosity=0)
        assert "vault_workrun" not in set(connection.introspection.table_names())

        migrated_story = Fiction.objects.get(pk=story.pk)
        assert (
            migrated_story.status,
            migrated_story.chapter_count,
            migrated_story.volume_chapters,
            migrated_story.progress_volume,
            migrated_story.progress_kind,
            migrated_story.progress_number,
            migrated_story.review,
        ) == (
            "in_progress",
            120,
            "40, 80",
            2,
            "chapter",
            Decimal("15.50"),
            "Nhận xét giữ nguyên",
        )
        migrated_chapter = Chapter.objects.get(pk=chapter.pk)
        assert (
            migrated_chapter.story_id,
            migrated_chapter.volume,
            migrated_chapter.kind,
            migrated_chapter.number,
            migrated_chapter.title,
            migrated_chapter.marked,
            migrated_chapter.note,
        ) == (
            story.pk,
            2,
            "chapter",
            Decimal("15.50"),
            "Chương hay",
            True,
            "Đoạn đáng nhớ giữ nguyên",
        )

        # Reversing recreates an empty table; deleted rows do not come back, story and chapter stay.
        call_command("migrate", *before, verbosity=0)
        assert "vault_workrun" in set(connection.introspection.table_names())
        assert not old_run.objects.exists()
        assert old_fiction.objects.get(pk=story.pk).progress_number == Decimal("15.50")
        assert old_chapter.objects.get(pk=chapter.pk).note == "Đoạn đáng nhớ giữ nguyên"
    finally:
        call_command("migrate", verbosity=0)
    assert "vault_workrun" not in set(connection.introspection.table_names())
    assert Fiction.objects.get(pk=story.pk).progress_number == Decimal("15.50")
    assert Chapter.objects.get(pk=chapter.pk).note == "Đoạn đáng nhớ giữ nguyên"


@pytest.mark.django_db(transaction=True)
def test_dropping_person_height_and_weight_keeps_other_fields_and_drops_columns() -> None:
    from apps.people.models import Person

    before = ("people", "0011_person_relationships")
    call_command("migrate", *before, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [node for node in executor.loader.graph.leaf_nodes() if node[0] != "people"] + [
        before
    ]
    old_apps = executor.loader.project_state(targets).apps
    old_person = old_apps.get_model("people", "Person")
    old_name = old_apps.get_model("vault", "EntryName")
    old_rel = old_apps.get_model("people", "PersonRelationship")

    person = old_person.objects.create(
        kind="people.person",
        role="acquaintance",
        relationship_note="bạn đại học",
        lost_contact=True,
        gender="female",
        birth_year=1995,
        birth_month=2,
        birth_day=14,
        height_cm=165,
        weight_kg=48,
        note="Ghi chú giữ nguyên",
    )
    old_name.objects.create(
        entry_id=person.pk,
        text="Người thử",
        language="vi",
        normalized=normalize_name("Người thử"),
        is_primary=True,
    )
    old_rel.objects.create(person_id=person.pk, kind="friend")

    try:
        call_command("migrate", "people", verbosity=0)
        columns = _columns("people_person")
        assert "height_cm" not in columns
        assert "weight_kg" not in columns

        migrated = Person.objects.get(pk=person.pk)
        assert (
            migrated.role,
            migrated.relationship_note,
            migrated.lost_contact,
            migrated.gender,
            migrated.birth_year,
            migrated.birth_month,
            migrated.birth_day,
            migrated.note,
        ) == (
            "acquaintance",
            "bạn đại học",
            True,
            "female",
            1995,
            2,
            14,
            "Ghi chú giữ nguyên",
        )
        assert list(migrated.names.values_list("text", flat=True)) == ["Người thử"]
        assert list(migrated.relationships.values_list("kind", flat=True)) == ["friend"]

        # Reversing restores the two columns (null) and their constraints; everything else stays.
        call_command("migrate", *before, verbosity=0)
        assert {"height_cm", "weight_kg"} <= _columns("people_person")
        restored = old_person.objects.get(pk=person.pk)
        assert (restored.height_cm, restored.weight_kg) == (None, None)
        assert (
            restored.birth_year,
            restored.birth_month,
            restored.birth_day,
            restored.note,
        ) == (1995, 2, 14, "Ghi chú giữ nguyên")
        with pytest.raises(IntegrityError), transaction.atomic():
            old_person.objects.filter(pk=person.pk).update(height_cm=10)
        with pytest.raises(IntegrityError), transaction.atomic():
            old_person.objects.filter(pk=person.pk).update(weight_kg=1000)
    finally:
        call_command("migrate", "people", verbosity=0)
    assert {"height_cm", "weight_kg"}.isdisjoint(_columns("people_person"))
    assert Person.objects.get(pk=person.pk).note == "Ghi chú giữ nguyên"


@pytest.mark.django_db(transaction=True)
def test_note_links_migrate_forward_and_backward_and_a_rebuild_fills_them() -> None:
    from apps.knowledge.models import Note, NoteLink
    from apps.knowledge.tests.factories import make_note

    note = make_note(body="[[Hạt]] [[Phin]]")
    try:
        call_command("migrate", "knowledge", "0001_initial", verbosity=0)
        assert "knowledge_notelink" not in connection.introspection.table_names()

        call_command("migrate", "knowledge", "0002_note_link", verbosity=0)
        assert Note.objects.get(pk=note.pk).body == "[[Hạt]] [[Phin]]"
        assert not NoteLink.objects.exists()  # the migration moves no data
        services.rebuild_search_index()
        assert list(NoteLink.objects.order_by("order").values_list("target", flat=True)) == [
            "hạt",
            "phin",
        ]
    finally:
        call_command("migrate", "knowledge", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_the_rule_of_a_collection_migrates_forward_and_backward() -> None:
    from apps.collection.models import Collection
    from apps.collection.tests.factories import make_collection

    row = make_collection("Bằng tay", description="Mô tả thử")
    try:
        call_command("migrate", "collection", "0001_initial", verbosity=0)
        assert "rule" not in _columns("collection_collection")

        call_command("migrate", "collection", "0002_collection_rule", verbosity=0)
        kept = Collection.objects.get(pk=row.pk)
        assert (kept.description, kept.rule) == ("Mô tả thử", None)
        assert Collection.objects.filter(rule__isnull=True).exists()  # by hand, as before
    finally:
        call_command("migrate", "collection", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_place_price_migrates_forward_and_backward() -> None:
    from apps.vault.models import Currency

    before = ("location", "0003_place_last_visited_on")
    after = ("location", "0004_place_price")
    call_command("migrate", *before, verbosity=0)
    executor = MigrationExecutor(connection)
    targets = [node for node in executor.loader.graph.leaf_nodes() if node[0] != "location"] + [
        before
    ]
    old_apps = executor.loader.project_state(targets).apps
    old_place = old_apps.get_model("location", "Place")
    place = old_place.objects.create(kind="location.place", street="12 Hoa Sữa")
    services.load_reference_data()
    vnd = Currency.objects.get(code="VND")
    try:
        call_command("migrate", *after, verbosity=0)
        assert {"price_low", "price_high", "currency_id"} <= _columns("location_place")
        new_executor = MigrationExecutor(connection)
        new_targets = [
            node for node in new_executor.loader.graph.leaf_nodes() if node[0] != "location"
        ] + [after]
        new_apps = new_executor.loader.project_state(new_targets).apps
        new_place = new_apps.get_model("location", "Place")
        row = new_place.objects.get(pk=place.pk)
        assert (row.street, row.price_low, row.price_high, row.currency_id) == (
            "12 Hoa Sữa",
            None,
            None,
            None,
        )
        new_place.objects.filter(pk=place.pk).update(
            price_low=50_000, price_high=80_000, currency_id=vnd.pk
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            new_place.objects.filter(pk=place.pk).update(price_high=50_000)
        with pytest.raises(IntegrityError), transaction.atomic():
            new_place.objects.filter(pk=place.pk).update(currency_id=None)

        call_command("migrate", *before, verbosity=0)
        assert {"price_low", "price_high", "currency_id"}.isdisjoint(_columns("location_place"))
        assert old_place.objects.get(pk=place.pk).street == "12 Hoa Sữa"
    finally:
        call_command("migrate", "location", verbosity=0)
