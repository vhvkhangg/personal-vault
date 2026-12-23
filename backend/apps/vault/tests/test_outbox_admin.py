"""The outbox in admin: read-only, ids only, and without the PIN only the changes that
touch no NSFW entry (docs/modules/sync.md)."""

import re
from datetime import date
from uuid import UUID

import pytest

from apps.collection.services import add_item
from apps.collection.tests.factories import leftover_item, make_collection
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.services import update_film
from apps.film.tests.factories import make_film
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.people import services as people
from apps.people.tests.factories import link, make_account, make_person
from apps.vault import services as vault
from apps.vault.models import Entry, SyncChange
from apps.vault.selectors import list_changes
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_admin_lists_changes_read_only_with_ids_and_no_titles() -> None:
    client = make_owner_client()
    unlock(client)
    story = make_fiction("Truyện bí mật CANARY-PRIVATE")
    page = client.get("/admin/vault/syncchange/").content.decode()
    assert str(story.pk) in page
    assert re.search(r'class="field-record">\s*<a\b[^>]*>Bản ghi chính</a>', page)
    assert "Loại bản ghi" in page
    assert "tạo / sửa" in page
    assert "vault.entry</" not in page
    narrowed = client.get("/admin/vault/syncchange/", {"entity": "vault.entry"})
    assert str(story.pk) in narrowed.content.decode()
    assert "CANARY-PRIVATE" not in page  # a change holds no title
    change = SyncChange.objects.first()
    assert change is not None
    detail = client.get(f"/admin/vault/syncchange/{change.pk}/change/")
    assert detail.status_code == 200
    assert "Bản ghi chính" in detail.content.decode()
    assert "tạo / sửa" in detail.content.decode()
    assert "vault.entry" not in detail.content.decode()
    assert client.get(f"/admin/vault/syncchange/{change.pk}/delete/").status_code == 403
    assert client.get("/admin/vault/syncchange/add/").status_code == 403


def _changed(mode: PrivacyMode) -> set[UUID]:
    return set(list_changes(mode=mode).values_list("entity_id", flat=True))


@pytest.mark.django_db
def test_public_mode_leaves_out_every_change_that_touches_an_nsfw_entry() -> None:
    story, film = make_fiction("Truyện thường"), make_film("Phim thường")
    person, friend = make_person("Người thường"), make_person("Bạn thường")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    hidden_person = make_person("Người CANARY-PRIVATE", nsfw=True)
    shelf = make_collection("Tuyển tập")
    group = vault.create_group(mode=PRIVATE, name="Nhóm thường")
    hidden_group = vault.create_group(mode=PRIVATE, name="Nhóm CANARY-PRIVATE")
    used, unused = (vault.create_tag(group.pk, mode=PRIVATE, name=name) for name in ("A", "B"))
    hidden_tag = vault.create_tag(hidden_group.pk, mode=PRIVATE, name="Tag CANARY-PRIVATE")
    vault.tag_entry(story.pk, used.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(hidden.pk, used.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(hidden.pk, hidden_tag.pk, mode=PRIVATE, now=T0)
    trashed = make_fiction("Truyện trong thùng rác")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    def credit(work: Entry, who: Entry) -> UUID:
        return people.add_credit(work.pk, mode=PRIVATE, person_id=who.pk, role="author").pk

    shown = {
        story.pk, film.pk, person.pk, friend.pk, shelf.pk, group.pk, used.pk, unused.pk,
        trashed.pk, credit(story, person), link(person, friend).pk,
        make_account("Tài khoản thường", handle="mot", person=person).pk,
        add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk).pk,
    }  # fmt: skip
    sequel = make_film("Phim chuyển thể")
    update_film(sequel.pk, mode=PRIVATE, now=T0, changes={"adapted_from": hidden.pk})
    left_out = {
        hidden.pk, hidden_person.pk, hidden_group.pk, hidden_tag.pk, sequel.pk,
        credit(hidden, person), credit(story, hidden_person), link(person, hidden_person).pk,
        make_account("Tài khoản hai", handle="hai", person=hidden_person).pk,
        make_account("Tài khoản CANARY-PRIVATE", handle="ba", nsfw=True).pk,
        leftover_item(shelf, hidden).pk,
        (hidden_shelf := make_collection("Tuyển tập CANARY-PRIVATE", nsfw=True)).pk,
        add_item(hidden_shelf.pk, mode=PRIVATE, entry_id=hidden.pk).pk,
    }  # fmt: skip
    gone = make_fiction("Truyện đã xóa hẳn")
    vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(gone.pk, mode=PRIVATE)
    left_out.add(gone.pk)  # nobody can tell what it was

    assert _changed(PRIVATE) >= shown | left_out
    assert _changed(PUBLIC) & (shown | left_out) == shown
    ids = list(list_changes(mode=PUBLIC).values_list("id", flat=True))
    assert ids == sorted(ids, reverse=True)

    client = make_owner_client()
    page = client.get("/admin/vault/syncchange/", {"all": ""}).content.decode()
    assert str(story.pk) in page
    assert not [pk for pk in left_out if str(pk) in page]
    change = SyncChange.objects.filter(entity_id=hidden.pk).first()
    assert change is not None
    detail = f"/admin/vault/syncchange/{change.pk}/change/"
    assert client.get(detail).status_code == 302  # as for an unknown id
    unlock(client)
    assert client.get(detail).status_code == 200


@pytest.mark.django_db
def test_every_synced_record_is_judged_by_the_outbox_rule() -> None:
    """A new synced model is listed without the PIN only through the one rule."""
    wallet, category = make_wallet(), make_category()
    entry = book(wallet, category, "15000", occurred_on=date(2026, 12, 13))
    Entry.objects.filter(pk=wallet.pk).update(nsfw=True)  # an impossible mark: fail closed
    assert {category.pk} <= _changed(PUBLIC)
    assert not {wallet.pk, entry.pk} & _changed(PUBLIC)
    SyncChange.objects.update(entity="vault.unlisted")
    assert _changed(PUBLIC) == set()


@pytest.mark.django_db
def test_an_unknown_record_type_filter_keeps_the_outbox_rows() -> None:
    client = make_owner_client()
    unlock(client)
    story = make_fiction()
    page = client.get("/admin/vault/syncchange/", {"entity": "vault.unlisted"})
    assert page.status_code == 200
    assert str(story.pk) in page.content.decode()
