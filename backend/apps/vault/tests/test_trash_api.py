"""Trash over HTTP (docs/modules/vault.md → Slice 6 → Reads and API)."""

from datetime import UTC, datetime

import pytest
from django.test import Client

from apps.vault import services
from apps.vault.models import Entry
from apps.vault.tests.factories import PRIVATE_KIND, make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


@pytest.mark.django_db
def test_trash_restore_and_list(client_public: Client) -> None:
    entry = make_entry()
    moved = client_public.post(f"/api/entries/{entry.pk}/trash")
    assert moved.status_code == 200
    assert moved.json()["deleted_at"] is not None
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 404
    listed = client_public.get("/api/trash").json()
    assert listed["count"] == 1
    assert listed["items"][0]["id"] == str(entry.pk)
    restored = client_public.post(f"/api/trash/{entry.pk}/restore")
    assert restored.status_code == 200
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 200


@pytest.mark.django_db
def test_purge_and_empty_answer_204(client_public: Client) -> None:
    first, second = make_entry(), make_entry()
    for entry in (first, second):
        client_public.post(f"/api/entries/{entry.pk}/trash")
    assert client_public.delete(f"/api/trash/{first.pk}").status_code == 204
    assert not Entry.objects.filter(pk=first.pk).exists()
    emptied = client_public.post("/api/trash/empty")
    assert emptied.status_code == 204
    assert emptied.content == b""  # no count: PUBLIC mode learns nothing about the rest
    assert not Entry.objects.filter(pk=second.pk).exists()


@pytest.mark.django_db
def test_hidden_entries_answer_like_missing_ones(client_public: Client) -> None:
    live_hidden = make_entry(kind=PRIVATE_KIND)
    trashed_hidden = make_entry(kind=PRIVATE_KIND)
    services.trash_entry(trashed_hidden.pk, mode=PrivacyMode.PRIVATE, now=T0)
    missing = new_id()
    for path, method, hidden in (
        ("/api/entries/{}/trash", "post", live_hidden),
        ("/api/trash/{}/restore", "post", trashed_hidden),
        ("/api/trash/{}", "delete", trashed_hidden),
    ):
        send = getattr(client_public, method)
        hidden_answer = send(path.format(hidden.pk))
        missing_answer = send(path.format(missing))
        assert hidden_answer.status_code == missing_answer.status_code == 404, path
        assert hidden_answer.json() == missing_answer.json(), path
    assert Entry.objects.filter(pk=trashed_hidden.pk, deleted_at__isnull=False).exists()
