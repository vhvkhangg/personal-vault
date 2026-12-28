"""Chapters and progress over HTTP (docs/modules/work-parts.md → API)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from django.test import Client

from apps.fiction import services
from apps.fiction.models import Chapter, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.selectors import NotFoundError
from apps.vault.services import NewName
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind
from tests.helpers import make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    if body is None:
        return getattr(client, method)(path)
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_story_volumes_progress_and_next_chapter_routes(client_public: Client) -> None:
    created = send(
        client_public,
        "post",
        "/api/fiction",
        {
            "names": [{"text": "Kiếm Mộng Giang Hồ", "language": "vi"}],
            "format": "text",
            "volume_chapters": [12, 10, 15],
            "progress": {"volume": 1, "kind": "chapter", "number": 12},
        },
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["chapter_count"] == 37
    assert body["volume_chapters"] == [12, 10, 15]
    assert body["progress"] == {"volume": 1, "kind": "chapter", "number": 12}
    assert body["progress_text"] == "Quyển 1, chương 12"
    assert type(body["progress"]["number"]) is int

    story_id = body["id"]
    moved = send(client_public, "post", f"/api/fiction/{story_id}/next-chapter")
    assert moved.status_code == 200
    assert moved.json()["progress"] == {"volume": 2, "kind": "chapter", "number": 1}
    assert moved.json()["progress_text"] == "Quyển 2, chương 1"

    # Jump to last chapter, then next-chapter is refused (400).
    last = send(
        client_public,
        "patch",
        f"/api/fiction/{story_id}",
        {"progress": {"volume": 3, "kind": "chapter", "number": 15}},
    )
    assert last.status_code == 200
    at_end = send(client_public, "post", f"/api/fiction/{story_id}/next-chapter")
    assert at_end.status_code == 400
    assert at_end.json() == {"detail": services.AtLastChapter.public_message}

    # Clear progress with null.
    cleared = send(client_public, "patch", f"/api/fiction/{story_id}", {"progress": None})
    assert cleared.status_code == 200
    assert cleared.json()["progress"] is None
    assert cleared.json()["progress_text"] == ""


@pytest.mark.django_db
def test_chapter_routes_json_numbers_ordering_and_crud(client_public: Client) -> None:
    story = make_fiction("Truyện API")
    added = send(
        client_public,
        "post",
        f"/api/fiction/{story.pk}/chapters",
        {
            "number": 15.5,
            "title": "Nửa chương",
            "note": "Đoạn hay",
            "summary": "Tóm tắt",
        },
    )
    assert added.status_code == 201, added.content
    chapter = added.json()
    assert chapter["volume"] is None
    assert chapter["kind"] == "chapter"
    assert chapter["number"] == 15.5
    assert type(chapter["number"]) is float
    assert chapter["marked"] is True
    assert chapter["title"] == "Nửa chương"
    assert chapter["note"] == "Đoạn hay"
    assert chapter["summary"] == "Tóm tắt"

    extra = send(
        client_public,
        "post",
        f"/api/fiction/{story.pk}/chapters",
        {"kind": "extra", "number": 1},
    )
    assert extra.status_code == 201
    assert extra.json()["number"] == 1
    assert type(extra.json()["number"]) is int

    listed = client_public.get(f"/api/fiction/{story.pk}/chapters")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [chapter["id"], extra.json()["id"]]

    patched = send(
        client_public,
        "patch",
        f"/api/chapters/{chapter['id']}",
        {"volume": 2, "number": 3, "note": "", "marked": False},
    )
    assert patched.status_code == 200
    assert patched.json()["volume"] == 2
    assert patched.json()["number"] == 3
    assert type(patched.json()["number"]) is int
    assert patched.json()["marked"] is False

    deleted = client_public.delete(f"/api/chapters/{chapter['id']}")
    assert deleted.status_code == 204
    assert not Chapter.objects.filter(pk=chapter["id"]).exists()


@pytest.mark.django_db
def test_wrong_types_give_422_and_refused_values_give_400_never_500(
    client_public: Client,
) -> None:
    story = make_fiction("Truyện kiểm tra")
    ch = services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("1"), note="Hay")

    # Wrong types -> 422
    for body in (
        {"number": "12"},
        {"number": True},
        {"number": 2, "volume": "1"},
        {"number": 2, "volume": True},
        {"number": 2, "volume": 1.5},
        {"number": 2, "marked": "yes"},
        {"number": 2, "marked": 1},
        {"number": 2, "marked": None},
        {"number": 2, "title": None},
        {"number": 2, "note": None},
        {"number": 2, "summary": None},
        {"number": 2, "kind": None},
        {"number": None},
        {"number": 2, "extra_key": 1},
    ):
        res = send(client_public, "post", f"/api/fiction/{story.pk}/chapters", body)
        assert res.status_code == 422, (body, res.status_code, res.content)

    # Refused values -> 400
    for body in (
        {"number": -1},
        {"number": 100000},
        {"number": 1.234},
        {"number": 2, "volume": 0},
        {"number": 2, "volume": 501},
        {"number": 2, "title": "x" * 201},
        {"number": 2, "marked": False, "note": "Có ghi chú"},
        {"number": 1},  # duplicate
    ):
        res = send(client_public, "post", f"/api/fiction/{story.pk}/chapters", body)
        assert res.status_code == 400, (body, res.status_code, res.content)

    # Patch nulls refused -> 400; wrong types -> 422
    for field in ("kind", "number", "title", "marked", "note", "summary"):
        res = send(client_public, "patch", f"/api/chapters/{ch.pk}", {field: None})
        assert res.status_code == 400, (field, res.status_code, res.content)
    for body in ({"number": "2"}, {"number": True}, {"volume": "2"}, {"marked": "no"}):
        res = send(client_public, "patch", f"/api/chapters/{ch.pk}", body)
        assert res.status_code == 422, (body, res.status_code)

    # Story wrong types -> 422, refused values -> 400
    bad_story_types: tuple[dict[str, Any], ...] = (
        {"progress": "Chương 1"},
        {"progress": {"number": "1"}},
        {"chapter_count": "10"},
        {"chapter_count": True},
        {"volume_chapters": "12, 10"},
        {"volume_chapters": [True]},
    )
    for story_body in bad_story_types:
        res = send(client_public, "patch", f"/api/fiction/{story.pk}", story_body)
        assert res.status_code == 422, (story_body, res.status_code)
    bad_story_values: tuple[dict[str, Any], ...] = (
        {"chapter_count": 20001},
        {"chapter_count": -1},
        {"volume_chapters": [-1]},
        {"volume_chapters": None},
        {"progress": {"volume": 0, "kind": "chapter", "number": 1}},
        {"progress": {"volume": None, "kind": "chapter", "number": 1.234}},
    )
    for story_body in bad_story_values:
        res = send(client_public, "patch", f"/api/fiction/{story.pk}", story_body)
        assert res.status_code == 400, (story_body, res.status_code, res.content)


@pytest.mark.django_db
def test_chapters_of_nsfw_trashed_and_missing_stories_answer_404_alike(
    client_public: Client,
) -> None:
    nsfw_story = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    nsfw_chapter = services.add_chapter(
        nsfw_story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="CANARY-PRIVATE chương",
        note="CANARY-PRIVATE ghi chú",
    )
    trashed_story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Trong thùng rác", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=5,
        progress=Place(0, PlaceKind.CHAPTER, Decimal("1")),
    )
    trashed_chapter = services.add_chapter(trashed_story.pk, mode=PRIVATE, number=Decimal("1"))
    vault.trash_entry(trashed_story.pk, mode=PRIVATE, now=T0)
    missing_id = new_id()

    for sid in (nsfw_story.pk, trashed_story.pk, missing_id):
        for res in (
            client_public.get(f"/api/fiction/{sid}/chapters"),
            send(client_public, "post", f"/api/fiction/{sid}/chapters", {"number": 2}),
            send(client_public, "post", f"/api/fiction/{sid}/next-chapter"),
        ):
            assert res.status_code == 404
            assert res.json() == {"detail": NotFoundError.public_message}

    for cid in (nsfw_chapter.pk, trashed_chapter.pk, missing_id):
        for res in (
            send(client_public, "patch", f"/api/chapters/{cid}", {"title": "Đổi"}),
            client_public.delete(f"/api/chapters/{cid}"),
        ):
            assert res.status_code == 404
            assert res.json() == {"detail": NotFoundError.public_message}

    # With the PIN on /api/nsfw/..., the NSFW story's chapters work.
    unlock(client_public)
    listed = client_public.get(f"/api/nsfw/fiction/{nsfw_story.pk}/chapters")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [str(nsfw_chapter.pk)]
    assert Chapter.objects.filter(pk=nsfw_chapter.pk).exists()
    assert Chapter.objects.filter(pk=trashed_chapter.pk).exists()


@pytest.mark.django_db
def test_chapter_api_collapses_title_whitespace_and_normalises_line_endings(
    client_public: Client,
) -> None:
    story = make_fiction("Truyện API chuẩn hóa")
    added = send(
        client_public,
        "post",
        f"/api/fiction/{story.pk}/chapters",
        {
            "number": 1,
            "title": "  Một\nHai\t\tBa   Bốn  ",
            "note": "a\r\nb\rc",
            "summary": "x\r\ny\rz",
        },
    )
    assert added.status_code == 201
    assert (added.json()["title"], added.json()["note"], added.json()["summary"]) == (
        "Một Hai Ba Bốn",
        "a\nb\nc",
        "x\ny\nz",
    )

    chapter_id = added.json()["id"]
    patched = send(
        client_public,
        "patch",
        f"/api/chapters/{chapter_id}",
        {"title": ("a" * 198) + "   \n\t  b"},
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == ("a" * 198) + " b"

    too_long = send(
        client_public,
        "patch",
        f"/api/chapters/{chapter_id}",
        {"title": ("a" * 199) + "   \n\t  b"},
    )
    assert too_long.status_code == 400
