"""A bundle: the full state of each changed record, gzip'd JSON sealed with age
(docs/modules/sync.md → Slice 2)."""

from __future__ import annotations

import gzip
import json
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps

from apps.fiction.tests.factories import T0, make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.people import services as people
from apps.people.models import CreditRole, FollowStatus
from apps.people.tests.factories import make_person
from apps.sync import adapters, bundle, records
from apps.vault import internal
from apps.vault import services as vault
from apps.vault.models import Country, NameLanguage, SyncChange
from apps.vault.selectors import ReferenceList
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
SECRET = "một câu thật dài để thử"


def _populate() -> None:
    """At least one row of every synced model, with the canary in PRIVATE text."""
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    vault.add_name(story.pk, mode=PRIVATE, text="Alias", language=NameLanguage.EN,
                   primary=False, now=T0)  # fmt: skip
    group = vault.create_group(mode=PRIVATE, name="Nhóm")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    movie = make_film("Phim")
    film.update_film(movie.pk, mode=PRIVATE, now=T0, changes={"adapted_from": story.pk})
    film.add_episodes(movie.pk, mode=PRIVATE, now=T0, season=1, first=1, last=2)
    a, b = make_person("A"), make_person("B")
    people.add_relationship(a.pk, mode=PRIVATE, other_id=b.pk, kind="friend")
    people.add_credit(movie.pk, mode=PRIVATE, person_id=a.pk, role=CreditRole.DIRECTOR)
    platform = people.create_platform(mode=PRIVATE, name="Nền tảng")
    account = people.create_account(
        mode=PRIVATE, now=T0, names=[vault.NewName("Kênh", NameLanguage.VI)],
        platform_id=platform.pk, identity=people.AccountIdentity(handle="kenh"),
        person_id=a.pk,
    )  # fmt: skip
    people.add_decision(account.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED)
    vault.set_reference_common(
        ReferenceList.COUNTRY, Country.objects.get(code="VN").pk, mode=PRIVATE,
        common=not Country.objects.get(code="VN").common,
    )  # fmt: skip


def _seal_all() -> tuple[bytes, list[dict[str, Any]]]:
    items = records.pending_items(SyncChange.objects.all())
    data = bundle.make_bundle(items, machine="desktop", sequence=1, now=T0, secret=SECRET)
    return data, items


@pytest.mark.django_db
def test_every_synced_row_and_field_comes_back_from_a_bundle() -> None:
    _populate()
    data, items = _seal_all()
    opened = bundle.read_bundle(data, secret=SECRET)
    assert (opened.machine, opened.sequence) == ("desktop", 1)
    assert opened.changes == json.loads(json.dumps(items, default=bundle.encode))
    seen: set[str] = set()
    for item in opened.changes:
        for label, rows in records.rows_of(item["record"]).items():
            model = django_apps.get_model(label)
            seen.add(label)
            for row in rows:
                stored = internal.read_row(model, row[model._meta.pk.attname])
                assert stored is not None
                assert set(row) == internal.columns(model)  # no field left out
                for field in model._meta.local_concrete_fields:
                    if field.attname in row:  # every value back as the same Python value
                        value = field.to_python(row[field.attname])
                        assert value == stored[field.attname], (label, field.attname)
    # Every synced model of the record table travelled (Platform: the owner's one).
    assert seen >= {m._meta.label_lower for m in internal.synced_models()} - {
        "vault.language",
        "vault.currency",  # only edited rows travel; none edited here
    }


@pytest.mark.django_db
def test_several_changes_to_a_record_travel_once_from_the_first_base() -> None:
    story = make_fiction()
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=T0)
    changes = list(SyncChange.objects.filter(entity_id=story.pk).order_by("id"))
    [item] = records.pending_items(SyncChange.objects.filter(entity_id=story.pk))
    assert (item["base_rev"], item["rev"]) == (None, str(changes[-1].rev))
    assert item["record"]["entry"]["rating"] == 5


@pytest.mark.django_db
def test_a_record_made_and_deleted_before_sending_travels_not_at_all() -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm tạm")
    vault.delete_group(group.pk, mode=PRIVATE)
    assert records.pending_items(SyncChange.objects.filter(entity_id=group.pk)) == []
    kept = vault.create_group(mode=PRIVATE, name="Nhóm giữ")
    SyncChange.objects.filter(entity_id=kept.pk).update(sent_at=T0)  # the other side has it
    vault.delete_group(kept.pk, mode=PRIVATE)
    unsent = SyncChange.objects.filter(entity_id=kept.pk, sent_at__isnull=True)
    [tombstone] = records.pending_items(unsent)
    assert (tombstone["operation"], tombstone["record"]) == ("tombstone", None)


@pytest.mark.django_db
def test_no_plain_text_in_the_file() -> None:
    _populate()
    data, _ = _seal_all()
    assert data.startswith(b"age-encryption.org/v1")
    for secret in (b"CANARY-PRIVATE", "Truyện".encode(), SECRET.encode()):
        assert secret not in data


@pytest.mark.django_db
def test_a_bundle_that_cannot_be_read_says_so_and_nothing_more() -> None:
    make_fiction("Truyện CANARY-PRIVATE")
    data, _ = _seal_all()
    with pytest.raises(bundle.UnreadableBundle) as wrong:
        bundle.read_bundle(data, secret="một passphrase khác hẳn")
    assert "CANARY" not in str(wrong.value)
    assert SECRET not in str(wrong.value)
    damaged = data[:-40] + bytes(40)
    with pytest.raises(bundle.UnreadableBundle):
        bundle.read_bundle(damaged, secret=SECRET)
    with pytest.raises(bundle.UnreadableBundle):  # sealed, but not a gzip'd JSON
        bundle.read_bundle(adapters.seal(b"not a bundle", SECRET), secret=SECRET)


def _sealed(payload: dict[str, Any]) -> bytes:
    return adapters.seal(gzip.compress(json.dumps(payload).encode()), SECRET)


@pytest.mark.django_db
def test_an_unknown_format_or_a_newer_app_is_refused() -> None:
    good = {"format": "pv-sync", "version": 1, "machine": "laptop", "sequence": 3,
            "created_at": "2026-12-01T00:00:00+00:00", "schema": bundle.local_schema(),
            "changes": []}  # fmt: skip
    assert bundle.read_bundle(_sealed(good), secret=SECRET).sequence == 3
    for wrong in ({"format": "other"}, {"version": 2}):
        with pytest.raises(bundle.UnknownBundleFormat):
            bundle.read_bundle(_sealed({**good, **wrong}), secret=SECRET)
    newer = {**good["schema"], "vault": "9999_from_the_future"}  # type: ignore[dict-item]
    # A migration this database has not applied (here not even a file) is refused.
    with pytest.raises(bundle.NewerSchema):
        bundle.read_bundle(_sealed({**good, "schema": newer}), secret=SECRET)
    unknown_app = {**good["schema"], "finance": "0001_initial"}  # type: ignore[dict-item]
    with pytest.raises(bundle.NewerSchema):
        bundle.read_bundle(_sealed({**good, "schema": unknown_app}), secret=SECRET)


def test_values_travel_as_text_never_as_python_objects() -> None:
    assert bundle.encode(UUID(int=1)) == "00000000-0000-0000-0000-000000000001"
    assert bundle.encode(T0) == T0.isoformat()
    with pytest.raises(TypeError):
        bundle.encode(object())
    assert new_id()  # ids stay UUIDv7 on both sides


@pytest.mark.django_db
def test_a_bundle_of_the_wrong_shape_is_one_fixed_error() -> None:
    good = {"format": "pv-sync", "version": 1, "machine": "laptop", "sequence": 3,
            "created_at": "2026-12-01T00:00:00+00:00", "schema": bundle.local_schema(),
            "changes": []}  # fmt: skip
    for broken in (
        {k: v for k, v in good.items() if k != "schema"},
        {**good, "schema": ["vault"]},
        {**good, "sequence": "3"},
        {k: v for k, v in good.items() if k != "changes"},
        {**good, "machine": None},
    ):
        with pytest.raises(bundle.UnknownBundleFormat):
            bundle.read_bundle(_sealed(broken), secret=SECRET)


@pytest.mark.django_db
def test_a_link_gone_with_a_purged_person_does_not_travel() -> None:
    story, person = make_fiction(), make_person("Sẽ xóa")
    credit = people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk, role="author")
    SyncChange.objects.update(sent_at=T0)  # the other side has them all
    people.update_credit(credit.pk, mode=PRIVATE, changes={"role": CreditRole.ARTIST})
    vault.trash_entry(person.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(person.pk, mode=PRIVATE)  # its credit goes by cascade
    items = records.pending_items(SyncChange.objects.filter(sent_at__isnull=True))
    assert [(i["entity"], i["operation"]) for i in items] == [("vault.entry", "tombstone")]
    assert items[0]["id"] == str(person.pk)


def test_a_chain_follows_its_revs_not_its_ids() -> None:
    """Ids order changes only within one process; base_rev → rev is the write order."""
    from types import SimpleNamespace

    r0, r1, r2 = UUID(int=10), UUID(int=11), UUID(int=12)
    first = SimpleNamespace(id=UUID(int=3), base_rev=None, rev=r0)
    second = SimpleNamespace(id=UUID(int=1), base_rev=r0, rev=r1)  # a smaller id, later
    third = SimpleNamespace(id=UUID(int=2), base_rev=r1, rev=r2)
    assert records._chain([third, first, second]) == [first, second, third]
    stale = SimpleNamespace(id=UUID(int=4), base_rev=r0, rev=UUID(int=13))  # two from r0
    assert records._chain([first, second, stale]) == [second, first, stale]  # by id
