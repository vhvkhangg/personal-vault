"""Formatting and batch reading of reading/watching runs
(docs/modules/vault.md → Reading and watching runs)."""

from __future__ import annotations

import pytest

from apps.fiction.models import STATUS_LABELS as FICTION_LABELS
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.models import STATUS_LABELS as FILM_LABELS
from apps.film.tests.factories import make_film
from apps.vault import selectors, services
from apps.vault.models import Entry, RunStatus, WorkRun
from apps.vault.services import RunData
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def _run(
    status: str = RunStatus.DONE,
    *,
    started_on: str = "",
    ended_on: str = "",
    note: str = "",
) -> WorkRun:
    return WorkRun(status=status, started_on=started_on, ended_on=ended_on, note=note)


@pytest.mark.parametrize(
    ("run", "labels", "expected"),
    [
        (
            _run(RunStatus.DONE, started_on="2019", ended_on="2020-05", note="Đọc bản dịch cũ"),
            FICTION_LABELS,
            "Lần 1: 2019 → 05/2020 · Đã đọc · Đọc bản dịch cũ",
        ),
        (
            _run(RunStatus.DONE, started_on="2019", ended_on="2019"),
            FICTION_LABELS,
            "Lần 1: 2019 · Đã đọc",
        ),
        (
            _run(RunStatus.DONE, started_on="2019-05", ended_on="2019-05"),
            FILM_LABELS,
            "Lần 1: 05/2019 · Đã xem",
        ),
        (
            _run(RunStatus.DONE, started_on="2026-12-20", ended_on="2026-12-20"),
            FILM_LABELS,
            "Lần 1: 20/12/2026 · Đã xem",
        ),
        (
            _run(RunStatus.DONE, ended_on="2020-05"),
            FICTION_LABELS,
            "Lần 1: 05/2020 · Đã đọc",
        ),
        (
            _run(RunStatus.DONE, ended_on="2026-12-20"),
            FILM_LABELS,
            "Lần 1: 20/12/2026 · Đã xem",
        ),
        (
            _run(RunStatus.DONE, started_on="2019"),
            FICTION_LABELS,
            "Lần 1: 2019 → không rõ · Đã đọc",
        ),
        (
            _run(RunStatus.DROPPED, started_on="2019-03"),
            FILM_LABELS,
            "Lần 1: 03/2019 → không rõ · Bỏ dở",
        ),
        (
            _run(RunStatus.IN_PROGRESS, started_on="2019"),
            FICTION_LABELS,
            "Lần 1: từ 2019 · Đang đọc",
        ),
        (
            _run(RunStatus.IN_PROGRESS, started_on="2026-12-12"),
            FILM_LABELS,
            "Lần 1: từ 12/12/2026 · Đang xem",
        ),
        (
            _run(RunStatus.DONE),
            FICTION_LABELS,
            "Lần 1: không rõ ngày · Đã đọc",
        ),
        (
            _run(RunStatus.IN_PROGRESS),
            FILM_LABELS,
            "Lần 1: không rõ ngày · Đang xem",
        ),
        (
            _run(RunStatus.DROPPED),
            FICTION_LABELS,
            "Lần 1: không rõ ngày · Bỏ dở",
        ),
    ],
)
def test_run_text_formats_every_date_shape_and_module_labels(
    run: WorkRun, labels: dict[str, str], expected: str
) -> None:
    assert selectors.run_text(1, run, labels=labels) == expected


def test_run_text_cuts_note_only_when_note_max_is_exceeded() -> None:
    exact = _run(RunStatus.DONE, ended_on="2024", note="a" * 100)
    long = _run(RunStatus.DONE, ended_on="2024", note="a" * 101)

    assert selectors.run_text(2, exact, labels=FICTION_LABELS, note_max=100) == (
        f"Lần 2: 2024 · Đã đọc · {'a' * 100}"
    )
    assert selectors.run_text(2, long, labels=FICTION_LABELS, note_max=100) == (
        f"Lần 2: 2024 · Đã đọc · {'a' * 100}…"
    )
    assert selectors.run_text(2, long, labels=FICTION_LABELS) == (
        f"Lần 2: 2024 · Đã đọc · {'a' * 101}"
    )


def test_run_lines_uses_generic_labels_and_keeps_whole_note() -> None:
    long_note = "Ghi chú rất dài " + ("x" * 120)
    runs = [
        _run(RunStatus.DONE, started_on="2019", ended_on="2020-05", note=long_note),
        _run(RunStatus.IN_PROGRESS, started_on="2026-12-12"),
        _run(RunStatus.DROPPED),
    ]
    assert selectors.run_lines(runs) == [
        ("Lần đọc/xem 1", f"2019 → 05/2020 · Đã đọc/xem · {long_note}"),
        ("Lần đọc/xem 2", "từ 12/12/2026 · Đang đọc/xem"),
        ("Lần đọc/xem 3", "không rõ ngày · Bỏ dở"),
    ]


@pytest.mark.django_db
def test_runs_by_entry_reads_ordered_visible_runs_in_one_query(
    django_assert_num_queries: object,
) -> None:
    story = make_fiction("Truyện A")
    film = make_film("Phim B")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    trashed = make_film("Phim xóa")
    open_run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.IN_PROGRESS, started_on="2025")
    )
    dated_run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020")
    )
    undated_run = services.add_run(story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE))
    film_run = services.add_run(
        film.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2022")
    )
    hidden_run = services.add_run(
        hidden.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, ended_on="2021", note="CANARY-PRIVATE"),
    )
    services.add_run(trashed.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2021"))
    services.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    entries = Entry.objects.all()
    assert callable(django_assert_num_queries)
    with django_assert_num_queries(1):
        public_map = selectors.runs_by_entry(entries, mode=PUBLIC)
    assert [r.pk for r in public_map[story.pk]] == [undated_run.pk, dated_run.pk, open_run.pk]
    assert [r.pk for r in public_map[film.pk]] == [film_run.pk]
    assert hidden.pk not in public_map
    assert trashed.pk not in public_map

    with django_assert_num_queries(1):
        private_map = selectors.runs_by_entry(entries, mode=PRIVATE)
    assert [r.pk for r in private_map[hidden.pk]] == [hidden_run.pk]
    assert trashed.pk not in private_map
