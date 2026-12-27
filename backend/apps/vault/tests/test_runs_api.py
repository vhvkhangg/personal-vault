"""Reading runs over HTTP (docs/modules/vault.md → Reading runs)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.test import Client

from apps.fiction.tests.factories import T0, make_fiction
from apps.film.tests.factories import make_film
from apps.knowledge.tests.factories import make_note
from apps.vault import services
from apps.vault.models import RunStatus, SyncChange, WorkRun
from apps.vault.selectors import NotFoundError
from apps.vault.services import (
    InvalidRun,
    InvalidRunDate,
    NotAStory,
    OpenRunHasEnd,
    RunData,
    RunDatesReversed,
    SecondOpenRun,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    return getattr(client, method)(
        path, data=json.dumps(body if body is not None else {}), content_type="application/json"
    )


def test_runs_crud_list_order_and_patch_semantics(client_public: Client) -> None:
    story = make_fiction("Truyện API")
    added = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/runs",
        {"status": "done", "started_on": "05/2019", "ended_on": "06/2019", "note": "Lần đầu"},
    )
    assert added.status_code == 201
    run = added.json()
    assert set(run) == {"id", "status", "started_on", "ended_on", "note"}
    assert (run["status"], run["started_on"], run["ended_on"], run["note"]) == (
        "done",
        "2019-05",
        "2019-06",
        "Lần đầu",
    )

    # PATCH of the note alone keeps the dates.
    patched = send(client_public, "patch", f"/api/runs/{run['id']}", {"note": "Sửa ghi chú"})
    assert patched.status_code == 200
    assert (
        patched.json()["started_on"],
        patched.json()["ended_on"],
        patched.json()["note"],
    ) == ("2019-05", "2019-06", "Sửa ghi chú")

    # null empties a date.
    cleared = send(client_public, "patch", f"/api/runs/{run['id']}", {"started_on": None})
    assert cleared.status_code == 200
    assert (cleared.json()["started_on"], cleared.json()["ended_on"]) == ("", "2019-06")

    # Add a bare run (undated, sorts before the dated one) and list them in order.
    second = send(client_public, "post", f"/api/entries/{story.pk}/runs", {"status": "dropped"})
    assert second.status_code == 201
    listed = client_public.get(f"/api/entries/{story.pk}/runs")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [second.json()["id"], run["id"]]

    # Delete removes it.
    deleted = client_public.delete(f"/api/runs/{run['id']}")
    assert deleted.status_code == 204
    assert [row["id"] for row in client_public.get(f"/api/entries/{story.pk}/runs").json()] == [
        second.json()["id"]
    ]


def test_runs_api_refuses_business_errors_with_400(client_public: Client) -> None:
    story = make_fiction("Truyện API lỗi")
    film = make_film("Phim API")
    note = make_note("Ghi chú API")

    outbox_before = SyncChange.objects.count()
    film_rev = film.rev
    for target in (film, note):
        not_story = send(
            client_public, "post", f"/api/entries/{target.pk}/runs", {"status": "done"}
        )
        assert (not_story.status_code, not_story.json()) == (
            400,
            {"detail": NotAStory.public_message},
        )
    film.refresh_from_db()
    assert not WorkRun.objects.exists()
    assert (film.rev, SyncChange.objects.count()) == (film_rev, outbox_before)

    bad_date = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/runs",
        {"status": "done", "started_on": "31/02/2019"},
    )
    assert (bad_date.status_code, bad_date.json()) == (
        400,
        {"detail": InvalidRunDate.public_message},
    )

    reversed_dates = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/runs",
        {"status": "done", "started_on": "2021", "ended_on": "2020"},
    )
    assert (reversed_dates.status_code, reversed_dates.json()) == (
        400,
        {"detail": RunDatesReversed.public_message},
    )

    open_with_end = send(
        client_public,
        "post",
        f"/api/entries/{story.pk}/runs",
        {"status": "in_progress", "ended_on": "2024"},
    )
    assert (open_with_end.status_code, open_with_end.json()) == (
        400,
        {"detail": OpenRunHasEnd.public_message},
    )

    first_open = send(
        client_public, "post", f"/api/entries/{story.pk}/runs", {"status": "in_progress"}
    )
    assert first_open.status_code == 201
    second_open = send(
        client_public, "post", f"/api/entries/{story.pk}/runs", {"status": "in_progress"}
    )
    assert (second_open.status_code, second_open.json()) == (
        400,
        {"detail": SecondOpenRun.public_message},
    )

    null_status = send(
        client_public, "patch", f"/api/runs/{first_open.json()['id']}", {"status": None}
    )
    assert (null_status.status_code, null_status.json()) == (
        400,
        {"detail": InvalidRun.public_message},
    )
    patch_end = send(
        client_public, "patch", f"/api/runs/{first_open.json()['id']}", {"ended_on": "2024"}
    )
    assert (patch_end.status_code, patch_end.json()) == (
        400,
        {"detail": OpenRunHasEnd.public_message},
    )


def test_runs_api_refuses_bad_shapes_with_422(client_public: Client) -> None:
    story = make_fiction("Truyện 422")
    run = services.add_run(story.pk, mode=PrivacyMode.PRIVATE, now=T0, run=RunData(RunStatus.DONE))

    for body in (
        {"status": "done", "started_on": 2019},
        {"status": "done", "unknown": "x"},
        {"started_on": "2019"},
    ):
        assert send(client_public, "post", f"/api/entries/{story.pk}/runs", body).status_code == 422

    patch_bodies: tuple[dict[str, Any], ...] = (
        {"ended_on": 2020},
        {"unknown": "x"},
    )
    for patch_body in patch_bodies:
        assert send(client_public, "patch", f"/api/runs/{run.pk}", patch_body).status_code == 422

    assert client_public.get("/api/entries/not-a-uuid/runs").status_code == 422
    assert client_public.delete("/api/runs/not-a-uuid").status_code == 422


def test_runs_api_returns_404_for_hidden_trashed_and_missing(client_public: Client) -> None:
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    hidden_run = services.add_run(
        hidden.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, note="CANARY-PRIVATE"),
    )
    trashed = make_fiction("Truyện thùng rác")
    trashed_run = services.add_run(
        trashed.pk, mode=PrivacyMode.PRIVATE, now=T0, run=RunData(RunStatus.DONE)
    )
    services.trash_entry(trashed.pk, mode=PrivacyMode.PRIVATE, now=T0)

    expected = (404, {"detail": NotFoundError.public_message})
    for entry_id, run_id in (
        (hidden.pk, hidden_run.pk),
        (trashed.pk, trashed_run.pk),
        (new_id(), new_id()),
    ):
        answers = [
            client_public.get(f"/api/entries/{entry_id}/runs"),
            send(client_public, "post", f"/api/entries/{entry_id}/runs", {"status": "done"}),
            send(client_public, "patch", f"/api/runs/{run_id}", {"note": "x"}),
            client_public.delete(f"/api/runs/{run_id}"),
        ]
        assert [(a.status_code, a.json()) for a in answers] == [expected] * 4
    assert WorkRun.objects.filter(pk=hidden_run.pk).exists()

    # With the PIN in the NSFW section, the hidden work's runs work normally.
    unlock(client_public)
    listed = client_public.get(f"/api/nsfw/entries/{hidden.pk}/runs")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [str(hidden_run.pk)]
