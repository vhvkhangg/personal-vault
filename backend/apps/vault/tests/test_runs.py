"""Reading and watching runs: services, selectors, search and constraints
(docs/modules/vault.md → Reading and watching runs)."""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import IntegrityError, transaction

from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film import selectors as film_selectors
from apps.film import services as film_services
from apps.film.tests.factories import make_film
from apps.finance.tests.factories import make_wallet
from apps.knowledge.tests.factories import make_note
from apps.vault import selectors, services
from apps.vault.models import Entry, ProgressStatus, RunStatus, SyncChange, WorkRun
from apps.vault.selectors import EntryNotFound, RunNotFound, in_run_order, search_global
from apps.vault.services import (
    InvalidRun,
    InvalidRunDate,
    NotAWork,
    OpenRunHasEnd,
    RunData,
    RunDatesReversed,
    SecondOpenRun,
    WorkData,
)
from apps.vault.tests.factories import UNKNOWN_KIND, make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC

pytestmark = pytest.mark.django_db


def _make_work(kind: str, name: str = "Tác phẩm thử", *, nsfw: bool = False) -> Entry:
    if kind == "story":
        return make_fiction(name, nsfw=nsfw)
    return make_film(name, nsfw=nsfw)


@pytest.mark.parametrize("kind", ["story", "film"])
def test_add_run_with_status_only_and_partial_dates(kind: str) -> None:
    work = _make_work(kind)
    bare = services.add_run(work.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE))
    assert (bare.status, bare.started_on, bare.ended_on, bare.note) == (
        RunStatus.DONE,
        "",
        "",
        "",
    )
    dated = services.add_run(
        work.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(
            status=RunStatus.DROPPED,
            started_on="5/2019",
            ended_on="12/05/2020",
            note=None,
        ),
    )
    year_only = services.add_run(
        work.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(status=RunStatus.DONE, started_on=None, ended_on="2018"),
    )
    assert (dated.started_on, dated.ended_on, dated.note) == ("2019-05", "2020-05-12", "")
    assert (year_only.started_on, year_only.ended_on) == ("", "2018")
    assert selectors.get_run(dated.pk, mode=PRIVATE).pk == dated.pk


def test_today_and_this_year_follow_vietnam_time_near_midnight_utc() -> None:
    story = make_fiction("Truyện múi giờ")
    # 2026-12-31 16:59 UTC is 2026-12-31 23:59 in Vietnam; 17:00 UTC is 2027-01-01 00:00.
    before_vn_new_year = datetime(2026, 12, 31, 16, 59, tzinfo=UTC)
    at_vn_new_year = datetime(2026, 12, 31, 17, 0, tzinfo=UTC)

    for ok in ("31/12/2026", "12/2026", "2026"):
        checked = services.check_run(RunData(RunStatus.DONE, ended_on=ok), now=before_vn_new_year)
        assert checked.ended_on != ""
    for future in ("01/01/2027", "01/2027", "2027"):
        with pytest.raises(InvalidRunDate) as raised:
            services.add_run(
                story.pk,
                mode=PRIVATE,
                now=before_vn_new_year,
                run=RunData(RunStatus.DONE, ended_on=future),
            )
        assert raised.value.public_message == (
            "Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; "
            "để trống nếu không nhớ."
        )

    for ok in ("01/01/2027", "01/2027", "2027"):
        added = services.add_run(
            story.pk,
            mode=PRIVATE,
            now=at_vn_new_year,
            run=RunData(RunStatus.DONE, ended_on=ok),
        )
        assert added.ended_on.startswith("2027")
    for future in ("02/01/2027", "02/2027", "2028"):
        with pytest.raises(InvalidRunDate):
            services.check_run(RunData(RunStatus.DONE, started_on=future), now=at_vn_new_year)


def test_date_order_allows_overlapping_precision_and_refuses_reversed() -> None:
    story = make_fiction("Truyện thứ tự ngày")
    overlap = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="05/2019", ended_on="2019"),
    )
    assert (overlap.started_on, overlap.ended_on) == ("2019-05", "2019")

    with pytest.raises(RunDatesReversed) as raised:
        services.add_run(
            story.pk,
            mode=PRIVATE,
            now=T0,
            run=RunData(RunStatus.DONE, started_on="2021", ended_on="2020"),
        )
    assert raised.value.public_message == "Ngày bắt đầu không được sau ngày kết thúc."

    # Update checks the whole result, not only the key sent.
    with pytest.raises(RunDatesReversed):
        services.update_run(overlap.pk, mode=PRIVATE, now=T0, changes={"started_on": "2020"})
    with pytest.raises(RunDatesReversed):
        services.update_run(overlap.pk, mode=PRIVATE, now=T0, changes={"ended_on": "04/2019"})


def test_open_run_rules_for_end_date_and_uniqueness() -> None:
    film = make_film("Phim đang xem")
    with pytest.raises(OpenRunHasEnd) as raised:
        services.add_run(
            film.pk,
            mode=PRIVATE,
            now=T0,
            run=RunData(RunStatus.IN_PROGRESS, started_on="2024", ended_on="2025"),
        )
    assert raised.value.public_message == (
        "Lần đang đọc/xem thì chưa có ngày kết thúc. Xóa ngày kết thúc, hoặc đổi kết quả "
        "thành đã xong hay bỏ dở."
    )

    finished = services.add_run(
        film.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="2024", ended_on="05/2025"),
    )
    # Changing to in_progress with an end is refused; without the ended_on key empties it.
    with pytest.raises(OpenRunHasEnd):
        services.update_run(
            finished.pk,
            mode=PRIVATE,
            now=T0,
            changes={"status": RunStatus.IN_PROGRESS, "ended_on": "05/2025"},
        )
    reopened = services.update_run(
        finished.pk, mode=PRIVATE, now=T0, changes={"status": RunStatus.IN_PROGRESS}
    )
    assert (reopened.status, reopened.started_on, reopened.ended_on) == (
        RunStatus.IN_PROGRESS,
        "2024",
        "",
    )

    # Editing the open run itself is fine.
    edited = services.update_run(
        reopened.pk, mode=PRIVATE, now=T0, changes={"note": "Đang xem lại"}
    )
    assert edited.note == "Đang xem lại"

    # A second open run is refused on add, on update, and by check_open_run.
    services.check_open_run(film.pk, mode=PRIVATE, exclude=reopened.pk)
    with pytest.raises(SecondOpenRun):
        services.check_open_run(film.pk, mode=PRIVATE)
    with pytest.raises(SecondOpenRun) as second:
        services.add_run(film.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.IN_PROGRESS))
    assert second.value.public_message == (
        "Mục này đang có một lần đọc/xem chưa xong. Ghi kết quả cho lần đó trước rồi thêm lần mới."
    )
    closed = services.add_run(
        film.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020")
    )
    with pytest.raises(SecondOpenRun):
        services.update_run(
            closed.pk, mode=PRIVATE, now=T0, changes={"status": RunStatus.IN_PROGRESS}
        )

    # Once the first closes, another may open.
    services.update_run(
        reopened.pk, mode=PRIVATE, now=T0, changes={"status": RunStatus.DONE, "ended_on": "06/2025"}
    )
    opened = services.update_run(
        closed.pk, mode=PRIVATE, now=T0, changes={"status": RunStatus.IN_PROGRESS}
    )
    assert (opened.status, opened.ended_on) == (RunStatus.IN_PROGRESS, "")


def test_invalid_status_type_and_unknown_key_raise_invalid_run() -> None:
    story = make_fiction("Truyện lỗi")
    run = services.add_run(story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE))
    bad_statuses: tuple[Any, ...] = ("", "planned", "unknown", 123)
    for bad in bad_statuses:
        with pytest.raises(InvalidRun) as raised:
            services.check_run(RunData(bad), now=T0)
        assert raised.value.public_message == "Chọn kết quả cho lần đọc/xem này."
    wrong: Any = 2020
    bad_runs = (
        RunData(RunStatus.DONE, started_on=wrong),
        RunData(RunStatus.DONE, ended_on=wrong),
        RunData(RunStatus.DONE, note=wrong),
    )
    for bad_data in bad_runs:
        with pytest.raises(InvalidRun):
            services.check_run(bad_data, now=T0)
    with pytest.raises(InvalidRun):
        services.update_run(run.pk, mode=PRIVATE, now=T0, changes={"extra": "x"})
    with pytest.raises(InvalidRun):
        services.update_run(run.pk, mode=PRIVATE, now=T0, changes={"status": None})


def test_run_order_puts_undated_first_dated_by_start_or_end_and_open_last() -> None:
    story = make_fiction("Truyện thứ tự")
    open_early = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.IN_PROGRESS, started_on="2018")
    )
    late_start = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, started_on="2022")
    )
    end_only = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="05/2020")
    )
    undated_first = services.add_run(story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE))
    undated_second = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DROPPED)
    )
    mid_start = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="05/2020", ended_on="06/2020"),
    )
    expected = [
        undated_first.pk,
        undated_second.pk,
        end_only.pk,
        mid_start.pk,
        late_start.pk,
        open_early.pk,
    ]
    assert [r.pk for r in selectors.list_runs(story.pk, mode=PRIVATE)] == expected
    assert [r.pk for r in in_run_order(WorkRun.objects.filter(entry=story))] == expected


def test_run_order_breaks_same_start_ties_by_end_date() -> None:
    story = make_fiction("Truyện cùng ngày bắt đầu")
    later_end = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="2019", ended_on="06/2019"),
    )
    earlier_end = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="2019", ended_on="05/2019"),
    )
    assert [r.pk for r in selectors.list_runs(story.pk, mode=PRIVATE)] == [
        earlier_end.pk,
        later_end.pk,
    ]


def test_note_is_stored_nfc_and_trimmed() -> None:
    story = make_fiction("Truyện ghi chú")
    nfd = unicodedata.normalize("NFD", "  Đọc bản dịch cũ  ")
    run = services.add_run(story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, note=nfd))
    assert run.note == unicodedata.normalize("NFC", "Đọc bản dịch cũ")


def test_runs_and_work_fields_never_change_each_other() -> None:
    story = make_fiction(
        "Truyện giữ nguyên",
        work=WorkData(status=ProgressStatus.PLANNED, progress="Chương 5"),
    )
    services.set_rating(story.pk, mode=PRIVATE, rating=9, now=T0)
    story_run = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.IN_PROGRESS, started_on="2025", note="Lần đọc đầu"),
    )
    story.refresh_from_db()
    assert (story.status, story.progress, story.rating) == (
        ProgressStatus.PLANNED,
        "Chương 5",
        9,
    )

    update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0 + timedelta(hours=1),
        changes={"status": ProgressStatus.DONE, "progress": "Hết"},
    )
    services.set_rating(story.pk, mode=PRIVATE, rating=10, now=T0 + timedelta(hours=1))
    story_run.refresh_from_db()
    assert (story_run.status, story_run.started_on, story_run.ended_on, story_run.note) == (
        RunStatus.IN_PROGRESS,
        "2025",
        "",
        "Lần đọc đầu",
    )

    film = make_film(
        "Phim giữ nguyên", work=WorkData(status=ProgressStatus.PLANNED, progress="0/2")
    )
    [ep1, ep2] = film_services.add_episodes(
        film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=2
    )
    film_run = services.add_run(
        film.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2025")
    )
    film.refresh_from_db()
    assert (film.status, film.progress) == (ProgressStatus.PLANNED, "0/2")
    assert [ep.watched for ep in film_selectors.list_episodes(film.pk, mode=PRIVATE)] == [
        False,
        False,
    ]

    film_services.mark_watched_up_to(film.pk, mode=PRIVATE, now=T0, season=1, number=2)
    film_run.refresh_from_db()
    assert (film_run.status, film_run.ended_on) == (RunStatus.DONE, "2025")
    services.remove_run(film_run.pk, mode=PRIVATE, now=T0)
    assert [(ep.pk, ep.watched) for ep in film_selectors.list_episodes(film.pk, mode=PRIVATE)] == [
        (ep1.pk, True),
        (ep2.pk, True),
    ]


def test_every_real_write_stamps_once_and_no_op_writes_nothing() -> None:
    story = make_fiction("Truyện đồng bộ")
    outbox = SyncChange.objects.filter(entity_id=story.pk)
    base_count = outbox.count()
    base_rev = Entry.objects.get(pk=story.pk).rev

    run = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="05/2019", ended_on="2020", note="Ghi chú"),
    )
    rev_after_add = Entry.objects.get(pk=story.pk).rev
    assert rev_after_add != base_rev
    assert outbox.count() == base_count + 1

    # Resending identical values (even in a different date format) writes nothing.
    later = T0 + timedelta(hours=2)
    services.update_run(
        run.pk,
        mode=PRIVATE,
        now=later,
        changes={"status": RunStatus.DONE, "started_on": "2019-05", "note": "  Ghi chú  "},
    )
    services.update_run(run.pk, mode=PRIVATE, now=later, changes={})
    assert Entry.objects.get(pk=story.pk).rev == rev_after_add
    assert outbox.count() == base_count + 1

    services.update_run(run.pk, mode=PRIVATE, now=later, changes={"note": "Đổi ghi chú"})
    rev_after_update = Entry.objects.get(pk=story.pk).rev
    assert rev_after_update != rev_after_add
    assert outbox.count() == base_count + 2

    services.remove_run(run.pk, mode=PRIVATE, now=later)
    rev_after_remove = Entry.objects.get(pk=story.pk).rev
    assert rev_after_remove != rev_after_update
    assert outbox.count() == base_count + 3


def test_non_work_entries_and_unknown_kinds_raise_not_a_work() -> None:
    note = make_note("Ghi chú")
    wallet = make_wallet("Ví")
    unknown = make_entry(kind=UNKNOWN_KIND)
    for entry in (note, wallet, unknown):
        with pytest.raises(NotAWork) as raised:
            services.add_run(entry.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE))
        assert raised.value.public_message == "Chỉ truyện và phim ghi được lần đọc, lần xem."


def test_hidden_trashed_and_missing_are_not_found_everywhere() -> None:
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    hidden_run = services.add_run(
        hidden.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, note="CANARY-PRIVATE")
    )
    trashed = make_film("Phim thùng rác")
    trashed_run = services.add_run(
        trashed.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020")
    )
    services.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    missing_entry, missing_run = new_id(), new_id()

    cases = [
        (hidden.pk, hidden_run.pk, PUBLIC),
        (trashed.pk, trashed_run.pk, PRIVATE),
        (trashed.pk, trashed_run.pk, PUBLIC),
        (missing_entry, missing_run, PRIVATE),
        (missing_entry, missing_run, PUBLIC),
    ]
    for entry_id, run_id, mode in cases:
        with pytest.raises(EntryNotFound):
            services.add_run(entry_id, mode=mode, now=T0, run=RunData(RunStatus.DONE))
        with pytest.raises(EntryNotFound):
            selectors.list_runs(entry_id, mode=mode)
        with pytest.raises(RunNotFound):
            selectors.get_run(run_id, mode=mode)
        with pytest.raises(RunNotFound):
            services.update_run(run_id, mode=mode, now=T0, changes={"note": "x"})
        with pytest.raises(RunNotFound):
            services.remove_run(run_id, mode=mode, now=T0)


def test_database_constraints_refuse_second_open_run_and_open_with_end() -> None:
    story = make_fiction("Truyện ràng buộc")
    WorkRun.objects.create(entry=story, status=RunStatus.IN_PROGRESS)
    with pytest.raises(IntegrityError), transaction.atomic():
        WorkRun.objects.create(entry=story, status=RunStatus.IN_PROGRESS)

    film = make_film("Phim ràng buộc")
    with pytest.raises(IntegrityError), transaction.atomic():
        WorkRun.objects.create(entry=film, status=RunStatus.IN_PROGRESS, ended_on="2024")


# --- search ----------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["story", "film"])
def test_search_finds_work_by_run_note_and_drops_it_when_removed(kind: str) -> None:
    work = _make_work(kind, "Tác phẩm tìm kiếm")
    run = services.add_run(
        work.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, note="Bản dịch hiếm độc đáo"),
    )

    def hits(query: str, *, mode: PrivacyMode = PUBLIC) -> list[object]:
        return [e.pk for g in search_global(query, mode=mode, tag_ids=()).groups for e in g.items]

    assert hits("bản dịch hiếm") == [work.pk]
    services.remove_run(run.pk, mode=PRIVATE, now=T0)
    assert hits("bản dịch hiếm") == []


@pytest.mark.parametrize("kind", ["story", "film"])
def test_public_search_hides_nsfw_work_matched_by_run_note(kind: str) -> None:
    work = _make_work(kind, "Tác phẩm riêng CANARY-PRIVATE", nsfw=True)
    services.add_run(
        work.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, note="Ghi chú mật biệt CANARY-PRIVATE"),
    )
    assert search_global("mật biệt", mode=PUBLIC, tag_ids=()).groups == []
    found = search_global("mật biệt", mode=PRIVATE, tag_ids=())
    assert [e.pk for g in found.groups for e in g.items] == [work.pk]
