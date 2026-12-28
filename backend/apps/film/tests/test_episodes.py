"""Episodes as WorkPart sync records: range add, edit, remove, counts and search
(docs/modules/film.md, docs/modules/work-parts.md)."""

from __future__ import annotations

import unicodedata
from uuid import UUID

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.film import selectors, services
from apps.film.models import (
    DUPLICATE_EPISODE_MESSAGE,
    EPISODE_NOTE_NEEDS_MARK_MESSAGE,
    EPISODE_NUMBER_MAX,
    EPISODE_NUMBERS_FROM_ONE_MESSAGE,
    EPISODE_RANGE_MESSAGE,
    Episode,
)
from apps.film.tests.factories import make_film
from apps.vault import services as vault
from apps.vault.models import PART_TITLE_MESSAGE, SyncChange, SyncOperation
from apps.vault.selectors import VaultError, search_module
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def numbers(film_id: UUID) -> list[tuple[int, int]]:
    return [(e.season, e.number) for e in selectors.list_episodes(film_id, mode=PRIVATE)]


@pytest.mark.django_db
def test_adding_a_range_skips_existing_records_each_own_rev_and_leaves_film_untouched() -> None:
    film = make_film()
    film_rev = film.rev
    film_changes_before = SyncChange.objects.filter(entity_id=film.pk).count()

    first_batch = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=3)
    second_batch = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=2, last=5)
    third_batch = services.add_episodes(film.pk, mode=PRIVATE, season=2, first=1, last=2)
    empty_batch = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=5)

    assert [(e.season, e.number) for e in first_batch] == [(1, 1), (1, 2), (1, 3)]
    assert [(e.season, e.number) for e in second_batch] == [(1, 4), (1, 5)]
    assert [(e.season, e.number) for e in third_batch] == [(2, 1), (2, 2)]
    assert empty_batch == []
    assert numbers(film.pk) == [(1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (2, 1), (2, 2)]

    all_added = [*first_batch, *second_batch, *third_batch]
    revs = [e.rev for e in all_added]
    assert len(set(revs)) == len(all_added)
    for ep in all_added:
        [change] = SyncChange.objects.filter(entity="film.episode", entity_id=ep.pk)
        assert change.base_rev is None
        assert change.rev == ep.rev

    film.refresh_from_db()
    assert film.rev == film_rev
    assert SyncChange.objects.filter(entity_id=film.pk).count() == film_changes_before


@pytest.mark.django_db
def test_adding_a_range_rebuilds_search_index_once_and_allows_500_at_most() -> None:
    film = make_film("Phim chỉ mục")
    with CaptureQueriesContext(connection) as queries:
        added = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=5)
    assert len(added) == 5
    index_writes = [
        q["sql"]
        for q in queries.captured_queries
        if "vault_search_words" in q["sql"] and q["sql"].lstrip().upper().startswith("INSERT")
    ]
    assert len(index_writes) == 1

    # 500 at once succeeds; 501 is refused.
    big_film = make_film("Phim dài")
    batch_500 = services.add_episodes(big_film.pk, mode=PRIVATE, season=1, first=1, last=500)
    assert len(batch_500) == 500


@pytest.mark.parametrize(
    ("season", "first", "last"),
    [
        (1, 0, 3),
        (1, 5, 2),
        (1, 1, 501),
        (0, 1, 2),
        (-1, 1, 2),
        (EPISODE_NUMBER_MAX + 1, 1, 1),
        (1, 1, EPISODE_NUMBER_MAX + 1),
    ],
)
@pytest.mark.django_db
def test_bad_ranges_are_refused(season: int, first: int, last: int) -> None:
    film = make_film()
    with pytest.raises(services.InvalidEpisodeRange) as raised:
        services.add_episodes(film.pk, mode=PRIVATE, season=season, first=first, last=last)
    assert raised.value.public_message == EPISODE_RANGE_MESSAGE
    assert not Episode.objects.exists()


@pytest.mark.django_db
def test_episode_crud_mark_note_validation_and_duplicate_rules() -> None:
    film = make_film("Phim nhiều tập")
    film_rev = film.rev
    [ep1, ep2] = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=2)

    # Writing a note sets marked=True automatically; NFD normalised and trimmed.
    edited = services.update_episode(
        ep1.pk,
        mode=PRIVATE,
        changes={
            "title": unicodedata.normalize("NFD", "  Mở đầu  "),
            "note": unicodedata.normalize("NFD", "  Cảnh mở màn đẹp  "),
            "summary": unicodedata.normalize("NFD", "  Giới thiệu nhân vật  "),
        },
    )
    assert edited.title == unicodedata.normalize("NFC", "Mở đầu")
    assert edited.note == unicodedata.normalize("NFC", "Cảnh mở màn đẹp")
    assert edited.summary == unicodedata.normalize("NFC", "Giới thiệu nhân vật")
    assert edited.marked is True
    film.refresh_from_db()
    assert film.rev == film_rev

    # Mark off while a note stands is refused; clearing note with mark off passes.
    with pytest.raises(services.EpisodeNoteNeedsMark) as mark_err:
        services.update_episode(ep1.pk, mode=PRIVATE, changes={"marked": False})
    assert mark_err.value.public_message == EPISODE_NOTE_NEEDS_MARK_MESSAGE
    # DB constraint enforces the mark/note invariant too.
    with pytest.raises(IntegrityError), transaction.atomic():
        Episode.objects.filter(pk=ep1.pk).update(marked=False)

    unmarked = services.update_episode(ep1.pk, mode=PRIVATE, changes={"marked": False, "note": ""})
    assert (unmarked.marked, unmarked.note) == (False, "")

    # Mark without a note is fine.
    marked_only = services.update_episode(ep1.pk, mode=PRIVATE, changes={"marked": True})
    assert (marked_only.marked, marked_only.note) == (True, "")

    # Changing number to one already taken in the same season is refused; free in another season ok.
    with pytest.raises(services.DuplicateEpisode) as dup_err:
        services.update_episode(ep2.pk, mode=PRIVATE, changes={"number": 1})
    assert dup_err.value.public_message == DUPLICATE_EPISODE_MESSAGE

    moved = services.update_episode(
        ep2.pk,
        mode=PRIVATE,
        changes={
            "season": 2,
            "number": 1,
            "title": "a" * 200,
            "marked": True,
            "note": "Mùa mới",
            "summary": "Tóm tắt mùa 2",
        },
    )
    assert (
        moved.season,
        moved.number,
        len(moved.title),
        moved.marked,
        moved.note,
        moved.summary,
    ) == (
        2,
        1,
        200,
        True,
        "Mùa mới",
        "Tóm tắt mùa 2",
    )

    # Resending identical values writes nothing (same rev, no new SyncChange).
    rev_before = moved.rev
    outbox_before = SyncChange.objects.filter(entity_id=moved.pk).count()
    same = services.update_episode(
        moved.pk, mode=PRIVATE, changes={"title": f"  {'a' * 200}  ", "season": 2, "number": 1}
    )
    assert same.rev == rev_before
    assert SyncChange.objects.filter(entity_id=moved.pk).count() == outbox_before

    # 201 characters refused with exact spec text.
    with pytest.raises(vault.PartTitleTooLong) as title_err:
        services.update_episode(moved.pk, mode=PRIVATE, changes={"title": "a" * 201})
    assert title_err.value.public_message == PART_TITLE_MESSAGE

    # Null for every field refused.
    for field in ("season", "number", "title", "marked", "note", "summary"):
        with pytest.raises(VaultError):
            services.update_episode(moved.pk, mode=PRIVATE, changes={field: None})

    # Season or number 0 / negative / over max / bool refused.
    for bad in (
        {"season": 0},
        {"number": 0},
        {"season": -1},
        {"number": EPISODE_NUMBER_MAX + 1},
        {"season": True},
        {"number": False},
    ):
        with pytest.raises(services.InvalidEpisodeNumber) as num_err:
            services.update_episode(moved.pk, mode=PRIVATE, changes=bad)
        assert num_err.value.public_message == EPISODE_NUMBERS_FROM_ONE_MESSAGE

    # Unknown keys refused.
    for bad_key in ({"watched": True}, {"watched_on": None}, {"title": "OK", "watched": True}):
        with pytest.raises(services.InvalidEpisodeValue):
            services.update_episode(moved.pk, mode=PRIVATE, changes=bad_key)

    # Removing an episode leaves film rev untouched and records a tombstone.
    services.remove_episode(ep1.pk, mode=PRIVATE)
    assert not Episode.objects.filter(pk=ep1.pk).exists()
    film.refresh_from_db()
    assert film.rev == film_rev
    changes_ep1 = list(SyncChange.objects.filter(entity="film.episode", entity_id=ep1.pk))
    assert len(changes_ep1) == 5
    assert changes_ep1[-1].operation == SyncOperation.TOMBSTONE


@pytest.mark.django_db
def test_counts_noted_per_season_and_marked_episodes() -> None:
    film = make_film()
    s1 = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=5)
    s2 = services.add_episodes(film.pk, mode=PRIVATE, season=2, first=1, last=3)
    # Each of title, marked, note, summary counts as noted.
    services.update_episode(s1[0].pk, mode=PRIVATE, changes={"title": "Có tên"})
    services.update_episode(s1[1].pk, mode=PRIVATE, changes={"marked": True})
    services.update_episode(s1[2].pk, mode=PRIVATE, changes={"note": "Có ghi chú"})
    services.update_episode(s1[3].pk, mode=PRIVATE, changes={"summary": "Có tóm tắt"})
    services.update_episode(s2[1].pk, mode=PRIVATE, changes={"note": "Đoạn hay mùa 2"})
    services.remove_episode(s2[2].pk, mode=PRIVATE)

    counted = selectors.get_film(film.pk, mode=PRIVATE)
    assert (
        counted.episode_count,  # type: ignore[attr-defined]  # selector annotation
        counted.season_count,  # type: ignore[attr-defined]  # selector annotation
    ) == (7, 2)
    assert selectors.episodes_by_season(film.pk, mode=PRIVATE) == [
        selectors.SeasonSummary(season=1, episodes=5, noted=4),
        selectors.SeasonSummary(season=2, episodes=2, noted=1),
    ]
    assert [e.pk for e in selectors.marked_episodes(film.pk, mode=PRIVATE)] == [
        s1[1].pk,
        s1[2].pk,
        s2[1].pk,
    ]

    movie = selectors.get_film(make_film("Phim lẻ").pk, mode=PRIVATE)
    assert (
        movie.episode_count,  # type: ignore[attr-defined]  # selector annotation
        movie.season_count,  # type: ignore[attr-defined]  # selector annotation
    ) == (0, 0)
    assert selectors.episodes_by_season(movie.pk, mode=PRIVATE) == []
    assert selectors.marked_episodes(movie.pk, mode=PRIVATE) == []


@pytest.mark.django_db
def test_search_indexes_episode_title_note_and_summary_and_drops_on_remove() -> None:
    film = make_film("Phim tìm kiếm")
    [ep] = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=3, last=3)
    services.update_episode(
        ep.pk,
        mode=PRIVATE,
        changes={
            "title": "Đêm tuyết rơi",
            "note": "Ánh đèn trên cầu",
            "summary": "Cuộc hẹn cuối mùa",
        },
    )

    def found(word: str) -> list[object]:
        return [
            e.pk
            for e in search_module(word, mode=PUBLIC, module="film", tag_ids=[], limit=10).items
        ]

    assert found("tuyết rơi") == [film.pk]
    assert found("đèn trên cầu") == [film.pk]
    assert found("hẹn cuối mùa") == [film.pk]

    services.update_episode(
        ep.pk,
        mode=PRIVATE,
        changes={"title": "Bình minh", "note": "", "summary": "Kết tập"},
    )
    assert found("tuyết rơi") == []
    assert found("đèn trên cầu") == []
    assert found("hẹn cuối mùa") == []
    assert found("bình minh") == [film.pk]
    assert found("kết tập") == [film.pk]

    services.remove_episode(ep.pk, mode=PRIVATE)
    assert found("bình minh") == []
    assert found("kết tập") == []


@pytest.mark.django_db
def test_episode_normalises_crlf_cr_in_note_and_summary_and_collapses_title_whitespace() -> None:
    film = make_film("Phim chuẩn hóa")
    [ep] = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=1)
    edited = services.update_episode(
        ep.pk,
        mode=PRIVATE,
        changes={
            "title": "  Dòng một\r\nDòng hai\t\tba   bốn  ",
            "note": "  Dòng 1\r\nDòng 2\rDòng 3  ",
            "summary": "  Tóm tắt 1\r\nTóm tắt 2\rTóm tắt 3  ",
        },
    )
    assert edited.title == "Dòng một Dòng hai ba bốn"
    assert edited.note == "Dòng 1\nDòng 2\nDòng 3"
    assert edited.summary == "Tóm tắt 1\nTóm tắt 2\nTóm tắt 3"

    # Whitespace collapse happens before the 200-character limit.
    collapsed_200 = ("a" * 198) + "   \n\t  b"
    ok = services.update_episode(ep.pk, mode=PRIVATE, changes={"title": collapsed_200})
    assert ok.title == ("a" * 198) + " b"
    assert len(ok.title) == 200

    with pytest.raises(vault.PartTitleTooLong):
        services.update_episode(ep.pk, mode=PRIVATE, changes={"title": ("a" * 199) + " \n\t b"})
