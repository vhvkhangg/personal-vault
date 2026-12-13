"""The outbox in admin: read-only, ids only, PRIVATE mode only (docs/modules/sync.md)."""

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.vault.models import SyncChange
from apps.vault.selectors import list_changes
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock


@pytest.mark.django_db
def test_admin_lists_changes_read_only_with_ids_and_no_titles() -> None:
    client = make_owner_client()
    unlock(client)
    story = make_fiction("Truyện bí mật CANARY-PRIVATE")
    page = client.get("/admin/vault/syncchange/").content.decode()
    assert str(story.pk) in page
    assert "Bản ghi chính" in page
    assert "Loại bản ghi" in page
    assert "tạo / sửa" in page
    assert "vault.entry</" not in page
    narrowed = client.get("/admin/vault/syncchange/", {"entity": "vault.entry"})
    assert str(story.pk) in narrowed.content.decode()
    assert "CANARY-PRIVATE" not in page  # a change holds no title
    change = SyncChange.objects.first()
    assert change is not None
    assert client.get(f"/admin/vault/syncchange/{change.pk}/delete/").status_code == 403
    assert client.get("/admin/vault/syncchange/add/").status_code == 403


@pytest.mark.django_db
def test_public_mode_lists_no_change() -> None:
    make_fiction()
    assert not list_changes(mode=PrivacyMode.PUBLIC).exists()
    assert list_changes(mode=PrivacyMode.PRIVATE).exists()


@pytest.mark.django_db
def test_the_outbox_page_needs_private_mode() -> None:
    client = make_owner_client()  # PUBLIC mode
    response = client.get("/admin/vault/syncchange/")
    assert response.status_code == 302
    assert "/admin/vault/syncchange/" not in response["Location"].split("?")[0]
