"""Test helpers for sync: a populated database, and "laptop", the other machine, played
in the same test database by writing its bundles into the temporary folder.

Two databases are out of reach at the same time in one process, so a laptop change is
built from a record of this database (`record_now`) and delivered as a sealed bundle
(`deliver`). `TwoMachines` plays both for real, one after the other.
"""

from __future__ import annotations

import gzip
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from django.db import connection, connections

from apps.collection.services import add_item
from apps.collection.tests.factories import make_collection
from apps.feed.tests.factories import article as make_article
from apps.feed.tests.factories import source as make_source
from apps.fiction import services as fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.adapters import RawMail
from apps.finance.models import BankMail, LedgerFlow
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import make_category, make_wallet
from apps.finance.tests.mail_samples import mb_card_mail
from apps.knowledge.tests.factories import make_note
from apps.location.models import Ward
from apps.location.tests.factories import make_place
from apps.media.services import add_media
from apps.media.tests.factories import private_picture, upload
from apps.people import services as people
from apps.people.models import CreditRole, FollowStatus
from apps.people.tests.factories import make_person
from apps.sync import adapters, bundle, services
from apps.sync.models import Machine
from apps.sync.tests.fakes import key_at
from apps.vault import internal
from apps.vault import services as vault
from apps.vault.models import Country, Entry, NameLanguage, RunStatus, SyncChange
from apps.vault.selectors import ReferenceList
from shared.privacy import PrivacyMode
from shared.work_place import RangeEnd

PRIVATE = PrivacyMode.PRIVATE
SECRET = key_at(0)
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
LAPTOP_ID = uuid4()


class TwoMachines:
    """Two databases that take turns in the one test database; both use the same folder."""

    def __init__(self, data_dir: Path) -> None:
        self.live = data_dir / "vault.sqlite3"
        self.files = {"desktop": self.live, "laptop": data_dir.with_name("laptop.sqlite3")}
        self.playing = "desktop"
        services.set_machine_name("desktop")
        self._save(self.files["desktop"])
        services.set_machine_name("laptop")
        Machine.objects.update(machine_id=LAPTOP_ID)
        self._save(self.files["laptop"])
        self._load(self.files["desktop"])

    @staticmethod
    def _save(path: Path) -> None:
        connection.ensure_connection()
        with closing(sqlite3.connect(path)) as out:
            connection.connection.backup(out)

    @staticmethod
    def _load(path: Path) -> None:
        with closing(sqlite3.connect(path)) as saved:
            saved.backup(connection.connection)

    def on(self, name: str) -> None:
        self._save(self.files[self.playing])
        self._load(self.files[name])
        self.playing = name

    def sync_both(self) -> None:
        """This machine sends, then the other receives (and answers when it has to)."""
        services.sync_now(now=NOW)
        self.on("laptop" if self.playing == "desktop" else "desktop")
        services.sync_now(now=NOW)

    def restore_desktop(self, name: str, *, give_up: bool = False) -> None:
        assert self.playing == "desktop"
        self._save(self.live)
        if give_up:
            assert services.restore_backup_giving_up(name, now=NOW)
        else:
            assert services.restore_backup(name, now=NOW)
        self._load(self.live)


def fresh_from(now: datetime, *, known: int = 0) -> int:
    """Fresh-number base after a restore at `now` with highest known own number `known`."""
    seconds = (now.astimezone(UTC) - EPOCH) // timedelta(seconds=1)
    return max(seconds, known + 1)


def fresh_sequence(now: datetime, *, known: int = 0) -> int:
    """First bundle sequence written after a restore at `now`."""
    return fresh_from(now, known=known) + 1


def populate() -> UUID:
    """At least one row of every synced model, with the canary in the text a bundle must seal."""
    wallet = make_wallet()
    category = make_category()
    finance.create_ledger_entry(
        mode=PRIVATE, now=FINANCE_NOW, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=category.pk, amount="45000", note="Chi thử CANARY-PRIVATE",
    )  # fmt: skip
    finance.create_wallet_check(wallet.pk, mode=PRIVATE, now=FINANCE_NOW, balance="1455000")
    finance.set_budgets(
        mode=PRIVATE,
        now=FINANCE_NOW,
        month=FINANCE_NOW.date().replace(day=1),
        currency_id=wallet.currency_id,
        amounts={category.pk: "500000"},
        only_this_month=False,
    )
    repeat_day = FINANCE_NOW.date() + timedelta(days=1)
    repeat = finance.create_recurring(
        mode=PRIVATE,
        now=FINANCE_NOW,
        name="Lặp thử CANARY-PRIVATE",
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="100000",
        first_on=repeat_day,
    )
    finance.skip_turn(repeat.pk, repeat_day, mode=PRIVATE, now=FINANCE_NOW)
    finance.update_wallet(wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"mail_tails": "4321"})
    finance.take_mails(
        [
            RawMail(
                "popmail1",
                FINANCE_NOW,
                mb_card_mail(
                    occurred="2026-12-13 08:30:00",
                    card="400000....4321",
                    payee="SHOP CANARY-PRIVATE",
                ),
            )
        ],
        mailbox="a" * 64,
        now=FINANCE_NOW,
    )
    mail = BankMail.objects.get(message_id="popmail1")
    finance.enter_mail(
        mail.pk,
        mode=PRIVATE,
        now=FINANCE_NOW,
        values={"flow": LedgerFlow.EXPENSE, "category": category.pk},
        remember=True,
        expected_state=None,
    )
    make_category("Con", parent_id=category.pk)
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    fiction.add_chapter(
        story.pk,
        mode=PRIVATE,
        number=Decimal("12.5"),
        title="Chương CANARY-PRIVATE",
        note="Ghi chú CANARY-PRIVATE",
        summary="Tóm tắt CANARY-PRIVATE",
    )
    vault.add_arc(
        story.pk,
        mode=PRIVATE,
        name="Giai đoạn CANARY-PRIVATE",
        first=RangeEnd(None, Decimal("1")),
        last=RangeEnd(None, Decimal("20")),
        summary="Tóm tắt giai đoạn CANARY-PRIVATE",
    )
    [picture] = add_media(story.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0)
    vault.add_name(story.pk, mode=PRIVATE, text="Alias", language=NameLanguage.EN,
                   primary=False, now=T0)  # fmt: skip
    vault.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=vault.RunData(
            RunStatus.DONE, started_on="05/2019", ended_on="2020", note="Lần đọc CANARY-PRIVATE"
        ),
    )
    group = vault.create_group(mode=PRIVATE, name="Nhóm")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    note = make_note("Ghi chú CANARY-PRIVATE", body="Công thức pha lạnh CANARY-PRIVATE", at=NOW)
    vault.tag_entry(note.pk, tag.pk, mode=PRIVATE, now=NOW)
    make_place(
        "Địa điểm CANARY-PRIVATE",
        now=NOW,
        ward=Ward.objects.get(name="Phường Bến Thành").pk,
        street="Đường CANARY-PRIVATE",
        coordinates="10.772300, 106.698000",
        review="Nhận xét CANARY-PRIVATE",
    )
    movie = make_film("Phim")
    vault.add_name(
        movie.pk, mode=PRIVATE, text="Film EN", language=NameLanguage.EN, primary=False, now=T0
    )
    film.update_film(movie.pk, mode=PRIVATE, now=T0, changes={"adapted_from": story.pk})
    [ep1, _] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=1, last=2)
    film.update_episode(
        ep1.pk,
        mode=PRIVATE,
        changes={"title": "Mở đầu", "note": "Cảnh mở màn", "summary": "Tóm tắt tập 1"},
    )
    collection = make_collection(description="Một cảnh quay và một ghi chú.")
    add_item(collection.pk, mode=PRIVATE, entry_id=movie.pk, note="Cảnh mở đầu")
    add_item(collection.pk, mode=PRIVATE, entry_id=note.pk, note="Ghi chú CANARY-PRIVATE")
    a = make_person("A")
    people.update_person(
        a.pk,
        mode=PRIVATE,
        now=T0,
        changes={"relationships": ["friend"], "relationship_note": "Bạn thử", "lost_contact": True},
    )
    people.add_credit(movie.pk, mode=PRIVATE, person_id=a.pk, role=CreditRole.DIRECTOR)
    platform = people.create_platform(name="Nền tảng")
    account = people.create_account(
        mode=PRIVATE, now=T0, names=[vault.NewName("Kênh", NameLanguage.VI)],
        platform_id=platform.pk, identity=people.AccountIdentity(handle="kenh"),
        person_id=a.pk,
    )  # fmt: skip
    make_source(url="https://bundle-feed.test/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE")
    make_article(summary="Bản đọc đã lưu trong bundle")
    people.add_decision(account.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED)
    vault.set_reference_common(
        ReferenceList.COUNTRY, Country.objects.get(code="VN").pk, mode=PRIVATE,
        common=not Country.objects.get(code="VN").common,
    )  # fmt: skip
    return picture.pk


def snapshot() -> dict[str, dict[str, dict[str, Any]]]:
    """Every row of every synced model in this database, by model label and primary key."""
    return {
        m._meta.label_lower: {
            str(row[m._meta.pk.attname]): row
            for row in m._base_manager.values(*sorted(internal.columns(m)))
        }
        for m in internal.synced_models()
    }


def close_thread_connections() -> None:
    """Close this worker thread's SQLite handle (Django skips `.close()` on `:memory:`)."""
    for conn in connections.all(initialized_only=True):
        if conn.connection is not None:
            conn.connection.close()
            conn.connection = None


def change_backup(path: Path, change: Callable[[Path], None]) -> None:
    """Let `change` work on the database inside a sealed backup, as a plain file of its own."""
    plain = path.with_name("changing.sqlite3")
    plain.write_bytes(gzip.decompress(adapters.unseal(path.read_bytes(), SECRET)))
    change(plain)
    path.write_bytes(adapters.seal(gzip.compress(plain.read_bytes()), SECRET))
    plain.unlink()


def record_now(entity: str, entity_id: UUID) -> dict[str, Any] | None:
    """A record's full state in this database, as a bundle carries it."""
    return internal.record_of(entity, entity_id, internal.RecordShapes.now())


def item(
    entity: str,
    entity_id: UUID,
    *,
    base: UUID | None,
    rev: UUID,
    record: dict[str, Any] | None,
    operation: str = "upsert",
    earlier: Sequence[UUID] = (),
    took: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "entity": entity,
        "id": entity_id,
        "base_rev": base,
        "rev": rev,
        "operation": operation,
        "record": record,
        "earlier_revs": list(earlier),
        "took": list(took) if took is not None else ([] if operation == "tombstone" else None),
    }


def with_rev(record: dict[str, Any], rev: UUID) -> dict[str, Any]:
    """The record as the laptop wrote it: its own rev on its row."""
    row = record["entry"] if "entry" in record else record["row"]
    row["rev"] = rev
    return record


def forget(entry_id: UUID) -> None:
    """Make this machine never have seen an entry: gone, with no tombstone either."""
    Entry.objects.filter(pk=entry_id).delete()
    SyncChange.objects.filter(entity_id=entry_id).delete()


def deliver(
    drive: Path, *bundles: Sequence[dict[str, Any]], now: datetime = NOW,
    gives_up: int | None = None, asks: dict[str, int] | None = None,
) -> None:  # fmt: skip
    """Laptop writes its next bundles (one per list of items); this machine receives them."""
    drive.mkdir(parents=True, exist_ok=True)
    machine_file = drive / "laptop.machine.age"
    if not machine_file.exists():
        sealed = bundle.make_machine_file(machine="laptop", machine_id=LAPTOP_ID, secret=SECRET)
        machine_file.write_bytes(sealed)
    taken = [bundle.parse_bundle_file_name(p.name) for p in drive.iterdir()]
    sequence = max((t[1] for t in taken if t and t[0] == "laptop"), default=0)
    for items in bundles:
        sequence += 1
        data = bundle.make_bundle(
            items,
            machine="laptop",
            sequence=sequence,
            now=now,
            secret=SECRET,
            gives_up=gives_up,
            asks=asks,
        )
        (drive / bundle.bundle_file_name("laptop", sequence)).write_bytes(data)
    services.pull(now=now)
