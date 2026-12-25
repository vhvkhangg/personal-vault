"""What the owner does on one of their machines, one function for each step of the rehearsal
(`test_rehearsal.py`), each run in a process of its own:

    python -m apps.sync.tests.rehearsal_steps <step> [its arguments as a JSON object]

It prints one JSON answer. A step writes through the services; what is shown is read from the
admin pages, as the owner sees them. Synthetic data only."""

# ruff: noqa: E402 - this module is a program, and most of what it imports needs `django.setup()`

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from typing import Any
from uuid import UUID

import django

django.setup()

from django.contrib.auth import get_user_model
from django.test import Client
from django.test.utils import setup_test_environment
from django.urls import reverse
from PIL import Image

from apps.fiction.tests.factories import make_fiction
from apps.media import selectors as media_selectors
from apps.media.services import add_media
from apps.media.tests.factories import private_picture, upload
from apps.sync import selectors, services
from apps.sync.tests import laptop
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.admin_kit import api_address
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
SYNC_PAGE = reverse("admin:sync_machine_changelist")
STORY_LISTS = [
    SYNC_PAGE,  # first: it also shows the messages left by addresses that did not open
    reverse("admin:fiction_fiction_changelist"),
    reverse("admin:media_media_changelist"),
    reverse("admin:sync_conflict_changelist"),
]
HIDDEN_NOTICE = "Có xung đột cần PIN để xem."

type Pages = dict[str, Any]  # the answers of the test client


def _add_picture(story_id: UUID, *, color: str) -> UUID:
    file = upload(data=private_picture(color=color))
    [picture] = add_media(story_id, mode=PRIVATE, files=[file])
    return picture.pk


def start(*, name: str, color: str) -> dict[str, UUID]:
    """The first data: some of everything, and a story called `name` with a rating and a picture.
    `other_story` is the one of `populate`, which has a picture too and a film made from it."""
    other_picture = laptop.populate()
    other_story = media_selectors.get_media(other_picture, mode=PRIVATE).entry_id
    story = make_fiction(name, at=vault.clock.now())
    vault.set_rating(story.pk, mode=PRIVATE, rating=7, now=vault.clock.now())
    return {
        "story": story.pk,
        "picture": _add_picture(story.pk, color=color),
        "other_story": other_story,
        "other_picture": other_picture,
    }


def add_story(*, name: str) -> UUID:
    return make_fiction(name, at=vault.clock.now()).pk


def rate(*, story: str, rating: int) -> int | None:
    """Returns the rating it had."""
    before = vault_selectors.get_entry(UUID(story), mode=PRIVATE).rating
    vault.set_rating(UUID(story), mode=PRIVATE, rating=rating, now=vault.clock.now())
    return before


def mark_nsfw_and_add_picture(*, story: str, color: str) -> UUID:
    vault.set_nsfw(UUID(story), mode=PRIVATE, nsfw=True, now=vault.clock.now())
    return _add_picture(UUID(story), color=color)


def take_other_version(*, story: str) -> None:
    """The button "Lấy bản máy kia" on the open conflict of the story."""
    [conflict] = selectors.list_conflicts(mode=PRIVATE).filter(
        closed_at__isnull=True, entity_id=UUID(story)
    )
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    seen = services.Seen(
        here=detail.here_rev,
        there=detail.there_rev,
        new_here=detail.new_here_digest,
        nsfw=detail.here_nsfw,
    )
    services.take_there(conflict.pk, mode=PRIVATE, seen=seen, now=vault.clock.now())


def delete_for_good(*, story: str) -> None:
    vault.trash_entry(UUID(story), mode=PRIVATE, now=vault.clock.now())
    vault.empty_trash(mode=PRIVATE)


def snapshot() -> dict[str, dict[str, dict[str, Any]]]:
    return laptop.snapshot()


def look(*, name: str, story: str, pictures: list[str]) -> dict[str, Any]:
    """What the pages show of a story called `name`, without and with the PIN: the lists where it,
    its pictures and its conflict stand, and their own pages. And the data behind them."""
    client = _owner()
    return _look(client, _open_all(client, STORY_LISTS), name, story, pictures)


def look_everywhere(*, name: str, story: str, pictures: list[str]) -> dict[str, Any]:
    """The same, but without the PIN on every list of the admin."""
    client = _owner()
    home = client.get("/admin/")
    models = [model["admin_url"] for app in home.context["app_list"] for model in app["models"]]
    lists = {"/admin/": home, **_open_all(client, models)}
    return _look(client, lists, name, story, pictures)


def _owner() -> Client:
    """The owner, signed in to this machine; the first time they make their account and PIN."""
    setup_test_environment(debug=False)  # the pages of real use, which also tell their context
    account = get_user_model().objects.first()
    if account is None:
        return make_owner_client()
    client = Client()
    client.force_login(account)
    return client


def _open_all(client: Client, addresses: list[str]) -> Pages:
    return {address: client.get(address) for address in addresses}


def _look(
    client: Client, public_lists: Pages, name: str, story: str, pictures: list[str]
) -> dict[str, Any]:
    waiting = selectors.list_conflicts(mode=PRIVATE).filter(closed_at__isnull=True)
    conflicts = [str(conflict.pk) for conflict in waiting]
    own_pages = {
        "story": reverse("admin:fiction_fiction_change", args=[story]),
        "unknown story": reverse("admin:fiction_fiction_change", args=[new_id()]),
        "unknown conflict": reverse("admin:sync_conflict_change", args=[new_id()]),
    }
    for pk in conflicts:  # one at most in the rehearsal
        own_pages["conflict"] = reverse("admin:sync_conflict_change", args=[pk])
    marks = [name, story, *pictures, *conflicts]

    def seen(mode: PrivacyMode, lists: Pages) -> dict[str, Any]:
        own = {what: client.get(address) for what, address in own_pages.items()}
        sync_page = lists[SYNC_PAGE].content.decode()
        [open_conflicts] = re.findall(r"xung đột đang chờ: (\d+)", sync_page)
        return {
            "lists": {address: page.status_code for address, page in lists.items()},
            "own_pages": {
                what: [page.status_code, page.headers.get("Location")] for what, page in own.items()
            },
            "naming": [
                what
                for what, page in (lists | own).items()
                if any(mark in page.content.decode() for mark in marks)
            ],
            "originals": _pictures(client, "original_picture", pictures, mode),
            "small_pictures": _pictures(client, "media_small", pictures, mode),
            "open_conflicts": int(open_conflicts),
            "hidden_conflict": HIDDEN_NOTICE in sync_page,
            "problems": re.findall(r'<p class="errornote">(.*?)</p>', sync_page, re.DOTALL),
        }

    without_pin = seen(PrivacyMode.PUBLIC, public_lists)
    unlock(client)
    return {
        "data": snapshot(),
        "without_pin": without_pin,
        "with_pin": seen(PRIVATE, _open_all(client, STORY_LISTS)),
    }


def _pictures(client: Client, view: str, pictures: list[str], mode: PrivacyMode) -> list[str | int]:
    """The digest of what each address gives, once it opens as a picture; else the status."""
    found: list[str | int] = []
    for picture in pictures:
        answer = client.get(api_address(view, picture, mode=mode))
        if answer.status_code == 200:
            with Image.open(BytesIO(answer.content)) as image:
                image.load()
            found.append(sha256(answer.content).hexdigest())
        else:
            found.append(answer.status_code)
    return found


STEPS: dict[str, Callable[..., Any]] = {
    step.__name__: step
    for step in (
        start,
        add_story,
        rate,
        mark_nsfw_and_add_picture,
        take_other_version,
        delete_for_good,
        snapshot,
        look,
        look_everywhere,
    )
}

if __name__ == "__main__":
    step_name, *values = sys.argv[1:]
    answer = STEPS[step_name](**json.loads(values[0] if values else "{}"))
    sys.stdout.write(json.dumps(answer, default=str))
