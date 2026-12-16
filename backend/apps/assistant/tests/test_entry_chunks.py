from itertools import product
from typing import cast
from unicodedata import normalize
from uuid import UUID

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.assistant.models import Chunk
from apps.assistant.selectors import index_counts, visible_chunks
from apps.assistant.tests.entries import FILM, KINDS, NOW, PLACE, PRIVATE, STORY, entry, received
from apps.fiction.services import update_fiction
from apps.film.services import add_episodes, update_episode, update_film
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
    Tag,
)
from apps.vault.selectors import visible
from apps.vault.sensitivity import effective_sensitivity
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db
PUBLIC = PrivacyMode.PUBLIC


def chunks(pk: UUID) -> list[Chunk]:
    return list(Chunk.objects.filter(page_id=pk).order_by("order"))


def word_rows(table: str) -> set[int]:
    sql = {
        "all": "SELECT rowid FROM assistant_words_all",
        "public": "SELECT rowid FROM assistant_words_public",
    }
    with connection.cursor() as cursor:
        cursor.execute(sql[table])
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
            "progress": "quarantinedtoken",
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
    [episode] = add_episodes(film.pk, mode=PRIVATE, now=NOW, season=1, first=1, last=1)
    update_episode(episode.pk, mode=PRIVATE, now=NOW, changes={"title": "Episode label"})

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
        "Địa chỉ: 12 Trần Phú, Phường Xuân Hương - Đà Lạt, Tỉnh Lâm Đồng",
        "Quốc gia: Việt Nam",
    ]
    japan = Country.objects.get(code="JP")
    abroad = entry(PLACE, "Cloud Cafe International")
    update_place(abroad.pk, mode=PRIVATE, now=NOW, changes={"country": japan.pk})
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
    services.delete_tag(tag.pk, mode=PRIVATE, now=NOW)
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
    ("kind", "nsfw", "override", "trashed"),
    list(product(KINDS, (False, True), (None, *Sensitivity), (False, True))),
)
def test_entry_chunks_follow_vault_visibility(
    kind: str,
    nsfw: bool,
    override: Sensitivity | None,
    trashed: bool,
) -> None:
    title = "CANARY-PRIVATE sample" if nsfw or override == Sensitivity.PRIVATE else "Public sample"
    row = entry(kind, title, nsfw=nsfw, override=override)
    if trashed:
        services.trash_entry(row.pk, mode=PRIVATE, now=NOW)
    row.refresh_from_db()
    stored = chunks(row.pk)
    sensitivity = effective_sensitivity(row)
    assert bool(stored) is not trashed
    assert all(part.sensitivity == sensitivity for part in stored)
    numbers = {part.number for part in stored}
    assert word_rows("all") == numbers
    assert word_rows("public") == (numbers if sensitivity == Sensitivity.PUBLIC else set())
    for raw_mode in (PUBLIC, PRIVATE, None, "PRIVATE"):
        mode = cast(PrivacyMode, raw_mode)
        assert (
            visible_chunks(mode=mode).filter(page_id=row.pk).exists()
            == visible(
                Entry.objects.filter(pk=row.pk),
                mode=mode,
            ).exists()
        )


@pytest.mark.parametrize(
    "method",
    ["nsfw", "override", "received", "apply", "pending", "chosen", "chosen_override", "hide"],
)
def test_hide_paths_remove_public_words_immediately(method: str) -> None:
    row = entry(STORY, "CANARY-PRIVATE Sample", review="Hidden review")
    assert word_rows("public")
    assert index_counts(mode=PUBLIC).entries == 1
    if method in {"nsfw", "override"}:
        services.set_sensitivity(
            row.pk,
            mode=PRIVATE,
            now=NOW,
            nsfw=method == "nsfw",
            override=Sensitivity.PRIVATE if method == "override" else None,
        )
    elif method == "received":
        replica.write_received(received(row, override=Sensitivity.PRIVATE))
    elif method == "apply":
        assert replica.apply_hide(row.pk, nsfw=False)
    elif method == "pending":
        replica.stamp_pending_hide(row.pk, nsfw=True)
    elif method in {"chosen", "chosen_override"}:
        incoming = received(row)
        replica.stamp_pending_hide(row.pk, nsfw=method == "chosen")
        replica.write_chosen(incoming, rev=new_id())
    else:
        replica.hide_entry(ENTRY_ENTITY, row.pk)
    assert not word_rows("public")
    assert len(word_rows("all")) == len(chunks(row.pk)) == 2
    assert not visible_chunks(mode=PUBLIC).filter(page_id=row.pk).exists()
    assert index_counts(mode=PUBLIC).entries == 0
    assert index_counts(mode=PRIVATE).entries == 1


def test_trash_and_restore_move_chunks_and_both_fts_tables() -> None:
    row = entry(FILM, "Cloud film", review="Before")
    assert len(word_rows("public")) == len(word_rows("all")) == 2
    services.trash_entry(row.pk, mode=PRIVATE, now=NOW)
    assert not chunks(row.pk)
    assert not word_rows("public")
    assert not word_rows("all")
    services.restore_entry(row.pk, mode=PRIVATE, now=NOW)
    assert len(word_rows("public")) == len(word_rows("all")) == len(chunks(row.pk)) == 2


def test_entry_visibility_checks_current_entry_and_stored_sensitivity() -> None:
    hidden = entry(STORY, "CANARY-PRIVATE sample", nsfw=True)
    public = entry(PLACE, "Public sample")
    Chunk.objects.filter(page_id=hidden.pk).update(sensitivity=Sensitivity.PUBLIC)
    Chunk.objects.filter(page_id=public.pk).update(sensitivity=Sensitivity.PRIVATE)

    assert not visible_chunks(mode=PUBLIC).exists()
    assert set(visible_chunks(mode=PRIVATE).values_list("page_id", flat=True)) == {
        hidden.pk,
        public.pk,
    }


@pytest.mark.parametrize("method", ["purge", "empty", "received", "raw"])
def test_purge_removes_chunks_and_both_fts_rows(method: str) -> None:
    row = entry(PLACE, "Cloud Café", review="First")
    numbers = word_rows("public")
    assert numbers == word_rows("all")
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
    assert not (numbers & (word_rows("public") | word_rows("all")))
