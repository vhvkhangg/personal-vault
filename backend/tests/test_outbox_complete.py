"""The outbox misses nothing (docs/modules/sync.md → Slice 1 → Tests).

A scripted run calls every write service of every module once. After each call, every
row added, changed or deleted in a synced table must be covered by a change of the right
record (the record table below), and each record's changes in the call must form one
chain: from the rev it had before, each change starting where the last ended, to the rev
it has now. Rows that go with a tombstoned record (deleted by cascade, or a column that
named it set to null) need no change of their own: the other machine does the same.

Guards that keep it complete as the code grows: the record table must list every model
of every app; every app with a `services` module is scanned (unless not synced, with the
reason); every public service function is either called below or listed as not a write.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps
from django.db import models
from django.utils import timezone

from apps.collection import services as collection
from apps.feed import selectors as feed_reads
from apps.feed import services as feed
from apps.feed.adapters import FetchAnswer
from apps.feed.tests.factories import FakeFetcher, FakePictures, rss, rss_item
from apps.fiction import services as fiction
from apps.fiction.models import FictionFormat
from apps.fiction.tests.factories import T0
from apps.film import services as film
from apps.film.models import Episode, FilmFormat, FilmStyle
from apps.finance import adapters as finance_adapters
from apps.finance import services as finance
from apps.finance.adapters import RawMail, StoredGmailKey
from apps.finance.models import BankMail, CategoryFlow, LedgerFlow, WalletType
from apps.finance.tests.factories import currency_id
from apps.finance.tests.gmail_fakes import FakeGmailKeys, FakeMailBox
from apps.finance.tests.mail_samples import mb_card_mail
from apps.knowledge import services as knowledge
from apps.location import services as location
from apps.media import services as media
from apps.media.tests.factories import configure_drive, private_picture, upload
from apps.people import services as people
from apps.people.models import Credit, CreditRole, FollowStatus, PersonRole, Platform
from apps.people.services import AccountIdentity, DecisionData
from apps.portability import services as portability
from apps.portability.parse import FileKind, Upload, UploadFile
from apps.portability.selectors import preview_import
from apps.sync.comparison import comparison_columns
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, EntryName, NameLanguage, SyncChange
from apps.vault.selectors import ReferenceList
from apps.vault.services import NewName, WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind, RangeEnd

PRIVATE = PrivacyMode.PRIVATE
ENTRY, RECORD, NOT_SYNCED = "entry", "record", "not synced"
OFFICIAL_UNITS = "official list shipped with the code; a data migration loads it on each machine"
READER_INDEX = "built on each machine from its own copy of the vault"

# The record table (docs/modules/sync.md → Slice 1): what each model is for sync.
# - ENTRY: an entry's own table (the entry and its module row travel as `vault.entry`);
# - RECORD: a record with its own `rev` (a link is one: it never stamps its ends);
# - ("child", column): a row that travels with the entry the column names;
# - (NOT_SYNCED, reason).
# A new model must be added here on purpose, so slice 3 knows how to send it.
SYNC_TABLE: dict[str, str | tuple[str, str]] = {
    "vault.entry": ENTRY, "fiction.fiction": ENTRY, "fiction.chapter": RECORD, "film.film": ENTRY,
    "film.episode": RECORD,
    "people.person": ENTRY, "people.account": ENTRY,
    "finance.wallet": ENTRY, "finance.category": RECORD, "finance.ledgerentry": RECORD,
    "finance.walletcheck": RECORD, "finance.budget": RECORD,
    "finance.recurring": RECORD, "finance.recurringturn": RECORD,
    "finance.bankmail": RECORD,
    "finance.mailreading": (NOT_SYNCED, "this machine's Gmail reading state and last error"),
    "knowledge.note": ENTRY,
    "knowledge.notelink": (NOT_SYNCED, "worked out from the note's text on each machine"),
    "feed.source": ENTRY,
    "feed.article": ENTRY,
    "feed.item": (
        NOT_SYNCED,
        "fetched on each machine from the site; the saved copy is an Article",
    ),
    "feed.fetchstate": (
        NOT_SYNCED, "fetched on each machine from the site; the saved copy is an Article",
    ),
    "location.place": ENTRY,
    "location.province": (NOT_SYNCED, OFFICIAL_UNITS),
    "location.ward": (NOT_SYNCED, OFFICIAL_UNITS),
    "reader.page": (NOT_SYNCED, READER_INDEX),
    "reader.pageheading": (NOT_SYNCED, READER_INDEX),
    "reader.pagelink": (NOT_SYNCED, READER_INDEX),
    "assistant.chunk": (
        NOT_SYNCED, "built on each machine from its own copy of the vault and its own Ollama",
    ),
    "collection.collection": ENTRY, "collection.collectionitem": RECORD,
    "media.media": RECORD,
    "vault.taggroup": RECORD, "vault.tag": RECORD, "vault.country": RECORD,
    "vault.language": RECORD, "vault.currency": RECORD, "vault.workarc": RECORD,
    "people.platform": RECORD,
    "people.credit": RECORD,
    "vault.entryname": ("child", "entry_id"), "vault.entrytag": ("child", "entry_id"),
    "people.followdecision": ("child", "account_id"),
    "people.personrelationship": ("child", "person_id"),
    "users.user": (NOT_SYNCED, "each machine has its own login and PIN (owner, 2026-11-30)"),
    "vault.syncchange": (NOT_SYNCED, "the outbox itself"),
    "sync.machine": (NOT_SYNCED, "this machine's own name and bundle count"),
    "sync.outgoingbundle": (NOT_SYNCED, "sealed bundle of this machine waiting to reach PV-Sync"),
    "sync.receivedbundle": (NOT_SYNCED, "what this machine received; each keeps its own"),
    "sync.seenbundle": (NOT_SYNCED, "readable peer bundles seen past a gap; numbers and digest"),
    "sync.syncproblem": (NOT_SYNCED, "this machine's view of the folder"),
    "sync.conflict": (NOT_SYNCED, "this machine's queue; resolving it writes a change"),
    "sync.tombstone": (NOT_SYNCED, "what this machine deleted on the other's word"),
    "sync.appliedchange": (NOT_SYNCED, "the applied revision history known to this machine"),
    "sync.giveup": (NOT_SYNCED, "this machine's requests and response bookkeeping"),
}  # fmt: skip
# Apps whose services write nothing synced, with the reason.
NOT_SYNCED_APPS = {
    "reader": READER_INDEX,
    "users": "the login and PIN of this machine only",
}
# Public service functions that write nothing to sync, with the reason.
NOT_WRITES = {
    "load_admin_units": "the official reference list, never sent to the peer",
    "clean_place_fields": "a check", "parse_coordinates": "a value parser",
    "picture_box": "draws the box of an edit page", "pictures_in_text": "a read",
    "main_pictures": "draws the small pictures of a list", "public_image_url": "a check",
    "register_in_text": "a registry of functions, filled when the app starts",
    "clean_body": "a check", "check_tag_choice": "a check",
    "check_link_change": "a check", "holder_changes": "a check", "source_changes": "a check",
    "refuse_clash": "a check", "refuse_second_me": "a check", "check_new_rank": "a check",
    "clean_url": "a check", "check_source_url": "a check", "check_source_restore": "a check",
    "check_article_url": "a check",
    "clean_summary": "a check", "fetch_message": "formats a result",
    "fetch_sources": "writes local fetch results only",
    "mark_items": "read marks stay on this machine", "clean_published_at": "a check",
    "mark_all_read": "read marks stay on this machine",
    "clean_description": "a check", "clean_rule": "a check", "check_item_entry": "a check",
    "check_new_mark": "a check",
    "check_new_tags": "a check", "check_single_choice": "a check",
    "take_out_before_mark": "through set_nsfw_with_notes, which calls every mark hook",
    "follow_new_mark": "through set_nsfw_with_notes; a mixed version: test_pick_fields",
    "clean_item_note": "a check", "check_rank": "a check", "order_by_typed_numbers": "a check",
    "clean_group_name": "a check", "clean_reference_name": "a check",
    "clean_tag_name": "a check", "normalized_if_valid": "a check",
    "check_birthday": "a check", "check_me_relationships": "a check",
    "check_credit": "a check", "check_decision": "a check",
    "check_identity": "a check", "check_platform_name": "a check",
    "check_category_name": "a check", "check_category_parent": "a check",
    "check_budget_amount": "a check",
    "check_recurring": "a check",
    "check_opening_balance": "a check",
    "check_mail_amount": "a check",
    "check_mail_tails": "a check",
    "mailbox_of": "a pure hash helper",
    "is_right_mailbox": "a read",
    "start_sign_in": "starts an in-memory Gmail sign-in attempt",
    "finish_sign_in": "writes local Gmail credentials and reading state only",
    "preview": "writes only MailReading, which is local and never synced",
    "disconnect": "writes local Gmail credentials and reading state only",
    "connection_state": "a read",
    "read_after_sync": "after-sync hook delegating to read_new_mails",
    "twelve_months_before": "works out a date",
    "check_opened_on": "a check", "check_ledger_entry": "a check",
    "check_wallet_entry_guards": "a check", "check_wallet_delete": "a check",
    "check_ledger_delete": "a check",
    "group_has_multi_tag_entries": "a read", "work_data": "a value builder",
    "rebuild_search_index": "the local search index, not a record",
    "load_reference_data": "seeded rows with the fixed rev: no change by design",
    "create_entry": "the recorder itself (called by create_named_entry)",
    "create_named_entry": "through every named entry module's create service",
    "save_with_stamp": "the recorder itself", "create_work": "through the work modules",
    "update_work": "through the work modules", "insert_record": "the recorder itself",
    "insert_worked_out": "the recorder itself",
    "save_record": "the recorder itself", "delete_record": "the recorder itself",
    "record_change": "the recorder itself", "record_tombstone": "the recorder itself",
    "record_resolution": "the recorder itself (sync resolve: test_resolve checks it)",
    "record_sent_change": "the recorder itself (replayed own bundle: test_restore checks it)",
    "mark_revs_sent": "marks predecessor outbox rows sent when a newer revision settles",
    "mark_sent": "the push marks the outbox itself, never a synced record",
    "mark_bundle_delivered": "records bundle delivery time in the outbox only",
    "move_sent_changes": "a resend replaces delivery numbers in the outbox only",
    "records_carried_since": "a read of which records were carried by replaced bundles",
    "recoverable_unsent_changes": "a read of unsent outbox rows that are not deliberate resends",
    "old_unsent_revs": "a read of a database file that Django does not open",
    "ask_resend": "records a local recovery request",
    "check_machine_name": "a check", "check_folder_passphrase": "a check",
    "load_keys": "local key read and repair",
    "backup_if_due": "backs up the database and records local status",
    "backup_now": "same as backup_if_due",
    "list_backups": "a read", "own_backups": "a read of file names",
    "open_backup": "a read of a backup, in a process of its own",
    "fixed_texts": "turns the failure of such a read into a refusal",
    "note_unexpected_failure": "records a local sync problem",
    "finish_cut_off_restore": "moves whole database files", "restore_notes": "texts",
    "hold_data": "a lock", "leave_for": "ends the process", "look_at_database": "a read",
    "is_disk_nearly_full": "a read",
    "needs_restore_page": "a read, after finish_cut_off_restore",
    "push": "sends bundles and marks local outbox rows", "has_to_send": "a read",
    "deleted_ids": "a read of tombstones in the outbox and received deletes",
    "set_machine_name": "local setup",
    "turn_on": "local sync setup and key store",
    "change_folder": "local sync setup and key store", "rename_machine": "local setup",
    "accepted_folder": "a check", "folder_choices": "a read", "base_dir": "a read",
    "can_rename": "a check", "using_folder": "a lock",
    "require_turned_on": "a check",
    "seal_secret": "encryption", "open_secret": "decryption",
    "check_upload_size": "a check", "check_nsfw": "a check",
    "clean_caption": "a check",
    "clean_arc_name": "a check", "parse_arc_range": "a value parser",
    "check_arc_unique": "a check",
    "clean_part": "a check",
    "defer_index": "defers local index rebuilds within one write transaction, not a record",
    "index_piece": "rebuilds the local search index and assistant chunks, not a record",
    "parse_volume_chapters": "a value parser",
    "format_volume_chapters": "formats a value",
    "make_place": "a value builder",
    "check_volumes_and_count": "a check",
    "check_chapter_unique": "a check",
    "check_episode_range": "a check",
    "check_episode_unique": "a check",
    "original_path": "a path builder", "small_path": "a path builder",
    "read_picture": "a read", "picture_problem": "a read",
    "keep_pictures": "this machine's own copies of the pictures",
    "quick_look": "a read", "check_progress": "a read of the long work, kept in memory",
    "start_check": "opens the sealed picture files of this machine, writes nothing",
    "start_repair": "copies sealed picture files between this machine and Google Drive, no record",
    "delete_files_of_deleted": "removes sealed picture files of already-deleted images only",
}  # fmt: skip
# These operations apply peer revisions, replay backups, or issue sync resolutions.
# Their dedicated tests distinguish changes that travel again from ones applied locally.
SYNC_TESTED_ELSEWHERE = {
    "apply_received": "test_apply and test_lost",
    "pull": "test_nsfw_sync checks that receiving changes no record here",
    "keep_here": "test_resolve checks the outgoing resolution",
    "take_there": "test_resolve checks the outgoing resolution",
    "resolve_by_field": "test_pick_fields checks the outgoing resolution",
    "take_back": "test_take_back checks the outgoing change",
    "restore_backup": "test_restore checks replay and the outbox",
    "restore_backup_giving_up": "test_restore checks recovery and the outbox",
    "sync_now": "test_sync_now and test_restore cover the combined flow",
}


def _our_models() -> list[type[models.Model]]:
    return [m for m in django_apps.get_models() if m.__module__.startswith("apps.")]


def _kind(model: type[models.Model]) -> str | tuple[str, str]:
    return SYNC_TABLE[model._meta.label_lower]


def _synced_models() -> list[type[models.Model]]:
    return [
        m for m in _our_models() if not (isinstance(_kind(m), tuple) and _kind(m)[0] == NOT_SYNCED)
    ]


def _record_of(model: type[models.Model], row: dict[str, Any]) -> tuple[str, Any]:
    """The record whose change must cover a change to this row."""
    kind = _kind(model)
    if kind == ENTRY:
        return ENTRY_ENTITY, row["pk"]
    if kind == RECORD:
        return model._meta.label_lower, row["pk"]
    return ENTRY_ENTITY, row[kind[1]]


def _snapshot() -> dict[tuple[str, Any], tuple[type[models.Model], dict[str, Any]]]:
    rows = {}
    for model in _synced_models():
        columns = [f.attname for f in model._meta.local_concrete_fields]
        for row in model._base_manager.values(*columns):
            row["pk"] = row[model._meta.pk.attname]
            rows[(model._meta.label_lower, row["pk"])] = (model, row)
    return rows


def _went_with(old: dict[str, Any], new: dict[str, Any] | None, tombstoned: set[Any]) -> bool:
    """Deleted with a tombstoned record, or only its columns naming one set to null."""
    links = {key for key, value in old.items() if key.endswith("_id") or key == "pk"}
    if new is None:
        return any(old[key] in tombstoned for key in links)
    changed = {key for key in old if old[key] != new.get(key)}
    return bool(changed) and all(
        key in links and new[key] is None and old[key] in tombstoned for key in changed
    )


def _rev_of(rows: dict[tuple[str, Any], Any], entity: str, entity_id: Any) -> Any:
    found = rows.get((entity, entity_id))
    return None if found is None else found[1]["rev"]


def _broken_chains(
    before: dict[tuple[str, Any], Any], after: dict[tuple[str, Any], Any], known: set[UUID]
) -> list[str]:
    """Each record's changes in the call: from its old rev, no gap, to its rev now."""
    broken = []
    by_record: dict[tuple[str, Any], list[SyncChange]] = {}
    for change in SyncChange.objects.exclude(id__in=known).order_by("id"):
        by_record.setdefault((change.entity, change.entity_id), []).append(change)
    for (entity, entity_id), changes in by_record.items():
        revs = [_rev_of(before, entity, entity_id)] + [c.rev for c in changes]
        bases = [c.base_rev for c in changes]
        last = changes[-1]
        end = None if last.operation == "tombstone" else _rev_of(after, entity, entity_id)
        if bases != revs[:-1] or (last.operation != "tombstone" and revs[-1] != end):
            broken.append(f"{entity} chain")
    return broken


def _uncovered(
    before: dict[tuple[str, Any], Any], after: dict[tuple[str, Any], Any], known: set[UUID]
) -> list[str]:
    changes = SyncChange.objects.exclude(id__in=known)
    recorded = set(changes.values_list("entity", "entity_id"))
    tombstoned = set(changes.filter(operation="tombstone").values_list("entity_id", flat=True))
    missing = []
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old is not None and new is not None and old[1] == new[1]:
            continue
        if old is not None and _went_with(old[1], None if new is None else new[1], tombstoned):
            continue  # gone or cleared with a tombstoned record, on both machines alike
        model, row = new if new is not None else old  # type: ignore[misc]
        if _record_of(model, row) not in recorded:
            missing.append(f"{key[0]} {'added' if old is None else 'changed or deleted'}")
    return missing + _broken_chains(before, after, known)


def _steps() -> list[tuple[str, Callable[[], object]]]:
    """Every write service, called once, in an order where each finds what it needs."""
    ctx: dict[str, Any] = {}
    name = [NewName("Bản ghi thử", NameLanguage.VI)]

    def put(key: str, value: Any) -> Any:
        ctx[key] = value
        return value

    def credits_of(work: str) -> list[Credit]:
        return list(Credit.objects.filter(work_id=ctx[work].pk).order_by("position"))

    feed_address = "https://outbox-feed.test/rss"
    feed_picture = "https://outbox-feed.test/one.png"

    def import_story() -> portability.ImportResult:
        data = (
            '[{"Tên":"Truyện thử nhập CANARY-PRIVATE","Tác giả":"Người CANARY-PRIVATE",'
            '"Điểm":9,"Yêu thích":true,"Tag":"Cổ Trang","NSFW":true}]'
        ).encode()
        upload = Upload(FileKind.JSON, (UploadFile("fiction.json", data),))
        preview = preview_import("fiction", mode=PRIVATE, upload=upload)
        return portability.run_import(
            "fiction",
            mode=PRIVATE,
            now=T0,
            upload=upload,
            chosen={1},
            fingerprint=preview.fingerprint,
        )

    def import_note() -> portability.ImportResult:
        data = ("Tên,Tag,Yêu thích,Nội dung\nGhi chú nhập,Cổ Trang,true,Nội dung thử").encode()
        upload = Upload(FileKind.CSV, (UploadFile("notes.csv", data),))
        preview = preview_import("notes", mode=PRIVATE, upload=upload)
        return portability.run_import(
            "notes",
            mode=PRIVATE,
            now=T0,
            upload=upload,
            chosen={2},
            fingerprint=preview.fingerprint,
        )

    def import_place() -> portability.ImportResult:
        data = (
            "Tên,Tag,Điểm,Yêu thích,Trạng thái,Phường/xã,Ghé gần nhất,Giá\n"
            "Quán nhập,Cổ Trang,8,true,Muốn đến,Bến Thành,2025,45.000"
        ).encode()
        upload = Upload(FileKind.CSV, (UploadFile("places.csv", data),))
        preview = preview_import("places", mode=PRIVATE, upload=upload)
        return portability.run_import(
            "places",
            mode=PRIVATE,
            now=T0,
            upload=upload,
            chosen={2},
            fingerprint=preview.fingerprint,
        )

    def save_from_feed() -> feed.SaveResult:
        source_id = ctx["feed"].pk
        fetcher = FakeFetcher(
            {
                feed_address: FetchAnswer(
                    200,
                    rss(
                        rss_item("outbox", url="https://outbox-feed.test/one", picture=feed_picture)
                    ),
                )
            }
        )
        feed.fetch_sources([source_id], mode=PRIVATE, now=T0, fetcher=fetcher)
        ids = list(
            feed_reads.list_items(mode=PRIVATE, source_id=source_id).values_list("pk", flat=True)
        )
        result: feed.SaveResult = put("saved", feed.save_items(ids, mode=PRIVATE, now=T0))
        return result

    def read_gmail(*, start: bool) -> finance.ReadResult:
        msg_id = "outboxg1" if start else "outboxg2"
        address = "outbox-gmail@gmail.example"
        keys = FakeGmailKeys(
            StoredGmailKey(
                client_id="outbox-cid",
                client_secret="outbox-csec",
                refresh_token="outbox-rt",
                address=address,
            )
        )
        box = FakeMailBox(
            email_address=address,
            mails={
                msg_id: RawMail(
                    msg_id,
                    T0,
                    mb_card_mail(
                        occurred=f"{timezone.localdate(T0):%Y-%m-%d} 09:00:00",
                        card="400000....4321",
                        payee="OUTBOX GMAIL CANARY-PRIVATE",
                    ),
                )
            },
        )

        def make_box(
            client: Any, refresh_token: str, *, access_token: str = "", sign_in: Any = None
        ) -> FakeMailBox:
            del client, refresh_token, access_token, sign_in
            return box

        old_keys = finance_adapters.gmail_keys
        old_box = finance_adapters.mail_box
        finance_adapters.gmail_keys = lambda: keys
        finance_adapters.mail_box = make_box
        try:
            if start:
                return finance.start_reading(timezone.localdate(T0), now=T0)
            return finance.read_new_mails(now=T0)
        finally:
            finance_adapters.gmail_keys = old_keys
            finance_adapters.mail_box = old_box

    return [
        ('create_wallet', lambda: put('wallet', finance.create_wallet(
            mode=PRIVATE, now=T0, names=[NewName('Ví CANARY-PRIVATE', NameLanguage.VI)],
            wallet_type=WalletType.CASH, currency_id=currency_id('VND'), opening_balance='10'))),
        ('create_category', lambda: put('category', finance.create_category(
            name='Danh mục CANARY-PRIVATE', flow=CategoryFlow.EXPENSE))),
        ('update_category', lambda: finance.update_category(
            ctx['category'].pk, changes={'name': 'Đổi tên CANARY-PRIVATE'})),
        ('create_ledger_entry', lambda: put('ledger', finance.create_ledger_entry(
            mode=PRIVATE, now=T0, flow=LedgerFlow.EXPENSE, wallet_id=ctx['wallet'].pk,
            category_id=ctx['category'].pk, amount='1', note='Chi CANARY-PRIVATE'))),
        ('update_ledger_entry', lambda: finance.update_ledger_entry(
            ctx['ledger'].pk, mode=PRIVATE, now=T0, changes={'amount': '2'})),
        ('create_ledger_entry', lambda: put('ledger_dup', finance.create_ledger_entry(
            mode=PRIVATE, now=T0, flow=LedgerFlow.EXPENSE, wallet_id=ctx['wallet'].pk,
            category_id=ctx['category'].pk, amount='2', note='Chi trùng CANARY-PRIVATE'))),
        ('delete_ledger_entry', lambda: finance.delete_ledger_entry(
            ctx['ledger_dup'].pk, mode=PRIVATE)),
        ('mark_not_duplicates', lambda: finance.mark_not_duplicates(
            [ctx['ledger'].pk], mode=PRIVATE)),
        ('delete_ledger_entry', lambda: finance.delete_ledger_entry(
            ctx['ledger'].pk, mode=PRIVATE)),
        ('create_wallet_check', lambda: put('wallet_check', finance.create_wallet_check(
            ctx['wallet'].pk, mode=PRIVATE, now=T0, balance='10'))),
        ('delete_wallet_check', lambda: finance.delete_wallet_check(
            ctx['wallet_check'].pk, mode=PRIVATE)),
        ('create_recurring', lambda: put('repeat', finance.create_recurring(
            mode=PRIVATE, now=T0, name='Lặp CANARY-PRIVATE', flow=LedgerFlow.EXPENSE,
            wallet_id=ctx['wallet'].pk, category_id=ctx['category'].pk, amount='1',
            first_on=timezone.localdate(T0)))),
        ('update_recurring', lambda: finance.update_recurring(
            ctx['repeat'].pk, mode=PRIVATE, now=T0, changes={'amount': '2'})),
        ('record_turn', lambda: put('repeat_turn', finance.record_turn(
            ctx['repeat'].pk, timezone.localdate(T0), mode=PRIVATE, now=T0))),
        ('reopen_turn', lambda: finance.reopen_turn(
            ctx['repeat'].pk, timezone.localdate(T0), mode=PRIVATE, now=T0)),
        ('take_turn', lambda: finance.take_turn(
            ctx['repeat'].pk, timezone.localdate(T0), entry_id=ctx['repeat_turn'].entry.pk,
            mode=PRIVATE, now=T0)),
        ('reopen_turn', lambda: finance.reopen_turn(
            ctx['repeat'].pk, timezone.localdate(T0), mode=PRIVATE, now=T0)),
        ('skip_turn', lambda: finance.skip_turn(
            ctx['repeat'].pk, timezone.localdate(T0), mode=PRIVATE, now=T0)),
        ('delete_ledger_entry', lambda: finance.delete_ledger_entry(
            ctx['repeat_turn'].entry.pk, mode=PRIVATE)),
        ('delete_recurring', lambda: finance.delete_recurring(
            ctx['repeat'].pk, mode=PRIVATE)),
        ('take_mails', lambda: finance.take_mails(
            [RawMail('outboxm1', T0, mb_card_mail(
                occurred=f'{timezone.localdate(T0):%Y-%m-%d} 08:30:00',
                card='400000....4321',
                payee='OUTBOX CANARY-PRIVATE',
            ))],
            mailbox=finance.mailbox_of('outbox-gmail@gmail.example'),
            now=T0,
        )),
        ('start_reading', lambda: read_gmail(start=True)),
        ('read_new_mails', lambda: read_gmail(start=False)),
        ('set_mail_tail', lambda: finance.set_mail_tail(
            ctx['wallet'].pk, '4321', mode=PRIVATE, now=T0)),
        ('skip_mail', lambda: finance.skip_mail(
            put('mail', BankMail.objects.get(message_id='outboxm1')).pk, mode=PRIVATE)),
        ('reopen_mail', lambda: finance.reopen_mail(ctx['mail'].pk, mode=PRIVATE)),
        ('enter_mail', lambda: put('mail_entry', finance.enter_mail(
            ctx['mail'].pk,
            mode=PRIVATE,
            now=T0,
            values={'flow': LedgerFlow.EXPENSE, 'category': ctx['category'].pk},
            remember=True,
            expected_state=None,
        ))),
        ('update_ledger_entry', lambda: finance.update_ledger_entry(
            ctx['mail_entry'].pk, mode=PRIVATE, now=T0, changes={'remember': False})),
        ('delete_ledger_entry', lambda: finance.delete_ledger_entry(
            ctx['mail_entry'].pk, mode=PRIVATE)),
        ('update_wallet', lambda: finance.update_wallet(
            ctx['wallet'].pk, mode=PRIVATE, now=T0, changes={'closed': True})),
        ('set_budgets', lambda: finance.set_budgets(
            mode=PRIVATE, now=T0, month=T0.date().replace(day=1),
            currency_id=currency_id('VND'), amounts={ctx['category'].pk: '100000'},
            only_this_month=False)),
        ('set_budgets', lambda: finance.set_budgets(
            mode=PRIVATE, now=T0, month=T0.date().replace(day=1),
            currency_id=currency_id('VND'), amounts={ctx['category'].pk: '200000'},
            only_this_month=True)),
        ('delete_category', lambda: finance.delete_category(ctx['category'].pk)),
        ("create_note", lambda: put("note", knowledge.create_note(
            mode=PRIVATE, now=T0, names=name, body="Thử ghi chú"))),
        ("update_note", lambda: knowledge.update_note(
            ctx["note"].pk, mode=PRIVATE, now=T0, changes={"body": "Thử nội dung mới"})),
        ("create_source", lambda: put("feed", feed.create_source(
            mode=PRIVATE, now=T0, names=name, url=f"{feed_address}/original"))),
        ("update_source", lambda: feed.update_source(
            ctx["feed"].pk, mode=PRIVATE, now=T0, changes={"url": feed_address})),
        ("save_items", save_from_feed),
        ("save_pictures", lambda: feed.save_pictures(ctx["saved"], mode=PRIVATE, now=T0,
            fetcher=FakePictures({feed_picture: private_picture()}))),
        ("create_article", lambda: put("article", feed.create_article(
            mode=PRIVATE, now=T0, names=name, url="https://outbox-feed.test/manual"))),
        ("run_import", import_story),
        ("run_import", import_note),
        ("run_import", import_place),
        ("update_article", lambda: feed.update_article(
            ctx["article"].pk, mode=PRIVATE, now=T0, changes={"summary": "Tóm tắt mới"})),
        ("rename_entry", lambda: vault.rename_entry(
            ctx["note"].pk, mode=PRIVATE, now=T0, text="Tiêu đề mới")),
        ("create_fiction", lambda: put("story", fiction.create_fiction(
            mode=PRIVATE, now=T0, names=name, format=FictionFormat.TEXT, work=WorkData()))),
        ("update_fiction", lambda: fiction.update_fiction(
            ctx["story"].pk, mode=PRIVATE, now=T0,
            changes={"progress": Place(0, PlaceKind.CHAPTER, Decimal("2"))})),
        ("next_chapter", lambda: fiction.next_chapter(
            ctx["story"].pk, mode=PRIVATE, now=T0)),
        ("add_chapter", lambda: put("chapter", fiction.add_chapter(
            ctx["story"].pk, mode=PRIVATE, number=Decimal("1"), title="Chương thử"))),
        ("update_chapter", lambda: fiction.update_chapter(
            ctx["chapter"].pk, mode=PRIVATE, changes={"note": "Ghi chú thử"})),
        ("remove_chapter", lambda: fiction.remove_chapter(
            ctx["chapter"].pk, mode=PRIVATE)),
        ("create_film", lambda: put("film", film.create_film(
            mode=PRIVATE, now=T0, names=name, format=FilmFormat.SERIES,
            style=FilmStyle.LIVE_ACTION))),
        ("update_film", lambda: film.update_film(
            ctx["film"].pk, mode=PRIVATE, now=T0, changes={"adapted_from": ctx["story"].pk})),
        ("create_collection", lambda: put("collection", collection.create_collection(
            mode=PRIVATE, now=T0, names=name))),
        ("update_collection", lambda: collection.update_collection(
            ctx["collection"].pk, mode=PRIVATE, now=T0, changes={"description": "Mô tả mới"})),
        ("create_collection", lambda: put("filled", collection.create_collection(
            mode=PRIVATE, now=T0, names=name, rule={"favorite": True}))),
        ("update_collection", lambda: collection.update_collection(
            ctx["filled"].pk, mode=PRIVATE, now=T0, changes={"rule": {"rating_from": 8}})),
        ("add_item", lambda: [put(f"item_{key}", collection.add_item(
            ctx["collection"].pk, mode=PRIVATE, entry_id=ctx[key].pk))
            for key in ("note", "film")]),
        ("update_item", lambda: collection.update_item(
            ctx["item_note"].pk, mode=PRIVATE, changes={"note": "Ghi chú mới"})),
        ("reorder_items", lambda: collection.reorder_items(
            ctx["collection"].pk, mode=PRIVATE,
            item_ids=[ctx["item_film"].pk, ctx["item_note"].pk])),
        ("remove_item", lambda: collection.remove_item(ctx["item_film"].pk, mode=PRIVATE)),
        ("set_nsfw_with_notes", lambda: [  # takes the film out of the collection
            collection.add_item(ctx["collection"].pk, mode=PRIVATE, entry_id=ctx["film"].pk),
            *(vault.set_nsfw_with_notes(ctx["film"].pk, mode=PRIVATE, nsfw=nsfw, now=T0)
              for nsfw in (True, False))]),
        ("create_place", lambda: put("place", location.create_place(
            mode=PRIVATE, now=T0, names=name, fields={"coordinates": "10.7,106.2"}))),
        ("update_place", lambda: location.update_place(
            ctx["place"].pk, mode=PRIVATE, now=T0, changes={"street": "Đường A"})),
        ("add_episodes", lambda: film.add_episodes(
            ctx["film"].pk, mode=PRIVATE, season=1, first=1, last=2)),
        ("add_episode", lambda: film.add_episode(
            ctx["film"].pk, mode=PRIVATE, season=1, number=3,
            changes={"title": "Tập ba", "summary": "Tóm tắt."})),
        ("update_episode", lambda: film.update_episode(
            Episode.objects.filter(film_id=ctx["film"].pk).first().pk,  # type: ignore[union-attr]
            mode=PRIVATE, changes={"title": "Tập một"})),
        ("remove_episode", lambda: film.remove_episode(
            Episode.objects.filter(film_id=ctx["film"].pk).last().pk,  # type: ignore[union-attr]
            mode=PRIVATE)),
        ("create_person", lambda: [put(k, people.create_person(
            mode=PRIVATE, now=T0, names=[NewName(k, NameLanguage.VI)], role=PersonRole.CREATOR,
            details=people.PersonDetails(relationships=["friend"] if k == "a" else ())))
            for k in ("a", "b")]),
        ("update_person", lambda: people.update_person(
            ctx["a"].pk, mode=PRIVATE, now=T0,
            changes={"note": "Ghi chú", "relationships": ["family"], "lost_contact": True})),
        ("create_platform", lambda: put("platform", people.create_platform(
            name="Nền tảng thử"))),
        ("rename_platform", lambda: people.rename_platform(
            ctx["platform"].pk, mode=PRIVATE, name="Nền tảng đổi")),
        ("create_account", lambda: put("account", people.create_account(
            mode=PRIVATE, now=T0, names=name, platform_id=Platform.objects.get(name="TikTok").pk,
            identity=AccountIdentity(handle="thu"), person_id=ctx["a"].pk,
            decision=DecisionData(status=FollowStatus.FOLLOWED)))),
        ("update_account", lambda: people.update_account(
            ctx["account"].pk, mode=PRIVATE, now=T0, changes={"note": "Ghi chú"})),
        ("add_decision", lambda: put("decision", people.add_decision(
            ctx["account"].pk, mode=PRIVATE, now=T0, status=FollowStatus.CONSIDERING))),
        ("update_decision", lambda: people.update_decision(
            ctx["decision"].pk, mode=PRIVATE, now=T0, changes={"reason": "Lý do"})),
        ("remove_decision", lambda: people.remove_decision(
            ctx["decision"].pk, mode=PRIVATE, now=T0)),
        ("add_credit", lambda: [people.add_credit(
            ctx[w].pk, mode=PRIVATE, person_id=ctx["a"].pk, role=r)
            for w, r in (("story", CreditRole.AUTHOR), ("film", CreditRole.DIRECTOR))]),
        ("credit_new_person", lambda: people.credit_new_person(
            ctx["film"].pk, mode=PRIVATE, now=T0, name="Diễn viên mới", role="actor")),
        ("update_credit", lambda: people.update_credit(  # a move renumbers both credits
            credits_of("film")[-1].pk, mode=PRIVATE, changes={"position": 1})),
        ("remove_credit", lambda: people.remove_credit(credits_of("film")[0].pk, mode=PRIVATE)),
        ("set_nsfw", lambda: vault.set_nsfw(ctx["story"].pk, mode=PRIVATE, nsfw=True, now=T0)),
        ("add_media", lambda: put("photo", media.add_media(ctx["story"].pk, mode=PRIVATE,
            files=[upload(), upload(data=private_picture())], now=T0)[1])),
        ("set_primary", lambda: media.set_primary(ctx["photo"].pk, mode=PRIVATE, primary=True)),
        ("update_media", lambda: media.update_media(
            ctx["photo"].pk, mode=PRIVATE, changes={"is_primary": False, "caption": "Chú thích"})),
        ("trash_media", lambda: media.trash_media(ctx["photo"].pk, mode=PRIVATE, now=T0)),
        ("restore_media", lambda: media.restore_media(ctx["photo"].pk, mode=PRIVATE)),
        ("purge_media", lambda: [
            media.trash_media(ctx["photo"].pk, mode=PRIVATE, now=T0),
            media.purge_media(ctx["photo"].pk, mode=PRIVATE)]),
        ("empty_media_trash", lambda: [
            put("extra_photo", media.add_media(ctx["story"].pk, mode=PRIVATE,
                files=[upload(data=private_picture(color="blue"))], now=T0)[0]),
            media.trash_media(ctx["extra_photo"].pk, mode=PRIVATE, now=T0),
            media.empty_media_trash(mode=PRIVATE)]),
        ("set_rating", lambda: vault.set_rating(ctx["story"].pk, mode=PRIVATE, rating=8, now=T0)),
        ("set_favorite", lambda: vault.set_favorite(
            ctx["story"].pk, mode=PRIVATE, favorite=True, now=T0)),
        ("add_name", lambda: put("name", vault.add_name(
            ctx["story"].pk, mode=PRIVATE, text="Tên khác", language=NameLanguage.EN,
            primary=False, now=T0))),
        ("set_primary_name", lambda: vault.set_primary_name(
            ctx["name"].pk, mode=PRIVATE, now=T0)),
        ("remove_name", lambda: vault.remove_name(
            EntryName.objects.get(entry_id=ctx["story"].pk, is_primary=False).pk,
            mode=PRIVATE, now=T0)),
        ("add_names", lambda: vault.add_names(
            ctx["story"].pk,
            [NewName("Tên mới", NameLanguage.VI), NewName("Another", NameLanguage.EN)],
            mode=PRIVATE, now=T0)),
        ("add_arc", lambda: put("arc", vault.add_arc(
            ctx["story"].pk, mode=PRIVATE, name="Giai đoạn thử",
            first=RangeEnd(None, Decimal("1")), last=RangeEnd(None, Decimal("10")),
            summary="Tóm tắt giai đoạn thử"))),
        ("update_arc", lambda: vault.update_arc(
            ctx["arc"].pk, mode=PRIVATE, changes={"summary": "Tóm tắt đổi"})),
        ("remove_arc", lambda: vault.remove_arc(ctx["arc"].pk, mode=PRIVATE)),
        ("create_group", lambda: put("group", vault.create_group(mode=PRIVATE, name="Nhóm thử"))),
        ("update_group", lambda: vault.update_group(
            ctx["group"].pk, mode=PRIVATE, name="Nhóm đổi", single_choice=True, position=9)),
        ("create_tag", lambda: put("tag", vault.create_tag(
            ctx["group"].pk, mode=PRIVATE, name="Tag thử"))),
        ("rename_tag", lambda: vault.rename_tag(ctx["tag"].pk, mode=PRIVATE, name="Tag đổi")),
        ("set_entry_tags", lambda: vault.set_entry_tags(
            ctx["note"].pk, [ctx["tag"].pk], mode=PRIVATE, now=T0)),
        ("tag_entry", lambda: vault.tag_entry(
            ctx["story"].pk, ctx["tag"].pk, mode=PRIVATE, now=T0)),
        ("untag_entry", lambda: vault.untag_entry(
            ctx["story"].pk, ctx["tag"].pk, mode=PRIVATE, now=T0)),
        ("delete_tag", lambda: [
            vault.tag_entry(ctx["film"].pk, ctx["tag"].pk, mode=PRIVATE, now=T0),
            vault.delete_tag(ctx["tag"].pk, mode=PRIVATE)]),
        ("delete_group", lambda: vault.delete_group(ctx["group"].pk, mode=PRIVATE)),
        ("rename_reference", lambda: vault.rename_reference(
            ReferenceList.COUNTRY, _vietnam(), mode=PRIVATE, name_vi="Việt Nam (đổi)",
            name_en="Viet Nam")),
        ("set_reference_common", lambda: vault.set_reference_common(
            ReferenceList.COUNTRY, _vietnam(), mode=PRIVATE, common=True)),
        ("trash_entry", lambda: vault.trash_entry(ctx["a"].pk, mode=PRIVATE, now=T0)),
        ("restore_entry", lambda: vault.restore_entry(ctx["a"].pk, mode=PRIVATE, now=T0)),
        ("purge_entry", lambda: [  # the story: its credits go, the film's source is cleared
            vault.trash_entry(ctx["story"].pk, mode=PRIVATE, now=T0),
            vault.purge_entry(ctx["story"].pk, mode=PRIVATE)]),
        ("empty_trash", lambda: [  # a person who holds an account and has a credit
            vault.trash_entry(ctx["a"].pk, mode=PRIVATE, now=T0),
            vault.empty_trash(mode=PRIVATE)]),
    ]  # fmt: skip


def _vietnam() -> UUID:
    from apps.vault.models import Country

    return Country.objects.get(code="VN").pk


def _service_modules() -> list[Any]:
    """Every app's `services` (module or package), but the apps not synced."""
    found = []
    for config in django_apps.get_app_configs():
        if not config.name.startswith("apps.") or config.label in NOT_SYNCED_APPS:
            continue
        if importlib.util.find_spec(f"{config.name}.services") is not None:
            found.append(importlib.import_module(f"{config.name}.services"))
    return found


def _service_functions() -> set[str]:
    names = set()
    for module in _service_modules():
        exported = getattr(module, "__all__", None)
        for name in exported if exported is not None else dir(module):
            value = getattr(module, name, None)
            if name.startswith("_") or not inspect.isfunction(value):
                continue
            # A module without `__all__`: only the functions it defines, not its imports.
            if exported is not None or value.__module__ == module.__name__:
                names.add(name)
    return names


def test_the_record_table_lists_every_model_as_it_is() -> None:
    labels = {m._meta.label_lower for m in _our_models()}
    assert set(SYNC_TABLE) == labels
    for model in _our_models():
        kind = _kind(model)
        has_rev = any(f.name == "rev" for f in model._meta.concrete_fields)
        if kind == ENTRY:
            assert issubclass(model, Entry), model
        elif kind == RECORD:
            assert has_rev, model
            assert not issubclass(model, Entry), model
        elif kind[0] == "child":
            assert not has_rev, model  # a child travels with its entry, never on its own
            column = next(f for f in model._meta.concrete_fields if f.attname == kind[1])
            related = column.related_model
            assert isinstance(related, type), model
            assert issubclass(related, Entry), model  # names its entry


def test_every_app_with_services_is_scanned() -> None:
    scanned = {m.__name__.split(".")[1] for m in _service_modules()}
    assert {"vault", "fiction", "film", "people", "sync", "media"} <= scanned


def test_synced_fields_shown_in_conflicts_have_explicit_labels() -> None:
    unlabeled = []
    for model in _synced_models():
        kind = _kind(model)
        owner = kind[1] if isinstance(kind, tuple) else None
        for column in comparison_columns(model, owner=owner):
            if "verbose_name" not in column.deconstruct()[3]:
                unlabeled.append(f"{model._meta.label_lower}.{column.name}")
    assert unlabeled == []


def test_every_write_service_is_in_the_scripted_run() -> None:
    called = {step for step, _ in _steps()}
    assert _service_functions() - called - set(NOT_WRITES) - set(SYNC_TESTED_ELSEWHERE) == set()


@pytest.mark.django_db
def test_every_write_records_a_change_of_every_row_it_touches(
    settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_drive(settings, tmp_path, monkeypatch)
    failures = []
    for step, call in _steps():
        known = set(SyncChange.objects.values_list("id", flat=True))
        before = _snapshot()
        call()
        missing = _uncovered(before, _snapshot(), known)
        failures += [f"{step}: {what}" for what in missing]
    assert failures == []


@pytest.mark.django_db
def test_the_check_catches_a_write_that_skips_the_recorder() -> None:
    """Negative control: a raw write, and a child write that does not stamp its entry."""
    story = fiction.create_fiction(
        mode=PRIVATE, now=T0, names=[NewName("Thử", NameLanguage.VI)], format=FictionFormat.TEXT,
        work=WorkData(),
    )  # fmt: skip
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    raws: list[Callable[[], object]] = [
        lambda: type(group).objects.filter(pk=group.pk).update(position=99),
        lambda: EntryName.objects.filter(entry_id=story.pk).update(text="Đổi lén"),
    ]
    for raw in raws:
        known = set(SyncChange.objects.values_list("id", flat=True))
        before = _snapshot()
        raw()
        assert _uncovered(before, _snapshot(), known) != []


@pytest.mark.django_db
def test_the_check_catches_a_change_from_a_stale_rev() -> None:
    """Negative control: two changes from the same base leave a gap in the chain."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    known = set(SyncChange.objects.values_list("id", flat=True))
    before = _snapshot()
    stale = type(group).objects.get(pk=group.pk)
    vault.save_record(group, fields=["position"])
    vault.save_record(stale, fields=["position"])  # from the old rev again
    assert _uncovered(before, _snapshot(), known) != []


def test_what_sync_carries_is_the_record_table() -> None:
    """The rules `sync` reads records by agree with the table, model by model."""
    from apps.vault import internal

    synced = {m._meta.label_lower for m in internal.synced_models()}
    assert synced == {
        label
        for label, kind in SYNC_TABLE.items()
        if not (isinstance(kind, tuple) and kind[0] == NOT_SYNCED)
    }
    for model in internal.synced_models():
        kind = _kind(model)
        if isinstance(kind, tuple):  # a child: travels with the entry its column names
            assert internal.entry_link(model) == kind[1], model
