from decimal import Decimal
from itertools import product
from unicodedata import normalize
from uuid import UUID

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.assistant.models import Chunk
from apps.assistant.selectors import index_counts, visible_chunks
from apps.assistant.tests.entries import (
    FILM,
    KINDS,
    NOW,
    PLACE,
    PRIVATE,
    STORY,
    entry,
    leftover_chunk,
    received,
)
from apps.fiction.services import add_chapter, remove_chapter, update_chapter, update_fiction
from apps.film.services import add_episodes, remove_episode, update_episode, update_film
from apps.knowledge.tests.factories import make_note
from apps.location.models import Ward
from apps.location.services import update_place
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.vault import indexing, replica, services
from apps.vault.models import (
    ENTRY_ENTITY,
    Country,
    Entry,
    Language,
    NameLanguage,
    ProgressStatus,
    ReleaseStatus,
    RunStatus,
    Tag,
)
from apps.vault.services import RunData
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind

pytestmark = pytest.mark.django_db


def chunks(pk: UUID) -> list[Chunk]:
    return list(Chunk.objects.filter(page_id=pk).order_by("order"))


def word_rows() -> set[int]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT rowid FROM assistant_words_all")
        return {number for (number,) in cursor.fetchall()}


def test_story_lines_review_and_link_exclusions() -> None:
    story = entry(STORY, "Kiếm Mây")
    country = Country.objects.get(code="CN")
    language = Language.objects.get(code="vi")
    review = normalize("NFD", "Nhân vật chính trở về.  \n") + "x" * 1510
    update_fiction(
        story.pk,
        mode=PRIVATE,
        now=NOW,
        changes={
            "country": country.pk,
            "original_language": language.pk,
            "year": 2017,
            "release_status": ReleaseStatus.ONGOING,
            "status": ProgressStatus.IN_PROGRESS,
            "review": review,
            "progress": Place(0, PlaceKind.CHAPTER, Decimal("12")),
            "chapter_count": 40,
        },
    )
    services.add_name(
        story.pk, mode=PRIVATE, text="Cloud Sword", language=NameLanguage.EN, primary=False, now=NOW
    )
    services.add_name(
        story.pk, mode=PRIVATE, text="Kiếm Bạc", language=NameLanguage.VI, primary=False, now=NOW
    )
    for name in ("HE", "Cổ Trang"):
        services.tag_entry(story.pk, Tag.objects.get(name=name).pk, mode=PRIVATE, now=NOW)
    writer = make_person("CANARY-PRIVATE Writer", nsfw=True)
    add_credit(story.pk, mode=PRIVATE, person_id=writer.pk, role=CreditRole.AUTHOR)

    main, *reviews = chunks(story.pk)
    assert (main.title, main.path, main.heading) == ("Kiếm Mây", "", None)
    assert main.body.splitlines() == [
        "Loại mục: Truyện",
        "Tên khác: Cloud Sword, Kiếm Bạc",
        "Tag: Cổ Trang, HE",
        "Định dạng: Truyện chữ",
        f"Quốc gia: {country.name_vi}",
        f"Ngôn ngữ gốc: {language.name_vi}",
        "Năm: 2017",
        "Trạng thái phát hành: Đang ra",
        "Trạng thái: Đang đọc/xem",
    ]
    assert reviews[0].body == "Nhân vật chính trở về."
    assert [len(part.body) for part in reviews[1:]] == [1500, 10]
    assert all(
        part.heading is None and part.path == "Nhận xét" and len(part.body) <= 1500
        for part in reviews
    )


def test_film_lines_omit_adaptation_cast_episode_and_blanks() -> None:
    film = entry(FILM, "Cloud Film")
    story = entry(STORY, "CANARY-PRIVATE Adaptation", nsfw=True)
    update_film(film.pk, mode=PRIVATE, now=NOW, changes={"adapted_from": story.pk})
    actor = make_person("CANARY-PRIVATE Actor", nsfw=True)
    add_credit(film.pk, mode=PRIVATE, person_id=actor.pk, role=CreditRole.ACTOR)
    [episode] = add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=1)
    update_episode(episode.pk, mode=PRIVATE, changes={"title": "Episode label"})

    [main] = chunks(film.pk)
    assert main.body.splitlines() == [
        "Loại mục: Phim",
        "Định dạng: Phim lẻ",
        "Hình thức: Hoạt hình",
    ]


def test_place_lines_and_kind_fallback_when_primary_is_missing() -> None:
    place = entry(PLACE, "Quán Mây")
    ward = Ward.objects.get(province__code="68", name="Phường Xuân Hương - Đà Lạt")
    update_place(
        place.pk,
        mode=PRIVATE,
        now=NOW,
        changes={
            "place_type": "drink",
            "status": "visited",
            "last_visited_on": "12/2026",
            "street": "12 Trần Phú",
            "ward": ward.pk,
            "coordinates": "11.930501, 108.447901",
        },
    )
    services.add_name(
        place.pk, mode=PRIVATE, text="Cloud Café", language=NameLanguage.EN, primary=False, now=NOW
    )
    place.names.filter(is_primary=True).delete()
    indexing.index_entry(place.pk)

    [main] = chunks(place.pk)
    assert main.title == "Địa điểm"
    assert main.body.splitlines() == [
        "Loại mục: Địa điểm",
        "Tên khác: Cloud Café",
        "Loại: Quán nước",
        "Trạng thái: Đã đến",
        "Ghé gần nhất: 12/2026",
        "Địa chỉ: 12 Trần Phú, Phường Xuân Hương - Đà Lạt, Tỉnh Lâm Đồng",
        "Quốc gia: Việt Nam",
    ]
    japan = Country.objects.get(code="JP")
    abroad = entry(PLACE, "Cloud Cafe International")
    update_place(abroad.pk, mode=PRIVATE, now=NOW, changes={"country": japan.pk})
    assert "Ghé gần nhất" not in chunks(abroad.pk)[0].body
    assert chunks(abroad.pk)[0].body == f"Loại mục: Địa điểm\nQuốc gia: {japan.name_vi}"


def test_hook_updates_names_and_tags_on_each_write() -> None:
    story = entry(STORY, "Cloud Sword")
    [main] = chunks(story.pk)
    assert main.title == "Cloud Sword"
    alias = services.add_name(
        story.pk, mode=PRIVATE, text="Moon Blade", language=NameLanguage.EN, primary=False, now=NOW
    )
    assert "Tên khác: Moon Blade" in chunks(story.pk)[0].body
    services.rename_entry(story.pk, mode=PRIVATE, now=NOW, text="Lake Sword")
    assert chunks(story.pk)[0].title == "Lake Sword"
    services.remove_name(alias.pk, mode=PRIVATE, now=NOW)
    assert "Tên khác:" not in chunks(story.pk)[0].body
    group = services.create_group(mode=PRIVATE, name="Synthetic genre")
    tag = services.create_tag(group.pk, mode=PRIVATE, name="Swordcraft")
    services.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert "Tag: Swordcraft" in chunks(story.pk)[0].body
    services.rename_tag(tag.pk, mode=PRIVATE, name="Lakecraft")
    assert "Tag: Lakecraft" in chunks(story.pk)[0].body
    services.untag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert "Tag:" not in chunks(story.pk)[0].body
    services.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    services.delete_tag(tag.pk, mode=PRIVATE)
    assert "Tag:" not in chunks(story.pk)[0].body


def test_unchanged_reindex_does_not_write_and_changed_review_keeps_other_vector() -> None:
    story = entry(STORY, "Cloud Sword", review="Before")
    main, review = chunks(story.pk)
    Chunk.objects.filter(page_id=story.pk).update(vector=b"test", vector_model="sample")
    with CaptureQueriesContext(connection) as captured:
        indexing.index_entry(story.pk)
    assert not any(
        "assistant" in query["sql"]
        and query["sql"].lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE"))
        for query in captured.captured_queries
    )
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"review": "After"})
    main_after, review_after = chunks(story.pk)
    assert (main_after.pk, main_after.vector, main_after.vector_model) == (
        main.pk,
        b"test",
        "sample",
    )
    assert (review_after.pk, review_after.body, review_after.vector) == (review.pk, "After", None)


def test_unregistered_and_missing_module_rows_are_not_indexed() -> None:
    assert not chunks(make_note("CANARY-PRIVATE Note").pk)
    assert not chunks(make_person("CANARY-PRIVATE Person", nsfw=True).pk)
    story = entry(STORY, "Cloud Sword")
    assert chunks(story.pk)
    from apps.fiction.models import Fiction

    Fiction.objects.filter(pk=story.pk)._raw_delete("default")
    indexing.index_entry(story.pk)
    assert not chunks(story.pk)


@pytest.mark.parametrize(
    ("kind", "nsfw", "trashed"),
    list(product(KINDS, (False, True), (False, True))),
)
def test_entry_chunks_follow_vault_visibility(kind: str, nsfw: bool, trashed: bool) -> None:
    title = "CANARY-PRIVATE sample" if nsfw else "Public sample"
    row = entry(kind, title, nsfw=nsfw)
    if trashed:
        services.trash_entry(row.pk, mode=PRIVATE, now=NOW)
    stored = chunks(row.pk)
    assert bool(stored) is not (nsfw or trashed)
    assert word_rows() == {part.number for part in stored}


@pytest.mark.parametrize("method", ["service", "received", "chosen"])
def test_marking_nsfw_drops_the_chunks_at_once_and_clearing_brings_them_back(method: str) -> None:
    def mark(*, nsfw: bool) -> None:
        if method == "service":
            services.set_nsfw(row.pk, mode=PRIVATE, now=NOW, nsfw=nsfw)
        elif method == "received":
            replica.write_received(received(row, nsfw=nsfw))
        else:
            replica.write_chosen(received(row, nsfw=nsfw), rev=new_id())

    row = entry(STORY, "CANARY-PRIVATE Sample", review="Hidden review")
    before = [(part.title, part.path, part.body) for part in chunks(row.pk)]
    Chunk.objects.filter(page_id=row.pk).update(vector=b"test", vector_model="sample")
    assert len(before) == len(word_rows()) == 2

    mark(nsfw=True)
    assert not Chunk.objects.exists()  # the vectors lie in the same rows
    assert not word_rows()

    mark(nsfw=False)
    stored = chunks(row.pk)
    assert [(part.title, part.path, part.body) for part in stored] == before
    assert all(part.vector is None for part in stored)  # as for a new entry
    assert word_rows() == {part.number for part in stored}


def test_failed_mark_keeps_the_chunks_with_the_entry() -> None:
    row = entry(STORY, "Cloud Sword", review="Before")
    numbers = word_rows()
    with transaction.atomic():
        services.set_nsfw(row.pk, mode=PRIVATE, now=NOW, nsfw=True)
        assert not word_rows()
        transaction.set_rollback(True)
    assert not Entry.objects.get(pk=row.pk).nsfw
    assert {part.number for part in chunks(row.pk)} == word_rows() == numbers


def test_trash_and_restore_move_chunks_and_words() -> None:
    row = entry(FILM, "Cloud film", review="Before")
    assert len(word_rows()) == 2
    services.trash_entry(row.pk, mode=PRIVATE, now=NOW)
    assert not chunks(row.pk)
    assert not word_rows()
    services.restore_entry(row.pk, mode=PRIVATE, now=NOW)
    assert len(word_rows()) == len(chunks(row.pk)) == 2


def test_a_leftover_chunk_of_a_hidden_entry_is_neither_visible_nor_counted() -> None:
    hidden = entry(STORY, "CANARY-PRIVATE sample", nsfw=True)
    shown = entry(PLACE, "Public sample")
    leftover_chunk(hidden, "CANARY-PRIVATE sample")
    trashed = entry(FILM, "Trashed sample")
    services.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    leftover_chunk(trashed, "Trashed sample")

    assert set(visible_chunks().values_list("page_id", flat=True)) == {shown.pk}
    counts = index_counts()
    assert (counts.chunks, counts.entries, counts.with_vector) == (1, 1, 0)


@pytest.mark.parametrize("method", ["purge", "empty", "received", "raw"])
def test_purge_removes_chunks_and_words(method: str) -> None:
    row = entry(PLACE, "Cloud Café", review="First")
    numbers = word_rows()
    assert len(numbers) == 2
    if method in {"purge", "empty"}:
        # Simulate stale chunks left behind by an older writer, so this tests the purge.
        Entry.objects.filter(pk=row.pk).update(deleted_at=NOW)
    if method == "purge":
        services.purge_entry(row.pk, mode=PRIVATE)
    elif method == "empty":
        services.empty_trash(mode=PRIVATE)
    elif method == "received":
        replica.delete_received(ENTRY_ENTITY, row.pk)
    else:
        Entry.objects.filter(pk=row.pk).delete()
    assert not chunks(row.pk)
    assert not (numbers & word_rows())


def test_story_chunks_include_runs_and_update_on_add_and_remove_while_film_has_none() -> None:
    story = entry(STORY, "Kiếm Mây")
    film = entry(FILM, "Phim Mây")
    long_note = "Bản dịch cũ rất hay " + ("z" * 110)

    run1 = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=NOW,
        run=RunData(RunStatus.DONE, started_on="2019", ended_on="05/2020", note=long_note),
    )
    run2 = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=NOW,
        run=RunData(RunStatus.IN_PROGRESS, started_on="2026"),
    )

    assert chunks(story.pk)[0].body.splitlines() == [
        "Loại mục: Truyện",
        "Định dạng: Truyện chữ",
        f"Lần đọc 1: 2019 → 05/2020 · Đã đọc · {long_note}",
        "Lần đọc 2: từ 2026 · Đang đọc",
    ]
    assert chunks(film.pk)[0].body.splitlines() == [
        "Loại mục: Phim",
        "Định dạng: Phim lẻ",
        "Hình thức: Hoạt hình",
    ]

    services.remove_run(run1.pk, mode=PRIVATE, now=NOW)
    assert chunks(story.pk)[0].body.splitlines() == [
        "Loại mục: Truyện",
        "Định dạng: Truyện chữ",
        "Lần đọc 1: từ 2026 · Đang đọc",
    ]
    services.remove_run(run2.pk, mode=PRIVATE, now=NOW)
    assert chunks(story.pk)[0].body.splitlines() == [
        "Loại mục: Truyện",
        "Định dạng: Truyện chữ",
    ]


def test_nsfw_story_with_runs_has_no_chunks() -> None:
    hidden = entry(STORY, "CANARY-PRIVATE Story", nsfw=True)
    services.add_run(
        hidden.pk,
        mode=PRIVATE,
        now=NOW,
        run=RunData(RunStatus.DONE, ended_on="2020", note="CANARY-PRIVATE run"),
    )
    assert not chunks(hidden.pk)
    assert not word_rows()


def test_story_chunks_include_marked_chapter_notes_only_and_update_on_writes() -> None:
    story = entry(STORY, "Kiếm Mây")
    c12 = add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("12"),
        title="Đại chiến Hắc Phong",
        note="Cảnh đấu kiếm trong mưa",
        summary="Tóm tắt chưa đưa vào trợ lý",
    )
    add_chapter(story.pk, mode=PRIVATE, number=Decimal("15"), note="Chỉ có ghi chú")
    add_chapter(story.pk, mode=PRIVATE, number=Decimal("16"), marked=True, title="Đánh dấu trống")
    add_chapter(story.pk, mode=PRIVATE, number=Decimal("17"), summary="Chỉ tóm tắt")

    assert chunks(story.pk)[0].body.splitlines() == [
        "Loại mục: Truyện",
        "Định dạng: Truyện chữ",
        "Chương 12 · Đại chiến Hắc Phong: Cảnh đấu kiếm trong mưa",
        "Chương 15: Chỉ có ghi chú",
    ]

    update_chapter(c12.pk, mode=PRIVATE, changes={"note": "Cảnh đấu kiếm dưới trăng"})
    assert "Chương 12 · Đại chiến Hắc Phong: Cảnh đấu kiếm dưới trăng" in chunks(story.pk)[0].body

    remove_chapter(c12.pk, mode=PRIVATE)
    assert "Đại chiến Hắc Phong" not in chunks(story.pk)[0].body


def test_nsfw_story_with_marked_chapters_has_no_chunks() -> None:
    hidden = entry(STORY, "CANARY-PRIVATE Story", nsfw=True)
    add_chapter(
        hidden.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="CANARY-PRIVATE chapter",
        note="CANARY-PRIVATE note",
    )
    assert not chunks(hidden.pk)
    assert not word_rows()


def test_film_chunks_include_marked_episode_notes_only_and_update_on_writes() -> None:
    film = entry(FILM, "Phim Mây")
    [ep1, ep2, ep3, ep4] = add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=4)
    update_episode(
        ep1.pk,
        mode=PRIVATE,
        changes={
            "title": "Đêm mưa",
            "note": "Cảnh chạy qua cầu",
            "summary": "Tóm tắt không vào trợ lý",
        },
    )
    update_episode(ep2.pk, mode=PRIVATE, changes={"note": "Chỉ có ghi chú"})
    update_episode(ep3.pk, mode=PRIVATE, changes={"marked": True, "title": "Đánh dấu trống"})
    update_episode(ep4.pk, mode=PRIVATE, changes={"summary": "Chỉ tóm tắt"})

    assert chunks(film.pk)[0].body.splitlines() == [
        "Loại mục: Phim",
        "Định dạng: Phim lẻ",
        "Hình thức: Hoạt hình",
        "Mùa 1 tập 1 · Đêm mưa: Cảnh chạy qua cầu",
        "Mùa 1 tập 2: Chỉ có ghi chú",
    ]
    assert "Tóm tắt không vào trợ lý" not in chunks(film.pk)[0].body
    assert "Chỉ tóm tắt" not in chunks(film.pk)[0].body

    update_episode(ep1.pk, mode=PRIVATE, changes={"note": "Cảnh dưới trăng"})
    assert "Mùa 1 tập 1 · Đêm mưa: Cảnh dưới trăng" in chunks(film.pk)[0].body

    remove_episode(ep1.pk, mode=PRIVATE)
    assert "Đêm mưa" not in chunks(film.pk)[0].body


def test_nsfw_film_with_marked_episodes_has_no_chunks() -> None:
    hidden = entry(FILM, "CANARY-PRIVATE Film", nsfw=True)
    [ep] = add_episodes(hidden.pk, mode=PRIVATE, season=1, first=1, last=1)
    update_episode(
        ep.pk,
        mode=PRIVATE,
        changes={"title": "CANARY-PRIVATE ep", "note": "CANARY-PRIVATE note"},
    )
    assert not chunks(hidden.pk)
    assert not word_rows()


def test_story_and_film_chunks_include_summary_ideas_and_stages_and_update() -> None:
    from shared.work_place import RangeEnd

    story = entry(STORY, "Kiếm Mây")
    update_fiction(
        story.pk,
        mode=PRIVATE,
        now=NOW,
        changes={"summary": "Cả hành trình tu kiếm.", "ideas": "Cách dựng hệ thống cảnh giới."},
    )
    arc = services.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Đại hội tông môn",
        first=RangeEnd(None, Decimal("40")),
        last=RangeEnd(None, Decimal("62")),
        summary="Nhân vật chính thắng trận bán kết.",
    )
    bare_arc = services.add_arc(story.pk, mode=PRIVATE, name="Hậu truyện")
    add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("40"), summary="Tóm tắt riêng chương 40 ở ngoài"
    )

    by_path = {chunk.path: chunk.body for chunk in chunks(story.pk)}
    assert by_path["Tóm tắt"] == "Cả hành trình tu kiếm."
    assert by_path["Ý tưởng để học"] == "Cách dựng hệ thống cảnh giới."
    arc_path = "Giai đoạn \u203a Đại hội tông môn (chương 40 → 62)"
    assert by_path[arc_path] == "Nhân vật chính thắng trận bán kết."
    assert by_path["Giai đoạn \u203a Hậu truyện"] == "Hậu truyện"
    assert all("Tóm tắt riêng chương 40" not in body for body in by_path.values())

    # Search DOES find the chapter summary, work summary, ideas and stage texts.
    from apps.vault.selectors import search_module

    def found(text: str) -> list[UUID]:
        return [
            item.pk
            for item in search_module(
                text, mode=PrivacyMode.PUBLIC, module="fiction", tag_ids=[], limit=10
            ).items
        ]

    for query in (
        "hành trình tu kiếm",
        "hệ thống cảnh giới",
        "đại hội tông môn",
        "thắng trận bán kết",
        "tóm tắt riêng chương 40",
    ):
        assert found(query) == [story.pk], query

    # Changing and removing updates both chunks and search.
    services.update_arc(arc.pk, mode=PRIVATE, changes={"summary": "Nhân vật chính rút lui."})
    updated_paths = {chunk.path: chunk.body for chunk in chunks(story.pk)}
    assert updated_paths[arc_path] == "Nhân vật chính rút lui."
    assert found("thắng trận bán kết") == []
    assert found("rút lui") == [story.pk]

    services.remove_arc(arc.pk, mode=PRIVATE)
    services.remove_arc(bare_arc.pk, mode=PRIVATE)
    assert arc_path not in {chunk.path for chunk in chunks(story.pk)}
    assert found("đại hội tông môn") == []

    # Film works the same with mùa / tập.
    film = entry(FILM, "Phim Mây")
    update_film(
        film.pk,
        mode=PRIVATE,
        now=NOW,
        changes={"summary": "Cốt truyện cả phim.", "ideas": "Kỹ thuật dựng cảnh mở màn."},
    )
    film_arc = services.add_arc(
        film.pk,
        mode=PRIVATE,
        name="Mùa khởi đầu",
        first=RangeEnd(1, Decimal("1")),
        last=RangeEnd(1, Decimal("6")),
        summary="Giới thiệu nhân vật.",
    )
    film_paths = {chunk.path: chunk.body for chunk in chunks(film.pk)}
    film_arc_path = "Giai đoạn \u203a Mùa khởi đầu (mùa 1, tập 1 → 6)"
    assert film_paths["Tóm tắt"] == "Cốt truyện cả phim."
    assert film_paths["Ý tưởng để học"] == "Kỹ thuật dựng cảnh mở màn."
    assert film_paths[film_arc_path] == "Giới thiệu nhân vật."
    assert [
        item.pk
        for item in search_module(
            "dựng cảnh mở màn", mode=PrivacyMode.PUBLIC, module="film", tag_ids=[], limit=10
        ).items
    ] == [film.pk]
    assert [
        item.pk
        for item in search_module(
            "giới thiệu nhân vật", mode=PrivacyMode.PUBLIC, module="film", tag_ids=[], limit=10
        ).items
    ] == [film.pk]

    services.remove_arc(film_arc.pk, mode=PRIVATE)
    assert film_arc_path not in {chunk.path for chunk in chunks(film.pk)}


def test_nsfw_work_with_summary_ideas_and_stages_has_no_chunks() -> None:
    from shared.work_place import RangeEnd

    hidden = entry(STORY, "CANARY-PRIVATE Story", nsfw=True)
    update_fiction(
        hidden.pk,
        mode=PRIVATE,
        now=NOW,
        changes={"summary": "CANARY-PRIVATE summary", "ideas": "CANARY-PRIVATE ideas"},
    )
    services.add_arc(
        hidden.pk,
        mode=PRIVATE,
        name="CANARY-PRIVATE stage",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("2")),
        summary="CANARY-PRIVATE stage summary",
    )
    assert not chunks(hidden.pk)
    assert not word_rows()


@pytest.mark.parametrize("kind", [STORY, FILM])
def test_marking_work_with_summary_ideas_and_stage_nsfw_drops_all_chunks(kind: str) -> None:
    from shared.work_place import RangeEnd

    work = entry(kind, "Tác phẩm thường")
    if kind == STORY:
        update_fiction(
            work.pk,
            mode=PRIVATE,
            now=NOW,
            changes={"summary": "Tóm tắt truyện.", "ideas": "Ý tưởng truyện."},
        )
        first, last = RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("10"))
    else:
        update_film(
            work.pk,
            mode=PRIVATE,
            now=NOW,
            changes={"summary": "Tóm tắt phim.", "ideas": "Ý tưởng phim."},
        )
        first, last = RangeEnd(1, Decimal("1")), RangeEnd(1, Decimal("6"))
    services.add_arc(
        work.pk,
        mode=PRIVATE,
        name="Giai đoạn đầu",
        first=first,
        last=last,
        summary="Tóm tắt giai đoạn đầu.",
    )

    stored = chunks(work.pk)
    paths = {chunk.path for chunk in stored}
    assert {"Tóm tắt", "Ý tưởng để học"} <= paths
    assert any(path.startswith("Giai đoạn \u203a Giai đoạn đầu") for path in paths)
    assert word_rows() == {chunk.number for chunk in stored}

    services.set_nsfw(work.pk, mode=PRIVATE, now=NOW, nsfw=True)
    assert not chunks(work.pk)
    assert not word_rows()
