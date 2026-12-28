"""Stages (`WorkArc`) over HTTP (docs/modules/work-parts.md → Services, reads, API)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from django.test import Client

from apps.fiction.tests.factories import T0, make_fiction
from apps.film.tests.factories import make_film
from apps.finance.tests.factories import make_wallet
from apps.people.tests.factories import make_person
from apps.vault import services
from apps.vault.models import SyncChange, WorkArc
from apps.vault.selectors import NotFoundError
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import RangeEnd
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
ARC_FIELDS = {"id", "name", "first", "last", "range_text", "summary"}


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    return getattr(client, method)(
        path, data=json.dumps(body if body is not None else {}), content_type="application/json"
    )


def test_story_and_film_arcs_crud_shapes_and_order(client_public: Client) -> None:
    story = make_fiction("Kiếm Mộng Giang Hồ")

    # Add with no volume (group null) and decimal number.
    first_arc = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/arcs",
        {
            "name": "Đại hội tông môn",
            "first": {"group": None, "number": 40},
            "last": {"group": None, "number": 62.5},
            "summary": "Nhân vật chính thắng trận.",
        },
    )
    assert first_arc.status_code == 201
    body = first_arc.json()
    assert set(body) == ARC_FIELDS
    assert body["name"] == "Đại hội tông môn"
    assert body["first"] == {"group": None, "number": 40}
    assert body["last"] == {"group": None, "number": 62.5}
    assert body["range_text"] == "chương 40 → 62.5"
    assert body["summary"] == "Nhân vật chính thắng trận."

    # Whole volume (number null) and rangeless (both null).
    whole_vol = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/arcs",
        {"name": "Quyển ba", "first": {"group": 3, "number": None}, "last": {"group": 4}},
    )
    assert whole_vol.status_code == 201
    assert whole_vol.json()["first"] == {"group": 3, "number": None}
    assert whole_vol.json()["last"] == {"group": 4, "number": None}
    assert whole_vol.json()["range_text"] == "quyển 3 → 4"

    no_range = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/arcs",
        {"name": "Ngoại cảnh", "summary": "Chưa rõ chương."},
    )
    assert no_range.status_code == 201
    assert no_range.json()["first"] is None
    assert no_range.json()["last"] is None
    assert no_range.json()["range_text"] == ""

    listed = client_public.get(f"/api/entries/{story.pk}/arcs")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [
        body["id"],
        whole_vol.json()["id"],
        no_range.json()["id"],
    ]

    # PATCH updates one end or clears range.
    patched = send(
        client_public,
        "patch",
        f"/api/arcs/{body['id']}",
        {"first": {"group": 3, "number": 2}, "last": {"group": 3, "number": 8}},
    )
    assert patched.status_code == 200
    assert patched.json()["range_text"] == "quyển 3, chương 2 → 8"

    cleared = send(
        client_public,
        "patch",
        f"/api/arcs/{body['id']}",
        {"first": None, "last": None},
    )
    assert cleared.status_code == 200
    assert (cleared.json()["first"], cleared.json()["last"], cleared.json()["range_text"]) == (
        None,
        None,
        "",
    )

    # DELETE removes for good.
    deleted = client_public.delete(f"/api/arcs/{body['id']}")
    assert deleted.status_code == 204
    assert not WorkArc.objects.filter(pk=body["id"]).exists()

    # Film stage uses mùa / tập.
    film = make_film("Phim nhiều mùa")
    film_arc = send(
        client_public,
        "post",
        f"/api/entries/{film.pk}/arcs",
        {
            "name": "Trận cuối mùa 1",
            "first": {"group": 1, "number": 4},
            "last": {"group": 1, "number": 9},
        },
    )
    assert film_arc.status_code == 201
    assert film_arc.json()["range_text"] == "mùa 1, tập 4 → 9"


def test_arcs_api_refuses_wrong_types_with_422_and_bad_values_with_400(
    client_public: Client,
) -> None:
    story = make_fiction("Truyện kiểm lỗi")
    film = make_film("Phim kiểm lỗi")
    arc = services.add_arc(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        name="Giai đoạn gốc",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("10")),
    )

    # Wrong types & unknown keys -> 422.
    bad_types: tuple[dict[str, Any], ...] = (
        {"name": 123},
        {"name": None},
        {"name": "A", "summary": None},
        {"name": "A", "extra_key": 1},
        {"name": "A", "first": {"group": "1", "number": 1}, "last": {"group": 1, "number": 2}},
        {"name": "A", "first": {"group": True, "number": 1}, "last": {"group": 1, "number": 2}},
        {"name": "A", "first": {"group": 1, "number": "abc"}, "last": {"group": 1, "number": 2}},
        {"name": "A", "first": {"group": 1, "number": True}, "last": {"group": 1, "number": 2}},
    )
    for payload in bad_types:
        assert (
            send(client_public, "post", f"/api/entries/{story.pk}/arcs", payload).status_code == 422
        )

    # Refused values -> 400.
    bad_values: tuple[dict[str, Any], ...] = (
        {"name": "!!!"},
        {"name": "a" * 201},
        {"name": "Giai đoạn gốc"},  # duplicate
        {
            "name": "A",
            "first": {"group": None, "number": None},
            "last": {"group": None, "number": None},
        },
        {"name": "A", "first": {"group": 0, "number": 1}, "last": {"group": 0, "number": 2}},
        {"name": "A", "first": {"group": 501, "number": 1}, "last": {"group": 501, "number": 2}},
        {"name": "A", "first": {"group": None, "number": 1}},
        {"name": "A", "first": {"group": 1, "number": None}, "last": {"group": 1, "number": 2}},
        {"name": "A", "first": {"group": None, "number": 10}, "last": {"group": None, "number": 5}},
    )
    for payload in bad_values:
        resp = send(client_public, "post", f"/api/entries/{story.pk}/arcs", payload)
        assert resp.status_code == 400, (payload, resp.status_code, resp.content)

    # Film-specific refused values -> 400 with film range message.
    bad_film_values: tuple[dict[str, Any], ...] = (
        {"name": "A", "first": {"group": None, "number": 4}, "last": {"group": None, "number": 9}},
        {"name": "A", "first": {"group": 1, "number": 0}, "last": {"group": 1, "number": 9}},
        {"name": "A", "first": {"group": 1, "number": 1.5}, "last": {"group": 1, "number": 9}},
        {"name": "A", "first": {"group": 1, "number": 1}, "last": {"group": 1, "number": 32768}},
    )
    for payload in bad_film_values:
        resp = send(client_public, "post", f"/api/entries/{film.pk}/arcs", payload)
        assert resp.status_code == 400
        assert "Mùa 1 tập 4" in resp.json()["detail"]

    # PATCH null name / null summary / clearing only one end -> 400.
    bad_patches: tuple[dict[str, Any], ...] = ({"name": None}, {"summary": None}, {"first": None})
    for payload in bad_patches:
        resp = send(client_public, "patch", f"/api/arcs/{arc.pk}", payload)
        assert resp.status_code == 400


def test_hidden_trashed_non_work_and_missing_answer_404_alike(client_public: Client) -> None:
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    hidden_arc = services.add_arc(
        hidden.pk, mode=PrivacyMode.PRIVATE, name="Giai đoạn ẩn CANARY-PRIVATE"
    )
    trashed = make_film("Phim rác")
    trashed_arc = services.add_arc(trashed.pk, mode=PrivacyMode.PRIVATE, name="Giai đoạn rác")
    services.trash_entry(trashed.pk, mode=PrivacyMode.PRIVATE, now=T0)
    wallet = make_wallet()
    person = make_person()

    expected = {"detail": NotFoundError.public_message}
    for entry_id in (hidden.pk, trashed.pk, wallet.pk, person.pk, new_id()):
        r_get = client_public.get(f"/api/entries/{entry_id}/arcs")
        assert (r_get.status_code, r_get.json()) == (404, expected)
        r_post = send(client_public, "post", f"/api/entries/{entry_id}/arcs", {"name": "Thử"})
        assert (r_post.status_code, r_post.json()) == (404, expected)

    for arc_id in (hidden_arc.pk, trashed_arc.pk, new_id()):
        r_patch = send(client_public, "patch", f"/api/arcs/{arc_id}", {"summary": "Đổi"})
        assert (r_patch.status_code, r_patch.json()) == (404, expected)
        r_del = client_public.delete(f"/api/arcs/{arc_id}")
        assert (r_del.status_code, r_del.json()) == (404, expected)

    # Under /api/nsfw/ with PIN unlocked, hidden story's stages work.
    unlock(client_public)
    listed = client_public.get(f"/api/nsfw/entries/{hidden.pk}/arcs")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [str(hidden_arc.pk)]


def test_patch_only_last_keeps_first_and_refuses_reversed_order(client_public: Client) -> None:
    story = make_fiction("Truyện sửa một đầu")
    arc = services.add_arc(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        name="Chặng hai",
        first=RangeEnd(2, Decimal("5")),
        last=RangeEnd(2, Decimal("10")),
    )

    updated = send(
        client_public,
        "patch",
        f"/api/arcs/{arc.pk}",
        {"last": {"group": 2, "number": 15}},
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["first"] == {"group": 2, "number": 5}
    assert body["last"] == {"group": 2, "number": 15}
    assert body["range_text"] == "quyển 2, chương 5 → 15"

    arc.refresh_from_db()
    rev_before = arc.rev
    outbox_before = SyncChange.objects.filter(entity="vault.workarc", entity_id=arc.pk).count()

    reversed_resp = send(
        client_public,
        "patch",
        f"/api/arcs/{arc.pk}",
        {"last": {"group": 2, "number": 4}},
    )
    assert reversed_resp.status_code == 400
    arc.refresh_from_db()
    assert (arc.first_group, arc.first, arc.last_group, arc.last, arc.rev) == (
        2,
        Decimal("5"),
        2,
        Decimal("15"),
        rev_before,
    )
    assert (
        SyncChange.objects.filter(entity="vault.workarc", entity_id=arc.pk).count() == outbox_before
    )
