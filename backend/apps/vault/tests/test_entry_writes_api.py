"""Writes on an entry's shared parts over HTTP: names, tags, rating, favourite."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.people.models import PersonRole
from apps.people.tests.factories import make_person
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault_services
from apps.vault.models import EntryName, Tag
from apps.vault.selectors import EntryNotFound, NotFoundError
from apps.vault.services import PrivateRecordNeedsPrivateMode
from apps.vault.tests.factories import CONDITIONAL_KIND, PRIVATE_KIND, make_entry
from apps.vault.tests.search_helpers import named
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    return getattr(client, method)(
        path, data=json.dumps(body or {}), content_type="application/json"
    )


@pytest.mark.django_db
def test_names_can_be_added_made_primary_and_removed(client_public: Client) -> None:
    entry = named("Tên chính")
    added = send(
        client_public,
        "post",
        f"/api/entries/{entry.pk}/names",
        {"text": "Bí danh", "language": "vi"},
    )
    assert added.status_code == 201
    alias_id = added.json()["id"]
    assert (
        send(client_public, "post", f"/api/names/{alias_id}/primary").json()["is_primary"] is True
    )
    assert client_public.delete(f"/api/names/{alias_id}").status_code == 204
    assert list(EntryName.objects.filter(entry=entry).values_list("text", flat=True)) == [
        "Tên chính"
    ]


@pytest.mark.django_db
def test_a_tag_can_be_put_on_and_taken_off(client_public: Client) -> None:
    entry = make_entry()
    unlock(client_public)  # PUBLIC mode may only use tags some visible entry has already
    he = Tag.objects.get(name="HE")
    assert client_public.put(f"/api/entries/{entry.pk}/tags/{he.pk}").status_code == 204
    assert [t["name"] for t in client_public.get(f"/api/entries/{entry.pk}/tags").json()] == ["HE"]
    assert client_public.delete(f"/api/entries/{entry.pk}/tags/{he.pk}").status_code == 204
    assert client_public.get(f"/api/entries/{entry.pk}/tags").json() == []


@pytest.mark.django_db
def test_rating_and_favourite(client_public: Client) -> None:
    entry = make_entry()
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": 8}).json()[
            "rating"
        ]
        == 8
    )
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": None}).json()[
            "rating"
        ]
        is None
    )
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": 11}).status_code
        == 422
    )
    assert send(
        client_public, "put", f"/api/entries/{entry.pk}/favorite", {"favorite": True}
    ).json()["favorite"]


@pytest.mark.django_db
def test_hidden_entries_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    he = Tag.objects.get(name="HE")
    for entry_id in (hidden.pk, new_id()):
        answers = [
            send(
                client_public,
                "post",
                f"/api/entries/{entry_id}/names",
                {"text": "X", "language": "vi"},
            ),
            client_public.put(f"/api/entries/{entry_id}/tags/{he.pk}"),
            send(client_public, "put", f"/api/entries/{entry_id}/rating", {"rating": 5}),
            send(client_public, "put", f"/api/entries/{entry_id}/favorite", {"favorite": True}),
        ]
        assert [(a.status_code, a.json()) for a in answers] == [
            (404, {"detail": NotFoundError.public_message})
        ] * 4
    assert not EntryName.objects.filter(entry=hidden).exists()


@pytest.mark.django_db
def test_public_mode_can_hide_an_entry_and_learns_nothing(client_public: Client) -> None:
    entry = make_entry()
    hidden = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": True})
    assert (hidden.status_code, hidden.content) == (204, b"")
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 404  # gone from PUBLIC
    again = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": False})
    assert again.status_code == 404  # PUBLIC mode cannot reach it any more, like a missing id
    unlock(client_public)
    shown = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": False})
    assert shown.status_code == 204
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 200


@pytest.mark.django_db
def test_public_mode_can_only_hide_never_show_or_pin(client_public: Client) -> None:
    entry = make_entry()
    pin = send(
        client_public,
        "put",
        f"/api/entries/{entry.pk}/sensitivity",
        {"nsfw": False, "override": "PUBLIC"},
    )
    assert pin.status_code == 400  # pinning PUBLIC needs PRIVATE mode
    entry.refresh_from_db()
    assert entry.sensitivity_override is None
    sneaky = send(
        client_public,
        "put",
        f"/api/entries/{entry.pk}/sensitivity",
        {"nsfw": True, "override": "PUBLIC"},
    )
    assert sneaky.status_code == 400  # hiding may not carry a PUBLIC pin along
    entry.refresh_from_db()
    assert (entry.nsfw, entry.sensitivity_override) == (False, None)
    same = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": False})
    assert same.status_code == 204  # nothing changes: allowed, and nothing is written
    entry_after = type(entry).objects.get(pk=entry.pk)
    assert entry_after.rev == entry.rev


@pytest.mark.django_db
def test_a_public_write_that_would_hide_the_entry_is_undone(client_public: Client) -> None:
    # Conditional test kind: PUBLIC only while rated 5 or more.
    entry = make_entry(kind=CONDITIONAL_KIND, rating=7)
    response = send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": 2})
    assert response.status_code == 400
    assert response.json() == {"detail": PrivateRecordNeedsPrivateMode.public_message}
    entry.refresh_from_db()
    assert entry.rating == 7
    unlock(client_public)  # PRIVATE mode may do it
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": 2}).status_code
        == 200
    )


@pytest.mark.django_db
def test_more_hidden_ids_answer_like_missing_ones(client_public: Client) -> None:
    hidden = named("Riêng CANARY-PRIVATE", "Bí danh CANARY-PRIVATE", kind=PRIVATE_KIND)
    alias = hidden.names.get(is_primary=False)
    he = Tag.objects.get(name="HE")
    for entry_id, name_id in ((hidden.pk, alias.pk), (new_id(), new_id())):
        answers = [
            client_public.delete(f"/api/names/{name_id}"),
            send(client_public, "post", f"/api/names/{name_id}/primary"),
            client_public.delete(f"/api/entries/{entry_id}/tags/{he.pk}"),
            send(client_public, "put", f"/api/entries/{entry_id}/sensitivity", {"nsfw": True}),
        ]
        assert [(a.status_code, a.json()) for a in answers] == [
            (404, {"detail": NotFoundError.public_message})
        ] * 4
    assert hidden.names.count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("nsfw", "override", "expected_sensitivity"),
    [
        (False, None, "PUBLIC"),
        (False, Sensitivity.PUBLIC, "PUBLIC"),
        (False, Sensitivity.PRIVATE, "PRIVATE"),
        (True, None, "PRIVATE"),
        (True, Sensitivity.PUBLIC, "PRIVATE"),
        (True, Sensitivity.PRIVATE, "PRIVATE"),
    ],
)
def test_get_sensitivity_returns_every_combination_in_private_mode(
    client_public: Client,
    nsfw: bool,
    override: Sensitivity | None,
    expected_sensitivity: str,
) -> None:
    entry = make_entry(nsfw=nsfw, override=override)
    unlock(client_public)
    response = client_public.get(f"/api/entries/{entry.pk}/sensitivity")
    assert response.status_code == 200
    assert response.json() == {
        "nsfw": nsfw,
        "override": override.value if override is not None else None,
        "sensitivity": expected_sensitivity,
    }


@pytest.mark.django_db
def test_get_sensitivity_reflects_module_default_and_round_trips_with_put(
    client_public: Client,
) -> None:
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    unlock(client_public)
    initial = client_public.get(f"/api/entries/{friend.pk}/sensitivity")
    assert (initial.status_code, initial.json()) == (
        200,
        {"nsfw": False, "override": None, "sensitivity": "PRIVATE"},
    )

    entry = make_entry(nsfw=False, override=Sensitivity.PRIVATE)
    read = client_public.get(f"/api/entries/{entry.pk}/sensitivity").json()
    assert read == {"nsfw": False, "override": "PRIVATE", "sensitivity": "PRIVATE"}

    # Change only nsfw, sending back override as read -> override stays PRIVATE.
    assert (
        send(
            client_public,
            "put",
            f"/api/entries/{entry.pk}/sensitivity",
            {"nsfw": True, "override": read["override"]},
        ).status_code
        == 204
    )
    after_nsfw = client_public.get(f"/api/entries/{entry.pk}/sensitivity").json()
    assert after_nsfw == {"nsfw": True, "override": "PRIVATE", "sensitivity": "PRIVATE"}

    # Change only override, sending back nsfw as read -> nsfw stays True.
    assert (
        send(
            client_public,
            "put",
            f"/api/entries/{entry.pk}/sensitivity",
            {"nsfw": after_nsfw["nsfw"], "override": None},
        ).status_code
        == 204
    )
    assert client_public.get(f"/api/entries/{entry.pk}/sensitivity").json() == {
        "nsfw": True,
        "override": None,
        "sensitivity": "PRIVATE",
    }


@pytest.mark.django_db
def test_get_sensitivity_returns_404_in_public_mode_without_db_lookup(
    client_public: Client,
    django_assert_num_queries: Any,
) -> None:
    shown = make_entry()
    hidden = make_entry(kind=PRIVATE_KIND)
    trashed = make_entry()
    vault_services.trash_entry(trashed.pk, mode=PrivacyMode.PRIVATE, now=vault_services.clock.now())
    missing = new_id()

    for bad_mode in (PrivacyMode.PUBLIC, None, "PRIVATE"):
        with django_assert_num_queries(0), pytest.raises(EntryNotFound):
            vault_selectors.sensitivity_settings(shown.pk, mode=bad_mode)  # type: ignore[arg-type]

    for entry_id in (shown.pk, hidden.pk, trashed.pk, missing):
        response = client_public.get(f"/api/entries/{entry_id}/sensitivity")
        assert (response.status_code, response.json()) == (
            404,
            {"detail": NotFoundError.public_message},
        )

    unlock(client_public)
    for entry_id in (trashed.pk, missing):
        response = client_public.get(f"/api/entries/{entry_id}/sensitivity")
        assert (response.status_code, response.json()) == (
            404,
            {"detail": NotFoundError.public_message},
        )
