"""The conflict queue in admin and the status: both versions side by side, in PRIVATE
mode only (docs/modules/sync.md → Slice 4), and the two choices that resolve it (Slice 5)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.contrib import admin
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import PermissionDenied
from django.db.models import ForeignKey
from django.http import HttpResponse
from django.test import Client, RequestFactory
from pytest_django.fixtures import DjangoAssertNumQueries

from apps.fiction.tests.factories import T0, make_fiction
from apps.finance import services as finance
from apps.finance.models import Wallet
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.sync import selectors, services
from apps.sync.admin import ConflictAdmin
from apps.sync.models import Conflict, ConflictClosed
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, item, record_now, with_rev
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


def _a_conflict(keys: FakeKeys, drive: Path) -> Conflict:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    base, rev = record["entry"]["rev"], new_id()
    record["entry"]["rating"] = 5
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=base, rev=rev,
                         record=with_rev(record, rev))])  # fmt: skip
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    services.apply_received(now=NOW)
    return Conflict.objects.get()


@pytest.mark.django_db
def test_conflicts_are_listed_in_private_mode_only(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    assert [c.id for c in selectors.list_conflicts(mode=PRIVATE)] == [conflict.id]
    assert not selectors.list_conflicts(mode=PUBLIC).exists()
    assert selectors.machine_status(mode=PRIVATE).open_conflicts == 1
    assert selectors.machine_status(mode=PUBLIC).open_conflicts == 0


@pytest.mark.django_db
def test_a_conflict_shows_both_versions_field_by_field(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    assert selectors.conflict_detail(conflict.id, mode=PUBLIC) is None
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    rating = next(r for r in detail.rows if r.field == "Điểm")
    assert (rating.here, rating.there, rating.differs) == ("2", "5", True)
    assert all(r.field not in {"kind", "rev", "id"} for r in detail.rows)


@pytest.mark.django_db
def test_admin_shows_the_queue_in_private_mode(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    client = make_owner_client()
    assert client.get("/admin/sync/conflict/").status_code == 302  # PUBLIC: to the PIN
    unlock(client)
    queue = client.get("/admin/sync/conflict/")
    assert queue.status_code == 200
    assert "Loại bản ghi" in queue.content.decode()
    assert re.search(r'class="field-record">\s*<a\b[^>]*>Bản ghi chính</a>', queue.content.decode())
    assert "vault.entry</" not in queue.content.decode()
    narrowed = client.get("/admin/sync/conflict/", {"entity": "vault.entry"})
    assert str(conflict.sequence) in narrowed.content.decode()
    page = client.get(f"/admin/sync/conflict/{conflict.id}/change/").content.decode()
    assert "<td>Điểm</td>" in page
    assert "Tên: Truyện CANARY-PRIVATE" in page
    assert "Tên chính: Có" in page
    comparison = page.split("<th>Trường</th>", 1)[1].split("</table>", 1)[0]
    assert "<td>Tạo lúc</td>" in comparison
    assert "<td>Vào thùng rác lúc</td>" in comparison
    assert "Created at" not in comparison
    assert "Deleted at" not in comparison
    assert all(technical not in comparison for technical in ("_id", "vault.", "normalized"))
    assert SECRET not in page
    assert client.get("/admin/sync/conflict/add/").status_code == 403
    status = client.get("/admin/sync/machine/").content.decode()
    assert "xung đột đang chờ: 1" in status


@pytest.mark.django_db
@pytest.mark.parametrize("missing", [True, False])
def test_ledger_conflict_shows_names_choices_and_missing_wallet(
    keys: FakeKeys, drive: Path, missing: bool
) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    wallet, other = make_wallet("Ví một"), make_wallet("Ví hai")
    category = make_category()
    ledger = book(wallet, category, "15000", occurred_on=date(2026, 12, 13))
    entity = "finance.ledgerentry"
    record = record_now(entity, ledger.pk)
    assert record is not None
    rev = new_id()
    record["row"]["wallet_id"] = new_id() if missing else other.pk
    deliver(
        drive, [item(entity, ledger.pk, base=ledger.rev, rev=rev, record=with_rev(record, rev))]
    )
    finance.update_ledger_entry(
        ledger.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "CANARY-PRIVATE changed"}
    )
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get()
    page = _private_client().get(f"/admin/sync/conflict/{conflict.pk}/change/").content.decode()
    comparison = page.split("<th>Trường</th>", 1)[1].split("</table>", 1)[0]
    here, there = (row.names.get().text for row in (wallet, other))
    expected = "(chưa có ở máy này)" if missing else there
    assert f"<td>Ví</td><td>{here}</td><td>{expected}</td>" in comparison
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    assert next(row for row in detail.rows if row.field == "Ví").differs
    assert "<td>Loại</td><td>Chi</td><td>Chi</td>" in comparison
    assert "<td>Ngày</td><td>13/12/2026</td><td>13/12/2026</td>" in comparison
    assert f"<td>{category.name}</td>" in comparison
    assert all(technical not in comparison for technical in ("_id", "vault.", "normalized"))


@pytest.mark.django_db
def test_wallet_conflict_shows_the_localized_currency_name(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    wallet = make_wallet()
    record = record_now(ENTRY_ENTITY, wallet.pk)
    assert record is not None
    rev = new_id()
    record["module"]["row"]["note"] = "CANARY-PRIVATE remote"
    deliver(
        drive,
        [item(ENTRY_ENTITY, wallet.pk, base=wallet.rev, rev=rev, record=with_rev(record, rev))],
    )
    finance.update_wallet(
        wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "CANARY-PRIVATE local"}
    )
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get()
    page = _private_client().get(f"/admin/sync/conflict/{conflict.pk}/change/").content.decode()
    name = wallet.currency.name_vi
    assert f"<td>Tiền tệ</td><td>{name}</td><td>{name}</td>" in page


@pytest.mark.django_db
def test_public_lookup_does_not_read_the_reference_row(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    wallet = make_wallet()
    column = Wallet._meta.get_field("currency")
    assert isinstance(column, ForeignKey)
    links = selectors._ConflictLinks(PUBLIC, {})
    with django_assert_num_queries(0):
        assert links.name_of(column, wallet.currency_id) == str(wallet.currency_id)


# --- resolving (slice 5) ----------------------------------------------------------------


def _private_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _form(conflict: Conflict, **extra: str) -> dict[str, str]:
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    here = "" if detail.here_rev is None else str(detail.here_rev)
    return {
        "here_rev": here,
        "there_rev": str(detail.there_rev),
        "new_here": detail.new_here_digest,
        **extra,
    }


def _url(conflict_id: UUID, choice: str) -> str:
    return f"/admin/sync/conflict/{conflict_id}/{choice}/"


@pytest.mark.django_db
def test_an_open_conflict_offers_both_choices(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    page = _private_client().get(f"/admin/sync/conflict/{conflict.id}/change/").content.decode()
    assert "Giữ bản máy này" in page
    assert "Lấy bản máy kia" in page
    assert _url(conflict.id, "keep") in page
    # Outside admin's own form (forms cannot be nested): after it closes.
    admin_form_end = page.index("</form>", page.index('id="conflict_form"'))
    assert page.index(_url(conflict.id, "keep")) > admin_form_end


@pytest.mark.django_db
def test_keeping_from_admin_resolves_it_and_says_so(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    client = _private_client()
    response = client.post(_url(conflict.id, "keep"), _form(conflict), follow=True)
    assert response.redirect_chain[-1][0] == "/admin/sync/conflict/"
    page = response.content.decode()
    assert "Đã giữ bản máy này" in page
    assert "CANARY" not in page
    conflict.refresh_from_db()
    assert conflict.closed_how == ConflictClosed.KEPT_HERE
    closed = client.get(f"/admin/sync/conflict/{conflict.id}/change/").content.decode()
    assert _url(conflict.id, "keep") not in closed  # no button on a closed conflict


@pytest.mark.django_db
def test_a_choice_that_deletes_asks_first(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    gone = item(ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    deliver(drive, [gone])
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get()
    client = _private_client()
    asked = client.post(_url(conflict.id, "take"), _form(conflict))
    assert asked.status_code == 200
    assert "xóa hẳn" in asked.content.decode()
    assert "CANARY" not in asked.content.decode()
    assert Entry.objects.filter(pk=story.pk).exists()
    done = client.post(_url(conflict.id, "take"), _form(conflict, confirmed="1"))
    assert done.status_code == 302
    assert not Entry.objects.filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_a_stale_page_shows_a_fixed_message(keys: FakeKeys, drive: Path) -> None:
    conflict = _a_conflict(keys, drive)
    form = _form(conflict, there_rev=str(uuid4()))
    response = _private_client().post(_url(conflict.id, "keep"), form, follow=True)
    assert "xem lại" in response.content.decode().lower()
    conflict.refresh_from_db()
    assert conflict.closed_at is None


@pytest.mark.django_db
def test_a_refused_take_shows_why(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    deliver(drive, [item("vault.tag", theirs.pk, base=None, rev=theirs.rev,
                         record={"model": "vault.tag", "row": row})])  # fmt: skip
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get()
    response = _private_client().post(_url(conflict.id, "take"), _form(conflict), follow=True)
    assert "chưa lấy được" in response.content.decode().lower()  # admin capitalises it
    assert not Tag.objects.filter(pk=theirs.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_public_mode_cannot_resolve_from_admin(keys: FakeKeys, drive: Path, choice: str) -> None:
    conflict = _a_conflict(keys, drive)
    response = make_owner_client().post(_url(conflict.id, choice), _form(conflict))
    assert response.status_code == 302  # to the PIN screen
    conflict.refresh_from_db()
    assert conflict.closed_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep_view", "take_view"])
def test_the_resolve_views_refuse_public_mode_on_their_own(
    keys: FakeKeys, drive: Path, choice: str
) -> None:
    """Behind admin's own gate: a request that reaches the view in PUBLIC mode is refused."""
    conflict = _a_conflict(keys, drive)
    request = RequestFactory().post(_url(conflict.id, choice), _form(conflict))
    SessionMiddleware(lambda r: HttpResponse()).process_request(request)
    view = getattr(ConflictAdmin(Conflict, admin.site), choice)
    with pytest.raises(PermissionDenied):
        view(request, conflict.id)
    conflict.refresh_from_db()
    assert conflict.closed_at is None
