"""Films in the markdown export (docs/modules/portability.md → Columns). Rows come from
this app's selectors with the mode the export chose; episodes only as counts."""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial

from apps.film import selectors
from apps.film.models import STATUS_LABELS, FilmFormat, FilmStyle
from apps.people import selectors as people
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from apps.vault.models import ReleaseStatus
from shared.privacy import PrivacyMode

COLUMNS = (
    "Tên", "Tên khác", "Định dạng", "Hình thức", "Quốc gia", "Ngôn ngữ gốc", "Năm",
    "Phát hành", "Trạng thái", "Tiến độ", "Các lần xem", "Tập", "Đạo diễn", "Diễn viên",
    "Người tham gia khác", "Chuyển thể từ", "Tag", "Điểm", "Yêu thích", "Nhận xét",
)  # fmt: skip


def _number(value: int | None) -> str:
    return "" if value is None else str(value)


def _names(credits: list[people.CreditView], role: str) -> str:
    return "; ".join(
        f"{c.person.name} (vai {c.character})" if c.character else c.person.name
        for c in credits
        if c.role == role
    )


def _others(credits: list[people.CreditView]) -> str:
    return "; ".join(
        f"{c.person.name} ({people.ROLE_LABELS[c.role]})"
        for c in credits
        if c.role not in ("director", "actor")
    )


def film_rows(*, mode: PrivacyMode, only_nsfw: bool = False) -> Iterator[ExportRow]:
    listed = selectors.list_film(mode=mode, only_nsfw=only_nsfw)
    films = listed.select_related("country", "original_language")
    other_names = vault.other_names_by_entry(films, mode=mode)
    tags = vault.tags_by_entry(films, mode=mode)
    runs = vault.runs_by_entry(films, mode=mode)
    credits = people.credits_by_work(films, mode=mode)
    for film in films:
        named = credits.get(film.pk, [])
        film_runs = "; ".join(
            vault.run_text(number, run, labels=STATUS_LABELS)
            for number, run in enumerate(runs.get(film.pk, ()), start=1)
        )
        source = getattr(film, selectors.SOURCE, None)
        episodes = film.episode_count  # type: ignore[attr-defined]  # annotated by the selector
        watched = film.watched_count  # type: ignore[attr-defined]
        yield ExportRow(
            cells=(
                getattr(film, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(film.pk, [])),
                dict(FilmFormat.choices).get(film.format, film.format),
                dict(FilmStyle.choices).get(film.style, film.style),
                film.country.name_vi if film.country else "",
                film.original_language.name_vi if film.original_language else "",
                _number(film.year),
                dict(ReleaseStatus.choices).get(film.release_status, film.release_status),
                STATUS_LABELS.get(film.status, film.status),
                film.progress,
                film_runs,
                f"đã xem {watched}/{episodes}" if episodes else "",
                _names(named, "director"),
                _names(named, "actor"),
                _others(named),
                (getattr(film, selectors.SOURCE_NAME, None) or "") if source else "",
                ", ".join(tags.get(film.pk, [])),
                _number(film.rating),
                "★" if film.favorite else "",
                film.review,
            ),
        )


EXPORTER = Exporter(
    module="film",
    title="Phim",
    columns=COLUMNS,
    rows=film_rows,
    nsfw_rows=partial(film_rows, only_nsfw=True),
)
