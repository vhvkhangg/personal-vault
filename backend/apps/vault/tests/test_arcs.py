"""Stages (`WorkArc`) services, selectors, constraints and visibility
(docs/modules/work-parts.md → Rules → Stages)."""

from __future__ import annotations

import unicodedata
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.fiction.tests.factories import T0, make_fiction
from apps.film.tests.factories import make_film
from apps.finance.tests.factories import make_wallet
from apps.people.tests.factories import make_person
from apps.vault import selectors, services
from apps.vault.models import SyncChange, WorkArc
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import RangeEnd

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_add_update_and_remove_arc_without_stamping_work() -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ")
    story_rev = story.rev
    story_updated = story.updated_at

    arc = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name=unicodedata.normalize("NFD", "  Đại hội\ntông môn  "),
        first=RangeEnd(None, Decimal("40")),
        last=RangeEnd(None, Decimal("62")),
        summary=unicodedata.normalize("NFD", "  Đầu đoạn\r\nCuối đoạn  "),
    )
    assert arc.name == "Đại hội tông môn"
    assert arc.summary == "Đầu đoạn\nCuối đoạn"
    assert selectors.arc_range_text(arc) == "chương 40 → 62"
    assert selectors.arc_line(arc) == "Đại hội tông môn (chương 40 → 62)"
    story.refresh_from_db()
    assert (story.rev, story.updated_at) == (story_rev, story_updated)

    # No-op update writes nothing (no rev bump, no outbox row).
    rev = arc.rev
    outbox = SyncChange.objects.filter(entity="vault.workarc", entity_id=arc.pk)
    count = outbox.count()
    services.update_arc(
        arc.pk,
        mode=PRIVATE,
        changes={
            "name": "Đại hội tông môn",
            "first": RangeEnd(None, Decimal("40.00")),
            "last": RangeEnd(None, Decimal("62.00")),
            "summary": "Đầu đoạn\r\nCuối đoạn",
        },
    )
    arc.refresh_from_db()
    assert (arc.rev, outbox.count()) == (rev, count)

    # Change each field independently.
    arc = services.update_arc(arc.pk, mode=PRIVATE, changes={"name": "Đại hội võ lâm"})
    assert arc.name == "Đại hội võ lâm"
    assert arc.rev != rev

    rev = arc.rev
    arc = services.update_arc(
        arc.pk,
        mode=PRIVATE,
        changes={"first": RangeEnd(3, Decimal("2")), "last": RangeEnd(3, Decimal("8"))},
    )
    assert selectors.arc_range_text(arc) == "quyển 3, chương 2 → 8"
    assert arc.rev != rev

    rev = arc.rev
    arc = services.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Tóm tắt mới"})
    assert arc.summary == "Tóm tắt mới"
    assert arc.rev != rev

    # Clear the range.
    arc = services.update_arc(arc.pk, mode=PRIVATE, changes={"first": None, "last": None})
    assert arc.work_range is None
    assert selectors.arc_range_text(arc) == ""
    assert selectors.arc_line(arc) == "Đại hội võ lâm"

    # Work still keeps its original rev.
    story.refresh_from_db()
    assert (story.rev, story.updated_at) == (story_rev, story_updated)

    # Remove for good.
    services.remove_arc(arc.pk, mode=PRIVATE)
    assert not WorkArc.objects.filter(pk=arc.pk).exists()
    story.refresh_from_db()
    assert story.rev == story_rev


@pytest.mark.django_db
def test_arc_name_uniqueness_and_validation() -> None:
    story_a = make_fiction("Truyện A")
    story_b = make_fiction("Truyện B")
    first = services.add_arc(story_a.pk, mode=PRIVATE, name="Đại hội tông môn")

    # Case, punctuation and NFD compare equal -> refused on the same work.
    for dup in (
        "ĐẠI HỘI TÔNG MÔN",
        "Đại hội - tông môn!",
        unicodedata.normalize("NFD", "Đại hội tông môn"),
    ):
        with pytest.raises(services.DuplicateArc):
            services.add_arc(story_a.pk, mode=PRIVATE, name=dup)

    # Different Vietnamese diacritics are a distinct name (as names are compared).
    distinct = services.add_arc(story_a.pk, mode=PRIVATE, name="Dai hoi tong mon")
    assert distinct.pk != first.pk

    # Renaming into another arc's normalized name is refused, renaming own case is allowed.
    with pytest.raises(services.DuplicateArc):
        services.update_arc(distinct.pk, mode=PRIVATE, changes={"name": "đại hội tông môn!"})
    renamed = services.update_arc(first.pk, mode=PRIVATE, changes={"name": "ĐẠI HỘI TÔNG MÔN"})
    assert renamed.name == "ĐẠI HỘI TÔNG MÔN"

    # Free in another work.
    other = services.add_arc(story_b.pk, mode=PRIVATE, name="Đại hội tông môn")
    assert other.entry_id == story_b.pk

    # Refused names: 201 chars, punctuation-only, empty, null.
    for bad in ("a" * 201, "!!! — ???", "", "   ", None):
        with pytest.raises(services.InvalidArcName):
            services.add_arc(story_a.pk, mode=PRIVATE, name=bad)  # type: ignore[arg-type]
        with pytest.raises(services.InvalidArcName):
            services.update_arc(first.pk, mode=PRIVATE, changes={"name": bad})

    # Null summary and unknown keys are refused.
    with pytest.raises(services.InvalidArc):
        services.add_arc(story_a.pk, mode=PRIVATE, name="Hợp lệ", summary=None)  # type: ignore[arg-type]
    with pytest.raises(services.InvalidArc):
        services.update_arc(first.pk, mode=PRIVATE, changes={"summary": None})
    with pytest.raises(services.InvalidArc):
        services.update_arc(first.pk, mode=PRIVATE, changes={"unknown": "x"})


@pytest.mark.django_db
def test_arc_overlap_gaps_and_ordering_with_ties_and_rangeless_last() -> None:
    story = make_fiction("Truyện thứ tự")
    no_range_e = services.add_arc(story.pk, mode=PRIVATE, name="Epilogue")
    no_range_d = services.add_arc(story.pk, mode=PRIVATE, name="Đoạn mở rộng")
    no_range_c = services.add_arc(story.pk, mode=PRIVATE, name="Chú thích")
    later = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Trận cuối",
        first=RangeEnd(None, Decimal("40")),
        last=RangeEnd(None, Decimal("62")),
    )
    # Overlap with tie on start: tie broken by name (Vietnamese order), not end.
    tie_b = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Bí cảnh",
        first=RangeEnd(None, Decimal("10")),
        last=RangeEnd(None, Decimal("15")),
    )
    tie_a = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Ám sát",
        first=RangeEnd(None, Decimal("10")),
        last=RangeEnd(None, Decimal("30")),
    )
    # Gap between 1..5 and 10..30 is accepted; whole volume sorts after volumeless.
    early = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Khởi đầu",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("5")),
    )
    vol_whole = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Toàn quyển 1",
        first=RangeEnd(1, None),
        last=RangeEnd(1, None),
    )
    vol_ch = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Quyển 1 đầu",
        first=RangeEnd(1, Decimal("1")),
        last=RangeEnd(1, Decimal("4")),
    )

    listed = selectors.list_arcs(story.pk, mode=PRIVATE)
    assert [a.pk for a in listed] == [
        early.pk,
        tie_a.pk,
        tie_b.pk,
        later.pk,
        vol_whole.pk,
        vol_ch.pk,
        no_range_c.pk,
        no_range_d.pk,
        no_range_e.pk,
    ]


@pytest.mark.django_db
def test_film_arcs_use_film_rules_and_error_message() -> None:
    film = make_film("Phim nhiều mùa")
    arc = services.add_arc(
        film.pk,
        mode=PRIVATE,
        name="Mùa mở đầu",
        first=RangeEnd(1, Decimal("4")),
        last=RangeEnd(1, Decimal("9")),
    )
    assert selectors.arc_range_text(arc) == "mùa 1, tập 4 → 9"

    # Film without group, decimal number, 0 or 32768 -> InvalidFilmArcRange (film message).
    for first, last in (
        (RangeEnd(None, Decimal("4")), RangeEnd(None, Decimal("9"))),
        (RangeEnd(1, Decimal("4.5")), RangeEnd(1, Decimal("9"))),
        (RangeEnd(1, Decimal("0")), RangeEnd(1, Decimal("9"))),
        (RangeEnd(1, Decimal("1")), RangeEnd(1, Decimal("32768"))),
        (RangeEnd(1, Decimal("9")), RangeEnd(1, Decimal("4"))),
    ):
        with pytest.raises(services.InvalidFilmArcRange) as caught:
            services.add_arc(film.pk, mode=PRIVATE, name="Lỗi", first=first, last=last)
        assert "Mùa 1 tập 4" in caught.value.public_message


@pytest.mark.django_db
def test_non_work_entries_and_hidden_or_trashed_works_are_not_found() -> None:
    wallet = make_wallet()
    person = make_person()
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    hidden_arc = services.add_arc(hidden.pk, mode=PRIVATE, name="Giai đoạn ẩn CANARY-PRIVATE")
    trashed = make_fiction("Truyện rác")
    trashed_arc = services.add_arc(trashed.pk, mode=PRIVATE, name="Giai đoạn rác")
    services.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    for entry_id in (wallet.pk, person.pk, hidden.pk, trashed.pk, new_id()):
        with pytest.raises(selectors.EntryNotFound):
            selectors.list_arcs(entry_id, mode=PUBLIC)
        with pytest.raises(selectors.EntryNotFound):
            services.add_arc(entry_id, mode=PUBLIC, name="Không được")

    for arc_id in (hidden_arc.pk, trashed_arc.pk, new_id()):
        with pytest.raises(selectors.ArcNotFound):
            selectors.get_arc(arc_id, mode=PUBLIC)
        with pytest.raises(selectors.ArcNotFound):
            services.update_arc(arc_id, mode=PUBLIC, changes={"summary": "Đổi"})
        with pytest.raises(selectors.ArcNotFound):
            services.remove_arc(arc_id, mode=PUBLIC)


@pytest.mark.django_db
def test_workarc_database_constraints_enforce_valid_ranges() -> None:
    story = make_fiction("Truyện ràng buộc")
    for bad in (
        {"first_group": 1, "first": None, "last_group": 0, "last": None},
        {"first_group": 0, "first": Decimal("1"), "last_group": 0, "last": None},
        {"first_group": 1, "first": Decimal("2"), "last_group": 2, "last": None},
        {"first_group": 3, "first": None, "last_group": 2, "last": None},
        {"first_group": 2, "first": Decimal("5"), "last_group": 2, "last": Decimal("3")},
        {"first_group": 3, "first": Decimal("1"), "last_group": 2, "last": Decimal("9")},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            WorkArc.objects.create(entry=story, name="Lỗi", normalized="lỗi", **bad)


@pytest.mark.django_db
@settings(max_examples=25, deadline=None)
@given(
    flags=st.lists(
        st.tuples(st.booleans(), st.booleans(), st.integers(min_value=0, max_value=3)),
        min_size=1,
        max_size=6,
    )
)
def test_public_list_arcs_equals_without_hidden_works(
    flags: list[tuple[bool, bool, int]],
) -> None:
    WorkArc.objects.all().delete()
    works = []
    for index, (is_film, is_nsfw, arc_count) in enumerate(flags):
        marker = " CANARY-PRIVATE" if is_nsfw else ""
        work = (
            make_film(f"Phim {index}{marker}", nsfw=is_nsfw)
            if is_film
            else make_fiction(f"Truyện {index}{marker}", nsfw=is_nsfw)
        )
        for arc_num in range(arc_count):
            services.add_arc(
                work.pk,
                mode=PRIVATE,
                name=f"Giai đoạn {arc_num}{marker}",
                first=RangeEnd(1, Decimal(arc_num + 1)),
                last=RangeEnd(1, Decimal(arc_num + 2)),
                summary=f"Tóm tắt {arc_num}{marker}",
            )
        works.append((work, is_nsfw))

    def snapshot_public() -> dict[object, list[tuple[object, str, str]]]:
        found: dict[object, list[tuple[object, str, str]]] = {}
        for work, _ in works:
            try:
                arcs = selectors.list_arcs(work.pk, mode=PUBLIC)
            except selectors.EntryNotFound:
                continue
            found[work.pk] = [(a.pk, a.name, selectors.arc_range_text(a)) for a in arcs]
        return found

    with_hidden = snapshot_public()
    # Delete every hidden work and confirm PUBLIC answers identically.
    for work, is_nsfw in works:
        if is_nsfw:
            work.delete()
    assert with_hidden == snapshot_public()
    # Clean up remaining works between hypothesis examples.
    for work, is_nsfw in works:
        if not is_nsfw:
            work.delete()
