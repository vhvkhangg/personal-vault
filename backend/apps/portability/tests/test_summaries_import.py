"""Default ranges, preview, import, indexing deferral and film.add_episode
(docs/modules/work-parts.md → Summaries with an AI)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from apps.fiction import selectors as fiction_reads
from apps.fiction import services as fiction_services
from apps.fiction.models import Chapter, ChapterKind
from apps.fiction.tests.factories import make_fiction
from apps.film import selectors as film_reads
from apps.film import services as film_services
from apps.film.models import Episode
from apps.film.tests.factories import make_film
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.portability.summaries import selectors as summary_reads
from apps.portability.summaries import services as summary_services
from apps.portability.summaries.diff import RowState
from apps.portability.summaries.text import PromptScope
from apps.portability.summaries.works import InvalidPartRange, TooManyPromptParts
from apps.vault import adapters as vault_adapters
from apps.vault import indexing as vault_indexing
from apps.vault import selectors as vault_reads
from apps.vault import services as vault_services
from apps.vault.models import NameLanguage, SyncChange, WorkArc
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind, RangeEnd, WorkRange

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=5)


# --- film.services.add_episode ------------------------------------------------------------


def test_film_add_episode_inserts_with_title_summary_and_outbox() -> None:
    film = make_film("Phim lẻ thử")
    episode = film_services.add_episode(
        film.pk,
        mode=PRIVATE,
        season=1,
        number=3,
        changes={"title": "Mưa đêm", "summary": "Tóm tắt tập 3."},
    )
    assert (episode.season, episode.number, episode.title, episode.summary) == (
        1,
        3,
        "Mưa đêm",
        "Tóm tắt tập 3.",
    )
    assert SyncChange.objects.filter(entity="film.episode", entity_id=episode.pk).count() == 1
    with pytest.raises(film_services.DuplicateEpisode):
        film_services.add_episode(film.pk, mode=PRIVATE, season=1, number=3, changes={})

    hidden = make_film("Phim ẩn CANARY-PRIVATE", nsfw=True)
    with pytest.raises(vault_reads.EntryNotFound):
        film_services.add_episode(hidden.pk, mode=PUBLIC, season=1, number=1, changes={})


# --- default scope, default range, places between -----------------------------------------


def test_story_default_scope_and_range_cover_all_cases() -> None:
    # 1. None written (known count 50): parts, 1..20
    story = make_fiction("Truyện 50", chapter_count=50)
    _, loaded = summary_reads.load_summary_work(story.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Chương 1", "Chương 20"),
    )

    # 2. 1-20 written: parts, 21..40
    for n in range(1, 21):
        fiction_services.add_chapter(
            story.pk, mode=PRIVATE, number=Decimal(n), summary=f"Tóm tắt {n}."
        )
    _, loaded = summary_reads.load_summary_work(story.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Chương 21", "Chương 40"),
    )

    # 3. All written (small story of 3): whole, no range
    small = make_fiction("Truyện 3", chapter_count=3)
    for n in range(1, 4):
        fiction_services.add_chapter(
            small.pk, mode=PRIVATE, number=Decimal(n), summary=f"Tóm tắt {n}."
        )
    _, loaded = summary_reads.load_summary_work(small.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (PromptScope.WHOLE, None)

    # 4. Count unknown (none written -> 1..20; 1..20 written -> 21..40)
    unknown = make_fiction("Truyện chưa rõ số chương")
    _, loaded = summary_reads.load_summary_work(unknown.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Chương 1", "Chương 20"),
    )
    for n in range(1, 21):
        fiction_services.add_chapter(
            unknown.pk, mode=PRIVATE, number=Decimal(n), summary=f"Tóm tắt {n}."
        )
    _, loaded = summary_reads.load_summary_work(unknown.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Chương 21", "Chương 40"),
    )

    # 5. A volume of 0: stays on parts even if known volumes are written, suggests vol 2 1..20
    vol_zero = make_fiction("Truyện quyển 0", volume_chapters="3, 0, 2")
    for n in range(1, 4):
        fiction_services.add_chapter(
            vol_zero.pk, mode=PRIVATE, volume=1, number=Decimal(n), summary=f"Q1 C{n}."
        )
    for n in range(1, 3):
        fiction_services.add_chapter(
            vol_zero.pk, mode=PRIVATE, volume=3, number=Decimal(n), summary=f"Q3 C{n}."
        )
    _, loaded = summary_reads.load_summary_work(vol_zero.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Quyển 2, chương 1", "Quyển 2, chương 20"),
    )

    # 6. Volumes "2, 0" with an unsummarized volumeless chapter starts there
    vol_with_zero_ch = make_fiction("Truyện có chương 0", volume_chapters="2, 0")
    fiction_services.add_chapter(
        vol_with_zero_ch.pk, mode=PRIVATE, volume=None, number=Decimal("0")
    )
    _, loaded = summary_reads.load_summary_work(vol_with_zero_ch.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Chương 0", "Quyển 2, chương 17"),
    )

    # 7. Volumes "3, 0" with nothing written offers Quyển 1, chương 1 -> Quyển 2, chương 17
    vol_fresh = make_fiction("Truyện 3 và 0", volume_chapters="3, 0")
    _, loaded = summary_reads.load_summary_work(vol_fresh.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Quyển 1, chương 1", "Quyển 2, chương 17"),
    )
    prompt = summary_reads.build_prompt(vol_fresh.pk, mode=PRIVATE)
    assert "### Tên giai đoạn (quyển 1, chương 1 - 20)" in prompt.text
    whole_prompt = summary_reads.build_prompt(vol_fresh.pk, mode=PRIVATE, scope=PromptScope.WHOLE)
    assert "### Tên giai đoạn (quyển 1, chương 1 - 20)" in whole_prompt.text


def test_film_default_scope_and_range_cover_no_episodes_two_seasons_and_250() -> None:
    # No place at all (film without episodes): whole, None
    movie = make_film("Phim lẻ")
    _, loaded = summary_reads.load_summary_work(movie.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range, loaded.has_parts) == (
        PromptScope.WHOLE,
        None,
        False,
    )

    # Two seasons: picks first season with unsummarized episodes
    series = make_film("Phim hai mùa")
    s1 = film_services.add_episodes(series.pk, mode=PRIVATE, season=1, first=1, last=3)
    film_services.add_episodes(series.pk, mode=PRIVATE, season=2, first=1, last=4)
    _, loaded = summary_reads.load_summary_work(series.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Mùa 1 tập 1", "Mùa 1 tập 3"),
    )
    for ep in s1:
        film_services.update_episode(ep.pk, mode=PRIVATE, changes={"summary": "Đã xong."})
    _, loaded = summary_reads.load_summary_work(series.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Mùa 2 tập 1", "Mùa 2 tập 4"),
    )

    # Season of 250: capped at 200 (1..200)
    long_film = make_film("Phim 250 tập")
    film_services.add_episodes(long_film.pk, mode=PRIVATE, season=1, first=1, last=250)
    _, loaded = summary_reads.load_summary_work(long_film.pk, mode=PRIVATE)
    assert (loaded.default_scope, loaded.default_range) == (
        PromptScope.PARTS,
        ("Mùa 1 tập 1", "Mùa 1 tập 200"),
    )


def test_places_between_limits_200_vs_201_reversed_and_side_stories() -> None:
    story = make_fiction("Truyện 250", chapter_count=250)
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("15.5"), title="Phiên ngoại nhỏ"
    )
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, kind=ChapterKind.EXTRA, number=Decimal("1")
    )

    # 200 accepted (chapters 21..220)
    ok = summary_reads.build_prompt(
        story.pk, mode=PRIVATE, scope=PromptScope.PARTS, first_text="21", last_text="220"
    )
    assert "### Chương 21\n" in ok.text
    assert ok.text.endswith("### Chương 220")

    # 201 refused (chapters 21..221)
    with pytest.raises(TooManyPromptParts) as err:
        summary_reads.build_prompt(
            story.pk, mode=PRIVATE, scope=PromptScope.PARTS, first_text="21", last_text="221"
        )
    assert err.value.public_message == "Chọn từ 1 đến 200 chương một lần."

    # Reversed refused
    with pytest.raises(InvalidPartRange) as rev_err:
        summary_reads.build_prompt(
            story.pk, mode=PRIVATE, scope=PromptScope.PARTS, first_text="20", last_text="1"
        )
    assert rev_err.value.public_message == (
        "Từ và Đến ghi như 1 và 20, hoặc Quyển 3 chương 1 và Quyển 3 chương 15; "
        "chỗ đầu không sau chỗ cuối."
    )

    # Side chapter 15.5 inside 14..16, and Ngoại truyện 1 inside 249..Ngoại truyện 1
    mid = summary_reads.build_prompt(
        story.pk, mode=PRIVATE, scope=PromptScope.PARTS, first_text="14", last_text="16"
    )
    assert (
        "### Chương 14\n### Chương 15\n### Chương 15.5: Phiên ngoại nhỏ\n### Chương 16" in mid.text
    )
    tail = summary_reads.build_prompt(
        story.pk,
        mode=PRIVATE,
        scope=PromptScope.PARTS,
        first_text="249",
        last_text="Ngoại truyện 1",
    )
    assert "### Chương 249\n### Chương 250\n### Ngoại truyện 1" in tail.text

    # Film: 200 accepted, 201 refused, reversed refused
    film = make_film("Phim 210")
    film_services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=210)
    ok_film = summary_reads.build_prompt(
        film.pk,
        mode=PRIVATE,
        scope=PromptScope.PARTS,
        first_text="Mùa 1 tập 1",
        last_text="Mùa 1 tập 200",
    )
    assert "### Mùa 1 tập 200" in ok_film.text
    with pytest.raises(TooManyPromptParts) as film_too_many:
        summary_reads.build_prompt(
            film.pk,
            mode=PRIVATE,
            scope=PromptScope.PARTS,
            first_text="Mùa 1 tập 1",
            last_text="Mùa 1 tập 201",
        )
    assert film_too_many.value.public_message == "Chọn từ 1 đến 200 tập một lần."
    with pytest.raises(InvalidPartRange) as film_rev:
        summary_reads.build_prompt(
            film.pk,
            mode=PRIVATE,
            scope=PromptScope.PARTS,
            first_text="Mùa 1 tập 12",
            last_text="Mùa 1 tập 1",
        )
    assert film_rev.value.public_message == (
        "Từ và Đến ghi như Mùa 1 tập 1 và Mùa 1 tập 12; chỗ đầu không sau chỗ cuối."
    )


def test_places_between_unknown_count_and_open_volume_include_first_chapter() -> None:
    unknown = make_fiction("Truyện chưa biết số")
    fiction_services.add_chapter(unknown.pk, mode=PRIVATE, number=Decimal("15.5"))

    # Unknown count: 14 -> 16 with a row 15.5
    p1 = summary_reads.build_prompt(
        unknown.pk, mode=PRIVATE, scope=PromptScope.PARTS, first_text="14", last_text="16"
    )
    assert "## Từng chương\n### Chương 14\n### Chương 15\n### Chương 15.5\n### Chương 16" in p1.text

    # Unknown count: Quyển 3 chương 1 -> 3 includes chapter 1
    p2 = summary_reads.build_prompt(
        unknown.pk,
        mode=PRIVATE,
        scope=PromptScope.PARTS,
        first_text="Quyển 3 chương 1",
        last_text="Quyển 3 chương 3",
    )
    assert (
        "## Từng chương\n### Quyển 3, chương 1\n### Quyển 3, chương 2\n### Quyển 3, chương 3"
        in p2.text
    )

    # Volumes "3, 0": Quyển 1 chương 2 -> Quyển 2 chương 2
    vol_open = make_fiction("Truyện quyển mở", volume_chapters="3, 0")
    p3 = summary_reads.build_prompt(
        vol_open.pk,
        mode=PRIVATE,
        scope=PromptScope.PARTS,
        first_text="Quyển 1 chương 2",
        last_text="Quyển 2 chương 2",
    )
    assert (
        "## Từng chương\n"
        "### Quyển 1, chương 2\n"
        "### Quyển 1, chương 3\n"
        "### Quyển 2, chương 1\n"
        "### Quyển 2, chương 2" in p3.text
    )


# --- preview & import rules ---------------------------------------------------------------


def test_preview_order_states_ticks_name_warning_and_left_out_fields() -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ", chapter_count=10)
    vault_services.add_name(
        story.pk, mode=PRIVATE, text="剑梦江湖", language=NameLanguage.ZH, primary=False, now=T0
    )
    fiction_services.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="Tên cũ 1",
        marked=True,
        note="Đoạn hay giữ nguyên",
        summary="Tóm tắt cũ 1.",
    )
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("2"), title="Tên 2", summary="Tóm tắt giống."
    )
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("3"), title="Tên cũ 3", summary="Tóm tắt 3."
    )
    vault_services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Đại hội",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("5")),
        summary="Giai đoạn cũ.",
    )

    answer = (
        "# Tên Truyện Sai\n\n"
        "## Giai đoạn\n"
        "### Đại hội (chương 1 - 10)\n"
        "Giai đoạn cũ.\n"
        "### Giai đoạn mới\n"
        "Khởi đầu.\n\n"
        "## Từng chương\n"
        "### Chương 1\n"
        "Tóm tắt mới 1.\n"
        "### Chương 2\n"
        "Tóm tắt giống.\n"
        "### Chương 3: Tên mới 3\n"
        "Tóm tắt 3.\n"
        "### Chương 4\n"
        "Tóm tắt mới 4.\n"
    )
    preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=answer)
    assert preview.errors == ()
    assert (
        preview.name_warning
        == "Bài này ghi tên “Tên Truyện Sai”. Kiểm tra lại có đúng truyện không."
    )
    assert preview.summary_line == "2 mới · 3 thay · 1 giống."
    # Order: Thay first, then Mới, then Giống
    assert [row.state for row in preview.rows] == [
        RowState.CHANGE,
        RowState.CHANGE,
        RowState.CHANGE,
        RowState.NEW,
        RowState.NEW,
        RowState.SAME,
    ]
    assert [row.ticked for row in preview.rows] == [True, True, True, True, True, False]
    assert [row.selectable for row in preview.rows] == [True, True, True, True, True, False]

    by_label = {row.label: row for row in preview.rows}
    # Stage with same summary but different range is "Thay" and shows both ranges
    assert by_label["Giai đoạn “Đại hội”"].state is RowState.CHANGE
    assert "chương 1 → 5" in by_label["Giai đoạn “Đại hội”"].current_text
    assert "chương 1 → 10" in by_label["Giai đoạn “Đại hội”"].incoming_text
    # Chapter 3 with same summary but different title is "Thay" and shows both titles
    assert by_label["Chương 3"].state is RowState.CHANGE
    assert "Tên cũ 3" in by_label["Chương 3"].current_text
    assert "Tên mới 3" in by_label["Chương 3"].incoming_text
    # Chapter 2 leaves title out -> "Giống"
    assert by_label["Chương 2"].state is RowState.SAME

    # Importing only selected items writes only those, keeps marks/notes/left-out title
    chosen = [
        by_label["Giai đoạn “Đại hội”"].key,
        by_label["Chương 1"].key,
        by_label["Chương 3"].key,
        by_label["Chương 4"].key,
    ]
    result = summary_services.import_summaries(
        story.pk,
        mode=PRIVATE,
        now=T1,
        text=answer,
        chosen=chosen,
        fingerprint=preview.fingerprint,
    )
    assert result.message == "Đã nhập 4 mục."
    ch1 = Chapter.objects.get(story=story, number=Decimal("1"))
    assert (ch1.title, ch1.summary, ch1.marked, ch1.note) == (
        "Tên cũ 1",
        "Tóm tắt mới 1.",
        True,
        "Đoạn hay giữ nguyên",
    )
    ch3 = Chapter.objects.get(story=story, number=Decimal("3"))
    assert (ch3.title, ch3.summary) == ("Tên mới 3", "Tóm tắt 3.")
    ch4 = Chapter.objects.get(story=story, number=Decimal("4"))
    assert (ch4.volume, ch4.summary) == (0, "Tóm tắt mới 4.")
    arc = WorkArc.objects.get(entry=story, name="Đại hội")
    assert arc.work_range == WorkRange(RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("10")))
    assert not WorkArc.objects.filter(entry=story, name="Giai đoạn mới").exists()

    # Alias in # line produces no warning
    alias_preview = summary_reads.preview_summaries(
        story.pk, mode=PRIVATE, text="# 剑梦江湖\n## Tóm tắt toàn bộ\nOk."
    )
    assert alias_preview.name_warning == ""


def test_existing_episode_without_summary_is_new_and_missing_episode_is_added() -> None:
    film = make_film("Phim bộ")
    [ep1] = film_services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=1)
    film_services.update_episode(ep1.pk, mode=PRIVATE, changes={"marked": True, "note": "Cảnh đẹp"})
    answer = (
        "# Phim bộ\n"
        "## Từng tập\n"
        "### Mùa 1 tập 1\n"
        "Tóm tắt tập 1.\n"
        "### Mùa 1 tập 2: Tập mới\n"
        "Tóm tắt tập 2.\n"
    )
    preview = summary_reads.preview_summaries(film.pk, mode=PRIVATE, text=answer)
    assert preview.summary_line == "2 mới · 0 thay · 0 giống."
    assert all(row.state is RowState.NEW for row in preview.rows)

    result = summary_services.import_summaries(
        film.pk,
        mode=PRIVATE,
        now=T1,
        text=answer,
        chosen=[r.key for r in preview.rows],
        fingerprint=preview.fingerprint,
    )
    assert result.message == "Đã nhập 2 mục."
    ep1.refresh_from_db()
    assert (ep1.summary, ep1.marked, ep1.note) == ("Tóm tắt tập 1.", True, "Cảnh đẹp")
    ep2 = Episode.objects.get(film=film, season=1, number=2)
    assert (ep2.title, ep2.summary) == ("Tập mới", "Tóm tắt tập 2.")


def test_story_in_volumes_refuses_volumeless_chapter_unless_row_exists_and_allows_extras() -> None:
    story = make_fiction("Truyện quyển", volume_chapters="10, 10")
    fiction_services.add_chapter(story.pk, mode=PRIVATE, volume=None, number=Decimal("99"))

    refused = summary_reads.preview_summaries(
        story.pk,
        mode=PRIVATE,
        text="# Truyện quyển\n## Từng chương\n### Chương 1\nTóm tắt.",
    )
    assert [(e.line, e.message) for e in refused.errors] == [
        (3, "Dòng 3: truyện đang chia quyển, ghi cả quyển, ví dụ “### Quyển 3, chương 2”.")
    ]

    allowed = summary_reads.preview_summaries(
        story.pk,
        mode=PRIVATE,
        text=(
            "# Truyện quyển\n## Từng chương\n"
            "### Chương 99\nCó sẵn.\n"
            "### Ngoại truyện 1\nKhông cần quyển.\n"
            "### Quyển 1, chương 1\nCó quyển.\n"
        ),
    )
    assert allowed.errors == ()
    assert allowed.summary_line == "3 mới · 0 thay · 0 giống."


def test_nothing_ticked_everything_same_and_stale_rev_refuse_cleanly() -> None:
    story = make_fiction("Truyện kiểm", work=WorkData(summary="Sẵn có."))
    same_text = "# Truyện kiểm\n## Tóm tắt toàn bộ\nSẵn có."
    same = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=same_text)
    assert same.has_changes is False
    with pytest.raises(summary_services.EverythingSame) as same_err:
        summary_services.import_summaries(
            story.pk,
            mode=PRIVATE,
            now=T1,
            text=same_text,
            chosen=[],
            fingerprint=same.fingerprint,
        )
    assert same_err.value.public_message == "Mọi mục đều giống bản đang có, không có gì để nhập."

    changed_text = "# Truyện kiểm\n## Từng chương\n### Chương 1\nMới 1."
    preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=changed_text)
    with pytest.raises(summary_services.SummaryNothingChosen) as none_err:
        summary_services.import_summaries(
            story.pk,
            mode=PRIVATE,
            now=T1,
            text=changed_text,
            chosen=[],
            fingerprint=preview.fingerprint,
        )
    assert none_err.value.public_message == "Chưa chọn dòng nào để nhập."

    # Chapter added in between -> fingerprint mismatch -> returns fresh preview, writes nothing
    ch = fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("1"), summary="Đã đổi."
    )
    with pytest.raises(summary_services.SummaryPreviewChanged) as stale_err:
        summary_services.import_summaries(
            story.pk,
            mode=PRIVATE,
            now=T1,
            text=changed_text,
            chosen=[preview.rows[0].key],
            fingerprint=preview.fingerprint,
        )
    assert stale_err.value.preview.rows[0].state is RowState.CHANGE
    assert stale_err.value.preview.rows[0].current_text == "Đã đổi."
    assert Chapter.objects.get(story=story, number=Decimal("1")).summary == "Đã đổi."

    # Changing ONLY the note (so rev changes while title & summary stay the same) also refuses
    fresh = stale_err.value.preview
    fiction_services.update_chapter(ch.pk, mode=PRIVATE, changes={"note": "Ghi chú mới"})
    with pytest.raises(summary_services.SummaryPreviewChanged):
        summary_services.import_summaries(
            story.pk,
            mode=PRIVATE,
            now=T1,
            text=changed_text,
            chosen=[fresh.rows[0].key],
            fingerprint=fresh.fingerprint,
        )
    assert Chapter.objects.get(pk=ch.pk).summary == "Đã đổi."


def test_one_failing_item_rolls_back_all_writes_and_skips_reindex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    story = make_fiction("Truyện rollback")
    answer = "# Truyện rollback\n## Từng chương\n### Chương 1\nA.\n### Chương 2\nB."
    preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=answer)

    real_add = fiction_services.add_chapter
    calls = 0

    def fail_second(*args: Any, **kwargs: Any) -> Chapter:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise fiction_services.InvalidChapter
        return real_add(*args, **kwargs)

    monkeypatch.setattr(fiction_services, "add_chapter", fail_second)
    reindexed: list[str] = []
    real_replace = vault_adapters.replace_document

    def spy_replace(doc_id: str, **kw: Any) -> None:
        reindexed.append(doc_id)
        real_replace(doc_id, **kw)

    monkeypatch.setattr(vault_adapters, "replace_document", spy_replace)

    with pytest.raises(summary_services.SummaryWriteFailed):
        summary_services.import_summaries(
            story.pk,
            mode=PRIVATE,
            now=T1,
            text=answer,
            chosen=[r.key for r in preview.rows],
            fingerprint=preview.fingerprint,
        )
    assert not Chapter.objects.filter(story=story).exists()
    assert reindexed == []


def test_200_chapters_rebuild_index_once_and_do_not_stamp_story(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.assistant.models import Chunk

    story = make_fiction(
        "Truyện 200",
        chapter_count=200,
        progress=Place(0, PlaceKind.CHAPTER, Decimal("5")),
    )
    # Mark chapter 200 with a note so its title appears in assistant chunks as well as search.
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("200"), marked=True, note="Đoạn chốt"
    )
    rev_before = story.rev
    outbox_before = set(SyncChange.objects.values_list("id", flat=True))

    lines = (
        ["# Truyện 200", "## Từng chương"]
        + [f"### Chương {n}\nTóm tắt chương {n}." for n in range(1, 200)]
        + ["### Chương 200: MocCuoiHaiTram\nTinhTietDocNhat200."]
    )
    text = "\n".join(lines)
    preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=text)
    assert preview.summary_line == "200 mới · 0 thay · 0 giống."

    reindexed: list[str] = []
    real_replace = vault_adapters.replace_document

    def spy_replace(doc_id: str, **kw: Any) -> None:
        reindexed.append(doc_id)
        real_replace(doc_id, **kw)

    monkeypatch.setattr(vault_adapters, "replace_document", spy_replace)

    result = summary_services.import_summaries(
        story.pk,
        mode=PRIVATE,
        now=T1,
        text=text,
        chosen=[r.key for r in preview.rows],
        fingerprint=preview.fingerprint,
    )
    assert result.message == "Đã nhập 200 mục."
    assert reindexed == [story.pk.hex]

    # Search document and assistant chunks reflect the last chapter after the single rebuild.
    hits = vault_reads.search_global("TinhTietDocNhat200", mode=PRIVATE, tag_ids=())
    assert [hit.pk for group in hits.groups for hit in group.items] == [story.pk]
    chunk_texts = "\n".join(Chunk.objects.filter(page_id=story.pk).values_list("body", flat=True))
    assert "MocCuoiHaiTram" in chunk_texts

    story.refresh_from_db()
    assert story.rev == rev_before
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("5"))
    new_changes = list(SyncChange.objects.exclude(id__in=outbox_before))
    assert len(new_changes) == 200
    assert {c.entity for c in new_changes} == {"fiction.chapter"}

    # Mixed import (work summary + ideas + stage + chapter): one rebuild, stamps story once.
    reindexed.clear()
    outbox_before_work = set(SyncChange.objects.values_list("id", flat=True))
    mixed_text = (
        "# Truyện 200\n"
        "## Tóm tắt toàn bộ\nTomTatToanBoMix.\n"
        "## Ý tưởng để học\n### Thế giới\nYTuongMix.\n"
        "## Giai đoạn\n### GiaiDoanMix (chương 1 - 50)\nNoiDungGiaiDoanMix.\n"
        "## Từng chương\n### Chương 200: MocMixMoi\nNoiDungChuongMix.\n"
    )
    mixed_preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=mixed_text)
    summary_services.import_summaries(
        story.pk,
        mode=PRIVATE,
        now=T1,
        text=mixed_text,
        chosen=[r.key for r in mixed_preview.rows],
        fingerprint=mixed_preview.fingerprint,
    )
    story.refresh_from_db()
    assert story.rev != rev_before
    assert reindexed == [story.pk.hex]
    mixed_changes = list(SyncChange.objects.exclude(id__in=outbox_before_work))
    assert [c.entity for c in mixed_changes].count("vault.entry") == 1
    for word in ("TomTatToanBoMix", "YTuongMix", "NoiDungGiaiDoanMix", "NoiDungChuongMix"):
        found = vault_reads.search_global(word, mode=PRIVATE, tag_ids=())
        assert [hit.pk for group in found.groups for hit in group.items] == [story.pk]
    chunk_texts = "\n".join(Chunk.objects.filter(page_id=story.pk).values_list("body", flat=True))
    assert "TomTatToanBoMix" in chunk_texts
    assert "YTuongMix" in chunk_texts
    assert "NoiDungGiaiDoanMix" in chunk_texts
    assert "MocMixMoi" in chunk_texts


def test_import_1000_chapters_all_ticked_succeeds() -> None:
    story = make_fiction("Truyện 1000", chapter_count=1000)
    text = "\n".join(
        ["# Truyện 1000", "## Từng chương"]
        + [f"### Chương {n}\nTóm tắt {n}." for n in range(1, 1001)]
    )
    preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=text)
    result = summary_services.import_summaries(
        story.pk,
        mode=PRIVATE,
        now=T1,
        text=text,
        chosen=[r.key for r in preview.rows],
        fingerprint=preview.fingerprint,
    )
    assert result.message == "Đã nhập 1000 mục."
    assert fiction_reads.list_chapters(story.pk, mode=PRIVATE).count() == 1000


def test_export_then_preview_gives_same_for_every_item() -> None:
    story = make_fiction(
        "Truyện xuất",
        work=WorkData(summary="Tóm tắt\n### giả", ideas="### Thế giới\nRộng.\n### Bất ngờ"),
    )
    vault_services.add_arc(story.pk, mode=PRIVATE, name="Finale (chương 1 - 2)", summary="Kết.")
    vault_services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Mở đầu",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("3")),
        summary="## Đầu tiên",
    )
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("1"), title="Khởi", summary="```code\n# x\n```"
    )
    exported = summary_reads.export_summaries(story.pk, mode=PRIVATE, fetch_site="same-origin")
    preview = summary_reads.preview_summaries(story.pk, mode=PRIVATE, text=exported.text)
    assert preview.errors == ()
    assert preview.summary_line == "0 mới · 0 thay · 5 giống."
    assert preview.has_changes is False


def test_nsfw_author_is_omitted_from_normal_story_even_with_pin_and_included_for_nsfw_story() -> (
    None
):
    normal = make_fiction("Truyện thường")
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    public_author = make_person("Tác giả thường")
    nsfw_author = make_person("Tác giả ẩn CANARY-PRIVATE", nsfw=True)
    for work in (normal, hidden):
        add_credit(work.pk, mode=PRIVATE, person_id=public_author.pk, role=CreditRole.AUTHOR)
        add_credit(work.pk, mode=PRIVATE, person_id=nsfw_author.pk, role=CreditRole.AUTHOR)

    for mode in (PUBLIC, PRIVATE):
        prompt = summary_reads.build_prompt(normal.pk, mode=mode)
        assert "Tác giả: Tác giả thường" in prompt.text
        assert "CANARY-PRIVATE" not in prompt.text
        dl = summary_reads.download_prompt(normal.pk, mode=mode, fetch_site="same-origin")
        exp = summary_reads.export_summaries(normal.pk, mode=mode, fetch_site="same-origin")
        assert dl.file_name == "tom-tat.md"
        assert exp.file_name == "tom-tat-da-co.md"
        assert "CANARY-PRIVATE" not in dl.text
        assert "CANARY-PRIVATE" not in exp.text

    priv_prompt = summary_reads.download_prompt(hidden.pk, mode=PRIVATE, fetch_site="same-origin")
    priv_export = summary_reads.export_summaries(hidden.pk, mode=PRIVATE, fetch_site="same-origin")
    assert priv_prompt.file_name == "tom-tat-nsfw.md"
    assert priv_export.file_name == "tom-tat-da-co-nsfw.md"
    assert "Tác giả: Tác giả thường, Tác giả ẩn CANARY-PRIVATE" in priv_prompt.text
    assert "Tác giả: Tác giả thường, Tác giả ẩn CANARY-PRIVATE" in priv_export.text


def test_defer_index_runs_once_for_target_and_immediately_for_other_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = make_fiction("Truyện một")
    second = make_fiction("Truyện hai")
    calls: list[str] = []
    real_replace = vault_adapters.replace_document

    def spy_replace(doc_id: str, **kw: Any) -> None:
        calls.append(doc_id)
        real_replace(doc_id, **kw)

    monkeypatch.setattr(vault_adapters, "replace_document", spy_replace)
    with vault_indexing.defer_index(first.pk):
        vault_indexing.index_entry(first.pk)
        vault_indexing.index_entry(first.pk)
        vault_indexing.index_entry(second.pk)
        assert calls == [second.pk.hex]
    assert calls == [second.pk.hex, first.pk.hex]
    assert film_reads.list_film(mode=PRIVATE).count() == 0
