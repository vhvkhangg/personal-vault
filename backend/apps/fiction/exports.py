"""Stories in the markdown export (docs/modules/portability.md → Columns). Rows come
from this app's selectors with the mode the export chose."""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial

from apps.fiction import selectors
from apps.fiction.models import STATUS_LABELS, FictionFormat
from apps.people import selectors as people
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from apps.vault.models import ReleaseStatus
from shared.privacy import PrivacyMode
from shared.work_place import show_place

COLUMNS = (
    "Tên", "Tên khác", "Định dạng", "Quốc gia", "Ngôn ngữ gốc", "Năm", "Phát hành",
    "Trạng thái", "Tiến độ", "Các lần đọc", "Số chương", "Tác giả", "Tag", "Điểm", "Yêu thích",
    "Nhận xét",
)  # fmt: skip


def _number(value: int | None) -> str:
    return "" if value is None else str(value)


def _creators(credits: list[people.CreditView]) -> str:
    # Authors by name; any other role with its label ("Tên (Họa sĩ)").
    return "; ".join(
        c.person.name if c.role == "author" else f"{c.person.name} ({people.ROLE_LABELS[c.role]})"
        for c in credits
    )


def fiction_rows(*, mode: PrivacyMode, only_nsfw: bool = False) -> Iterator[ExportRow]:
    listed = selectors.list_fiction(mode=mode, only_nsfw=only_nsfw)
    stories = listed.select_related("country", "original_language")
    other_names = vault.other_names_by_entry(stories, mode=mode)
    tags = vault.tags_by_entry(stories, mode=mode)
    runs = vault.runs_by_entry(stories, mode=mode)
    credits = people.credits_by_work(stories, mode=mode)
    for story in stories:
        named = credits.get(story.pk, [])
        story_runs = "; ".join(
            vault.run_text(number, run)
            for number, run in enumerate(runs.get(story.pk, ()), start=1)
        )
        progress = story.progress_place
        yield ExportRow(
            cells=(
                getattr(story, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(story.pk, [])),
                dict(FictionFormat.choices).get(story.format, story.format),
                story.country.name_vi if story.country else "",
                story.original_language.name_vi if story.original_language else "",
                _number(story.year),
                dict(ReleaseStatus.choices).get(story.release_status, story.release_status),
                STATUS_LABELS.get(story.status, story.status),
                "" if progress is None else show_place(progress),
                story_runs,
                _number(story.chapter_count),
                _creators(named),
                ", ".join(tags.get(story.pk, [])),
                _number(story.rating),
                "★" if story.favorite else "",
                story.review,
            ),
        )


EXPORTER = Exporter(
    module="fiction",
    title="Truyện",
    columns=COLUMNS,
    rows=fiction_rows,
    nsfw_rows=partial(fiction_rows, only_nsfw=True),
)
