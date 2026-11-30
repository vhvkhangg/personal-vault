"""The outbox misses nothing (docs/modules/sync.md → Slice 1 → Tests).

A scripted run calls every write service of every module once. After each call, every
row added, changed or deleted in a synced table must be covered by a change of the right
record: an entry (any kind, with its module row and child rows), or a record with its own
`rev` (tags, platforms, links, reference rows). Rows that go with a tombstoned record by
cascade (its children, its links, a column that pointed at it) need no change of their
own: the receiving machine deletes or clears them the same way.

Two guards keep it complete as the code grows: every model of every app is classified
(record, child of an entry, or not synced with a reason), and every public function of a
module's services is either called below or listed as not a write.
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps
from django.db import models

from apps.fiction import services as fiction
from apps.fiction.models import FictionFormat
from apps.fiction.tests.factories import T0
from apps.film import services as film
from apps.film.models import Episode, FilmFormat, FilmStyle
from apps.people import services as people
from apps.people.models import Credit, CreditRole, FollowStatus, PersonRole, Platform
from apps.people.services import AccountIdentity, DecisionData
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, EntryName, NameLanguage, SyncChange
from apps.vault.selectors import ReferenceList
from apps.vault.services import NewName, WorkData
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
SERVICE_APPS = ("vault", "fiction", "film", "people")
# Models that are not synced, with the reason (docs/modules/sync.md → Slice 1).
NOT_SYNCED = {
    "users.user": "each machine has its own login and PIN (owner, 2026-11-30)",
    "vault.syncchange": "the outbox itself",
}
# Public service functions that write nothing to sync, with the reason.
NOT_WRITES = {
    "clean_group_name": "a check", "clean_reference_name": "a check",
    "clean_tag_name": "a check", "normalized_if_valid": "a check",
    "refuse_public_pin": "a check", "ensure_still_visible": "a check",
    "group_has_multi_tag_entries": "a read", "work_data": "a value builder",
    "rebuild_search_index": "the local search index, not a record",
    "load_reference_data": "seeded rows with the fixed rev: no change by design",
    "create_entry": "the recorder itself (every module's create calls it)",
    "save_with_stamp": "the recorder itself", "create_work": "through the work modules",
    "update_work": "through the work modules", "insert_record": "the recorder itself",
    "save_record": "the recorder itself", "delete_record": "the recorder itself",
    "record_change": "the recorder itself", "record_tombstone": "the recorder itself",
}  # fmt: skip


def _our_models() -> list[type[models.Model]]:
    return [m for m in django_apps.get_models() if m.__module__.startswith("apps.")]


def _entry_fk(model: type[models.Model]) -> str | None:
    """The column naming the entry a child row belongs to (its first link to an entry)."""
    for field in model._meta.concrete_fields:
        related = field.related_model
        if field.many_to_one and isinstance(related, type) and issubclass(related, Entry):
            return field.attname
    return None


def _has_rev(model: type[models.Model]) -> bool:
    return any(f.name == "rev" for f in model._meta.concrete_fields)


def _record_of(model: type[models.Model], row: dict[str, Any]) -> tuple[str, UUID]:
    """The record whose change must cover a change to this row."""
    if issubclass(model, Entry):
        return ENTRY_ENTITY, row["pk"]
    if _has_rev(model):
        return model._meta.label_lower, row["pk"]
    fk = _entry_fk(model)
    assert fk is not None, model
    return ENTRY_ENTITY, row[fk]


def _synced_models() -> list[type[models.Model]]:
    return [m for m in _our_models() if m._meta.label_lower not in NOT_SYNCED]


def _snapshot() -> dict[tuple[str, Any], tuple[type[models.Model], dict[str, Any]]]:
    rows = {}
    for model in _synced_models():
        columns = [f.attname for f in model._meta.local_concrete_fields]
        for row in model._base_manager.values(*columns):
            row["pk"] = row[model._meta.pk.attname]
            rows[(model._meta.label_lower, row["pk"])] = (model, row)
    return rows


def _links_of(row: dict[str, Any]) -> set[Any]:
    return {value for key, value in row.items() if key.endswith("_id") or key == "pk"}


def _uncovered(
    before: dict[tuple[str, Any], Any], after: dict[tuple[str, Any], Any], known: set[UUID]
) -> list[str]:
    changes = SyncChange.objects.exclude(id__in=known)
    recorded = set(changes.values_list("entity", "entity_id"))
    tombstoned = set(changes.filter(operation="tombstone").values_list("entity_id", flat=True))
    missing = []
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old is not None and new is not None and old[1] == new[1]:
            continue
        model, row = new if new is not None else old  # type: ignore[misc]
        if old is not None and _links_of(old[1]) & tombstoned:
            continue  # gone or cleared with a tombstoned record, on both machines alike
        if _record_of(model, row) not in recorded:
            missing.append(f"{key[0]} {'added' if old is None else 'changed or deleted'}")
    return missing


def _steps() -> list[tuple[str, Callable[[], object]]]:
    """Every write service, called once, in an order where each finds what it needs."""
    ctx: dict[str, Any] = {}
    name = [NewName("Bản ghi thử", NameLanguage.VI)]

    def put(key: str, value: Any) -> Any:
        ctx[key] = value
        return value

    def credits_of(work: str) -> list[Credit]:
        return list(Credit.objects.filter(work_id=ctx[work].pk).order_by("position"))

    return [
        ("create_fiction", lambda: put("story", fiction.create_fiction(
            mode=PRIVATE, now=T0, names=name, format=FictionFormat.TEXT, work=WorkData()))),
        ("update_fiction", lambda: fiction.update_fiction(
            ctx["story"].pk, mode=PRIVATE, now=T0, changes={"progress": "Chương 2"})),
        ("create_film", lambda: put("film", film.create_film(
            mode=PRIVATE, now=T0, names=name, format=FilmFormat.SERIES,
            style=FilmStyle.LIVE_ACTION))),
        ("update_film", lambda: film.update_film(
            ctx["film"].pk, mode=PRIVATE, now=T0, changes={"adapted_from": ctx["story"].pk})),
        ("add_episodes", lambda: film.add_episodes(
            ctx["film"].pk, mode=PRIVATE, now=T0, season=1, first=1, last=2)),
        ("update_episode", lambda: film.update_episode(
            Episode.objects.filter(film_id=ctx["film"].pk).first().pk,  # type: ignore[union-attr]
            mode=PRIVATE, now=T0, changes={"title": "Tập một"})),
        ("mark_watched_up_to", lambda: film.mark_watched_up_to(
            ctx["film"].pk, mode=PRIVATE, now=T0, season=1, number=2)),
        ("remove_episode", lambda: film.remove_episode(
            Episode.objects.filter(film_id=ctx["film"].pk).last().pk,  # type: ignore[union-attr]
            mode=PRIVATE, now=T0)),
        ("create_person", lambda: [put(k, people.create_person(
            mode=PRIVATE, now=T0, names=[NewName(k, NameLanguage.VI)], role=PersonRole.CREATOR))
            for k in ("a", "b")]),
        ("update_person", lambda: people.update_person(
            ctx["a"].pk, mode=PRIVATE, now=T0, changes={"note": "Ghi chú"})),
        ("add_relationship", lambda: put("link", people.add_relationship(
            ctx["a"].pk, mode=PRIVATE, other_id=ctx["b"].pk, kind="friend"))),
        ("update_relationship", lambda: people.update_relationship(
            ctx["link"].pk, mode=PRIVATE, changes={"in_contact": False})),
        ("remove_relationship", lambda: people.remove_relationship(ctx["link"].pk, mode=PRIVATE)),
        ("create_platform", lambda: put("platform", people.create_platform(
            mode=PRIVATE, name="Nền tảng thử"))),
        ("rename_platform", lambda: people.rename_platform(
            ctx["platform"].pk, mode=PRIVATE, name="Nền tảng đổi")),
        ("create_account", lambda: put("account", people.create_account(
            mode=PRIVATE, now=T0, names=name, platform_id=Platform.objects.get(name="TikTok").pk,
            identity=AccountIdentity(handle="thu"), person_id=ctx["a"].pk,
            decision=DecisionData(status=FollowStatus.FOLLOWED)))),
        ("update_account", lambda: people.update_account(
            ctx["account"].pk, mode=PRIVATE, now=T0, changes={"note": "Ghi chú"})),
        ("add_decision", lambda: put("decision", people.add_decision(
            ctx["account"].pk, mode=PRIVATE, now=T0, status=FollowStatus.CONSIDERING))),
        ("update_decision", lambda: people.update_decision(
            ctx["decision"].pk, mode=PRIVATE, now=T0, changes={"reason": "Lý do"})),
        ("remove_decision", lambda: people.remove_decision(
            ctx["decision"].pk, mode=PRIVATE, now=T0)),
        ("add_credit", lambda: [people.add_credit(
            ctx[w].pk, mode=PRIVATE, person_id=ctx["a"].pk, role=r)
            for w, r in (("story", CreditRole.AUTHOR), ("film", CreditRole.DIRECTOR))]),
        ("credit_new_person", lambda: people.credit_new_person(
            ctx["film"].pk, mode=PRIVATE, now=T0, name="Diễn viên mới", role="actor")),
        ("update_credit", lambda: people.update_credit(  # a move renumbers both credits
            credits_of("film")[-1].pk, mode=PRIVATE, changes={"position": 1})),
        ("remove_credit", lambda: people.remove_credit(credits_of("film")[0].pk, mode=PRIVATE)),
        ("set_sensitivity", lambda: vault.set_sensitivity(
            ctx["story"].pk, mode=PRIVATE, override=Sensitivity.PRIVATE, nsfw=False, now=T0)),
        ("set_rating", lambda: vault.set_rating(ctx["story"].pk, mode=PRIVATE, rating=8, now=T0)),
        ("set_favorite", lambda: vault.set_favorite(
            ctx["story"].pk, mode=PRIVATE, favorite=True, now=T0)),
        ("add_name", lambda: put("name", vault.add_name(
            ctx["story"].pk, mode=PRIVATE, text="Tên khác", language=NameLanguage.EN,
            primary=False, now=T0))),
        ("set_primary_name", lambda: vault.set_primary_name(
            ctx["name"].pk, mode=PRIVATE, now=T0)),
        ("remove_name", lambda: vault.remove_name(
            EntryName.objects.get(entry_id=ctx["story"].pk, is_primary=False).pk,
            mode=PRIVATE, now=T0)),
        ("create_group", lambda: put("group", vault.create_group(mode=PRIVATE, name="Nhóm thử"))),
        ("update_group", lambda: vault.update_group(
            ctx["group"].pk, mode=PRIVATE, name="Nhóm đổi", single_choice=True, position=9)),
        ("create_tag", lambda: put("tag", vault.create_tag(
            ctx["group"].pk, mode=PRIVATE, name="Tag thử"))),
        ("rename_tag", lambda: vault.rename_tag(ctx["tag"].pk, mode=PRIVATE, name="Tag đổi")),
        ("tag_entry", lambda: vault.tag_entry(
            ctx["story"].pk, ctx["tag"].pk, mode=PRIVATE, now=T0)),
        ("untag_entry", lambda: vault.untag_entry(
            ctx["story"].pk, ctx["tag"].pk, mode=PRIVATE, now=T0)),
        ("delete_tag", lambda: [
            vault.tag_entry(ctx["film"].pk, ctx["tag"].pk, mode=PRIVATE, now=T0),
            vault.delete_tag(ctx["tag"].pk, mode=PRIVATE, now=T0)]),
        ("delete_group", lambda: vault.delete_group(ctx["group"].pk, mode=PRIVATE)),
        ("rename_reference", lambda: vault.rename_reference(
            ReferenceList.COUNTRY, _vietnam(), mode=PRIVATE, name_vi="Việt Nam",
            name_en="Viet Nam")),
        ("set_reference_common", lambda: vault.set_reference_common(
            ReferenceList.COUNTRY, _vietnam(), mode=PRIVATE, common=True)),
        ("trash_entry", lambda: vault.trash_entry(ctx["a"].pk, mode=PRIVATE, now=T0)),
        ("restore_entry", lambda: vault.restore_entry(ctx["a"].pk, mode=PRIVATE, now=T0)),
        ("purge_entry", lambda: [  # the story: its credits go, the film's source is cleared
            vault.trash_entry(ctx["story"].pk, mode=PRIVATE, now=T0),
            vault.purge_entry(ctx["story"].pk, mode=PRIVATE)]),
        ("empty_trash", lambda: [  # a person who holds an account and has a credit
            vault.trash_entry(ctx["a"].pk, mode=PRIVATE, now=T0),
            vault.empty_trash(mode=PRIVATE)]),
    ]  # fmt: skip


def _vietnam() -> UUID:
    from apps.vault.models import Country

    return Country.objects.get(code="VN").pk


def _service_functions() -> set[str]:
    names = set()
    for app in SERVICE_APPS:
        module = importlib.import_module(f"apps.{app}.services")
        exported = getattr(module, "__all__", None) or dir(module)
        for name in exported:
            value = getattr(module, name, None)
            public = not name.startswith("_") and not name.startswith("check_")
            if public and inspect.isfunction(value) and value.__module__.startswith("apps."):
                names.add(name)
    return names


def test_every_model_is_a_record_a_child_or_not_synced_on_purpose() -> None:
    unclassified = [
        m._meta.label_lower
        for m in _our_models()
        if m._meta.label_lower not in NOT_SYNCED
        and not issubclass(m, Entry)
        and not _has_rev(m)
        and _entry_fk(m) is None
    ]
    assert unclassified == []


def test_every_write_service_is_in_the_scripted_run() -> None:
    called = {step for step, _ in _steps()}
    assert _service_functions() - called - set(NOT_WRITES) == set()


@pytest.mark.django_db
def test_every_write_records_a_change_of_every_row_it_touches() -> None:
    failures = []
    for step, call in _steps():
        known = set(SyncChange.objects.values_list("id", flat=True))
        before = _snapshot()
        call()
        missing = _uncovered(before, _snapshot(), known)
        failures += [f"{step}: {what}" for what in missing]
    assert failures == []


@pytest.mark.django_db
def test_the_check_catches_a_write_that_skips_the_recorder() -> None:
    """Negative control: a raw write, and a child write that does not stamp its entry."""
    story = fiction.create_fiction(
        mode=PRIVATE, now=T0, names=[NewName("Thử", NameLanguage.VI)], format=FictionFormat.TEXT,
        work=WorkData(),
    )  # fmt: skip
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    raws: list[Callable[[], object]] = [
        lambda: type(group).objects.filter(pk=group.pk).update(position=99),
        lambda: EntryName.objects.filter(entry_id=story.pk).update(text="Đổi lén"),
    ]
    for raw in raws:
        known = set(SyncChange.objects.values_list("id", flat=True))
        before = _snapshot()
        raw()
        assert _uncovered(before, _snapshot(), known) != []
