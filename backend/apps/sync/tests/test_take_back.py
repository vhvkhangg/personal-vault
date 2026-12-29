"""Taking an old version back (docs/modules/sync.md → Taking an old version back (S9b)): every
synced kind, the never-asked columns, the trash, hidden-then rules, seen checks, links gone, and
the modules' own rules. The page and walk-throughs: `test_take_back_page`."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Collection
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pytest_django.fixtures import Settings

from apps.assistant.models import Chunk
from apps.collection import services as collection
from apps.collection.models import CollectionItem
from apps.collection.tests.factories import make_collection
from apps.feed import services as feed
from apps.feed.tests.factories import article as make_article
from apps.feed.tests.factories import source as make_source
from apps.fiction import selectors as fiction_reads
from apps.fiction.services import add_chapter, update_chapter, update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.models import CategoryFlow
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import book, currency_id, make_category, make_wallet
from apps.knowledge import services as knowledge
from apps.knowledge.tests.factories import make_note
from apps.location import services as location
from apps.location.tests.factories import make_place
from apps.media.models import Media
from apps.media.services import add_media, set_primary
from apps.media.tests.factories import configure_drive, picture_bytes, upload
from apps.people import services as people
from apps.people.models import Credit, CreditRole, FollowStatus, PersonRole, RelationshipKind
from apps.people.tests.factories import make_account, make_person
from apps.sync import comparison, records, services
from apps.sync.old_versions import OldVersion, State, WhyNot, old_version
from apps.sync.services import Side
from apps.sync.tests.held import hold, record_of
from apps.sync.tests.laptop import forget, snapshot
from apps.vault import internal
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import (
    ENTRY_ENTITY,
    TAG_ENTITY,
    TAG_GROUP_ENTITY,
    Currency,
    Entry,
    NameLanguage,
    SyncChange,
    SyncOperation,
)
from apps.vault.selectors import ReferenceList
from shared.plain_json import encode
from shared.privacy import PrivacyMode
from shared.work_place import RangeEnd

pytestmark = pytest.mark.django_db
PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
CANARY = "CANARY-PRIVATE"
LATER = T0 + timedelta(days=1)
TAKEN_AT = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
DAY = date(2026, 12, 13)
CREDIT = "people.credit"
ITEM, MEDIA = "collection.collectionitem", "media.media"
PLATFORM, LEDGER, CATEGORY = "people.platform", "finance.ledgerentry", "finance.category"
BUDGET = "finance.budget"
RECURRING = "finance.recurring"
RECURRING_TURN = "finance.recurringturn"
BANK_MAIL = "finance.bankmail"
WALLET_CHECK = "finance.walletcheck"
NEVER_EDITED = frozenset({WALLET_CHECK})
COUNTRY, LANGUAGE, CURRENCY = "vault.country", "vault.language", "vault.currency"


def _backup() -> services.OpenBackup:
    rows = {(entity, pk): record for entity, pk, record in records.every_record()}
    return services.OpenBackup(
        name="desktop-20261220-081532.bak.age",
        local_time=datetime(2026, 12, 20, 8, 15, 32),
        records={
            key: json.loads(json.dumps(record, default=encode)) for key, record in rows.items()
        },
    )


def _one(then: services.OpenBackup, entity: str, entity_id: UUID) -> OldVersion:
    found = old_version(then, entity, entity_id, mode=PRIVATE)
    assert found is not None
    return found


def _seen(version: OldVersion) -> services.SeenNow:
    assert version.rev is not None
    return services.SeenNow(rev=version.rev, nsfw=version.is_nsfw, lost=version.lost_links)


def _picks(version: OldVersion, *, keep: Collection[str] = ()) -> dict[str, Side]:
    offered = comparison.choices_of(version.rows)
    keep_set = set(keep)
    assert keep_set <= offered
    return {choice: Side.HERE if choice in keep_set else Side.THERE for choice in offered}


def _take(
    then: services.OpenBackup,
    entity: str,
    entity_id: UUID,
    *,
    keep: Collection[str] = (),
    still_private: Callable[[], bool] = lambda: True,
    now: datetime = TAKEN_AT,
) -> str:
    version = _one(then, entity, entity_id)
    return services.take_back(
        then,
        entity,
        entity_id,
        picks=_picks(version, keep=keep),
        seen=_seen(version),
        mode=PRIVATE,
        still_private=still_private,
        now=now,
    )


def _plain_now(entity: str, entity_id: UUID) -> dict[str, Any]:
    current = records.current_record(entity, entity_id)
    assert current is not None
    return comparison.plain_record(current)


def _without_never_asked(record: dict[str, Any]) -> dict[str, Any]:
    """The record without `rev` and the columns that taking back never changes."""
    cleaned = copy.deepcopy(record)
    if "entry" in cleaned:
        for col in ("rev", "nsfw", "created_at", "updated_at", "deleted_at"):
            cleaned["entry"].pop(col, None)
        return cleaned
    model = cleaned["model"]
    cleaned["row"].pop("rev", None)
    for field in comparison.TAKE_BACK_NEVER_ASKED:
        label, _, col = field.rpartition(".")
        if label == model:
            cleaned["row"].pop(col, None)
    return cleaned


def _purge(entry: Entry) -> None:
    vault.trash_entry(entry.pk, mode=PRIVATE, now=LATER)
    vault.purge_entry(entry.pk, mode=PRIVATE)


# --- 2. every synced kind of record ------------------------------------------------------------


def _every_kind_examples(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Callable[[], tuple[str, UUID, Callable[[], None]]]]:
    """Every synced record kind (each entry module + each non-entry synced record): creates a
    record, returns `(entity, id, mutate_after_backup)`."""
    configure_drive(settings, tmp_path / "drive", monkeypatch)

    def _fiction() -> tuple[str, UUID, Callable[[], None]]:
        story = make_fiction("Truyện cũ")
        group = vault.create_group(mode=PRIVATE, name="Nhóm truyện")
        tag = vault.create_tag(group.pk, mode=PRIVATE, name="Cổ đại")
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
        update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})

        def mutate() -> None:
            update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
            vault.rename_entry(story.pk, mode=PRIVATE, now=LATER, text="Truyện mới")
            vault.set_entry_tags(story.pk, [], mode=PRIVATE, now=LATER)

        return ENTRY_ENTITY, story.pk, mutate

    def _film() -> tuple[str, UUID, Callable[[], None]]:
        movie = make_film("Phim cũ")
        vault.add_name(
            movie.pk,
            mode=PRIVATE,
            text="Old film",
            language=NameLanguage.EN,
            primary=False,
            now=T0,
        )
        film.update_film(movie.pk, mode=PRIVATE, now=T0, changes={"review": "Hay"})

        def mutate() -> None:
            film.update_film(movie.pk, mode=PRIVATE, now=LATER, changes={"review": "Đổi"})
            vault.rename_entry(movie.pk, mode=PRIVATE, now=LATER, text="Phim mới")
            vault.add_name(
                movie.pk,
                mode=PRIVATE,
                text="New alias",
                language=NameLanguage.EN,
                primary=False,
                now=LATER,
            )

        return ENTRY_ENTITY, movie.pk, mutate

    def _person() -> tuple[str, UUID, Callable[[], None]]:
        person = make_person(
            "Người cũ",
            role=PersonRole.ACQUAINTANCE,
            details=people.PersonDetails(
                relationships=[RelationshipKind.FRIEND],
                relationship_note="Anh họ",
                lost_contact=False,
            ),
        )
        people.update_person(
            person.pk, mode=PRIVATE, now=T0, changes={"birth_year": 1995, "note": "Ghi chú cũ"}
        )

        def mutate() -> None:
            people.update_person(
                person.pk,
                mode=PRIVATE,
                now=LATER,
                changes={
                    "birth_year": 2000,
                    "note": "Mới",
                    "relationships": [RelationshipKind.FAMILY, RelationshipKind.COLLEAGUE],
                    "relationship_note": "Bạn đại học",
                    "lost_contact": True,
                },
            )

        return ENTRY_ENTITY, person.pk, mutate

    def _account() -> tuple[str, UUID, Callable[[], None]]:
        account = make_account("Kênh cũ", handle="@kenhcu")
        people.add_decision(
            account.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED, decided_on=T0.date()
        )

        def mutate() -> None:
            people.update_account(
                account.pk, mode=PRIVATE, now=LATER, changes={"handle": "@kenhmoi", "note": "Mới"}
            )
            people.add_decision(
                account.pk,
                mode=PRIVATE,
                now=LATER,
                status=FollowStatus.UNFOLLOWED,
                decided_on=LATER.date(),
            )

        return ENTRY_ENTITY, account.pk, mutate

    def _wallet() -> tuple[str, UUID, Callable[[], None]]:
        wallet = make_wallet("Ví cũ", note="Ghi chú cũ")

        def mutate() -> None:
            finance.update_wallet(wallet.pk, mode=PRIVATE, now=LATER, changes={"note": "Mới"})

        return ENTRY_ENTITY, wallet.pk, mutate

    def _note() -> tuple[str, UUID, Callable[[], None]]:
        note = make_note("Ghi chú cũ", body="Nội dung cũ")

        def mutate() -> None:
            knowledge.update_note(note.pk, mode=PRIVATE, now=LATER, changes={"body": "Mới"})

        return ENTRY_ENTITY, note.pk, mutate

    def _source() -> tuple[str, UUID, Callable[[], None]]:
        src = make_source(url="https://example.test/old.xml", name="Nguồn cũ")

        def mutate() -> None:
            feed.update_source(
                src.pk, mode=PRIVATE, now=LATER, changes={"url": "https://example.test/new.xml"}
            )

        return ENTRY_ENTITY, src.pk, mutate

    def _article() -> tuple[str, UUID, Callable[[], None]]:
        art = make_article(url="https://example.test/a1", name="Bài cũ", summary="Tóm tắt cũ")

        def mutate() -> None:
            feed.update_article(art.pk, mode=PRIVATE, now=LATER, changes={"summary": "Tóm tắt mới"})

        return ENTRY_ENTITY, art.pk, mutate

    def _place() -> tuple[str, UUID, Callable[[], None]]:
        place = make_place("Quán cũ", review="Nhận xét cũ", last_visited_on="05/2019")

        def mutate() -> None:
            location.update_place(
                place.pk,
                mode=PRIVATE,
                now=LATER,
                changes={"review": "Mới", "last_visited_on": "2026"},
            )

        return ENTRY_ENTITY, place.pk, mutate

    def _collection() -> tuple[str, UUID, Callable[[], None]]:
        shelf = make_collection("Bộ sưu tập cũ")
        collection.update_collection(
            shelf.pk, mode=PRIVATE, now=T0, changes={"description": "Mô tả cũ"}
        )

        def mutate() -> None:
            collection.update_collection(
                shelf.pk, mode=PRIVATE, now=LATER, changes={"description": "Mô tả mới"}
            )

        return ENTRY_ENTITY, shelf.pk, mutate

    def _category() -> tuple[str, UUID, Callable[[], None]]:
        cat = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

        def mutate() -> None:
            finance.update_category(cat.pk, changes={"name": "Ăn vặt"})

        return CATEGORY, cat.pk, mutate

    def _ledger() -> tuple[str, UUID, Callable[[], None]]:
        wallet = make_wallet("Ví sổ")
        cat = make_category("Chi tiêu")
        row = book(wallet, cat, "45000", occurred_on=DAY)

        def mutate() -> None:
            finance.update_ledger_entry(
                row.pk,
                mode=PRIVATE,
                now=FINANCE_NOW,
                changes={"note": "Ghi chú mới", "amount": "50000"},
            )

        return LEDGER, row.pk, mutate

    def _budget() -> tuple[str, UUID, Callable[[], None]]:
        from apps.finance.models import Budget

        cat = make_category("Ngân sách cũ", flow=CategoryFlow.EXPENSE)
        vnd = currency_id("VND")
        month = date(2026, 12, 1)
        finance.set_budgets(
            mode=PRIVATE,
            now=FINANCE_NOW,
            month=month,
            currency_id=vnd,
            amounts={cat.pk: "3000000"},
            only_this_month=False,
        )
        row = Budget.objects.get(category=cat, currency_id=vnd, month=month)

        def mutate() -> None:
            finance.set_budgets(
                mode=PRIVATE,
                now=FINANCE_NOW,
                month=month,
                currency_id=vnd,
                amounts={cat.pk: "5000000"},
                only_this_month=True,
            )

        return BUDGET, row.pk, mutate

    def _recurring() -> tuple[str, UUID, Callable[[], None]]:
        from apps.finance.models import LedgerFlow

        wallet = make_wallet("Ví lặp cũ")
        cat = make_category("Chi lặp cũ", flow=CategoryFlow.EXPENSE)
        row = finance.create_recurring(
            mode=PRIVATE,
            now=FINANCE_NOW,
            name="Tiền nhà cũ",
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="4000000",
            first_on=DAY,
        )

        def mutate() -> None:
            finance.update_recurring(
                row.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"name": "Tiền nhà mới"}
            )

        return RECURRING, row.pk, mutate

    def _recurring_turn() -> tuple[str, UUID, Callable[[], None]]:
        from apps.finance.models import LedgerFlow

        wallet = make_wallet("Ví lần hạn")
        cat = make_category("Chi lần hạn", flow=CategoryFlow.EXPENSE)
        repeat = finance.create_recurring(
            mode=PRIVATE,
            now=FINANCE_NOW,
            name="Tiền mạng",
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="250000",
            first_on=DAY,
        )
        turn = finance.skip_turn(repeat.pk, DAY, mode=PRIVATE, now=FINANCE_NOW)

        def mutate() -> None:
            finance.reopen_turn(repeat.pk, DAY, mode=PRIVATE, now=FINANCE_NOW)

        return RECURRING_TURN, turn.pk, mutate

    def _bank_mail() -> tuple[str, UUID, Callable[[], None]]:
        from apps.finance.adapters import RawMail
        from apps.finance.models import BankMail
        from apps.finance.tests.mail_samples import mb_card_mail

        finance.take_mails(
            [RawMail("tbmail1", FINANCE_NOW, mb_card_mail(payee="SHOP TAKE BACK"))],
            mailbox="a" * 64,
            now=FINANCE_NOW,
        )
        row = BankMail.objects.get(message_id="tbmail1")

        def mutate() -> None:
            row.payee = "SHOP TAKE BACK V2"
            vault.save_record(row, fields=("payee",))

        return BANK_MAIL, row.pk, mutate

    def _collection_item() -> tuple[str, UUID, Callable[[], None]]:
        shelf, story = make_collection("Kệ thử"), make_fiction("Truyện kệ")
        item = collection.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk, note="Cũ")

        def mutate() -> None:
            collection.update_item(item.pk, mode=PRIVATE, changes={"note": "Mới", "position": 99})

        return ITEM, item.pk, mutate

    def _media() -> tuple[str, UUID, Callable[[], None]]:
        from apps.media.services import update_media

        story = make_fiction("Truyện ảnh")
        [pic] = add_media(
            story.pk,
            mode=PRIVATE,
            files=[upload("a.png", data=picture_bytes(color="red"))],
            caption="Chú thích cũ",
        )
        set_primary(pic.pk, mode=PRIVATE, primary=False)

        def mutate() -> None:
            update_media(
                pic.pk, mode=PRIVATE, changes={"is_primary": True, "caption": "Chú thích mới"}
            )

        return MEDIA, pic.pk, mutate

    def _tag_group() -> tuple[str, UUID, Callable[[], None]]:
        group = vault.create_group(mode=PRIVATE, name="Nhóm cũ", position=1)

        def mutate() -> None:
            vault.update_group(
                group.pk, mode=PRIVATE, name="Nhóm mới", single_choice=True, position=5
            )

        return TAG_GROUP_ENTITY, group.pk, mutate

    def _tag() -> tuple[str, UUID, Callable[[], None]]:
        group = vault.create_group(mode=PRIVATE, name="Nhóm tag thử")
        tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag cũ")

        def mutate() -> None:
            vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag mới")

        return TAG_ENTITY, tag.pk, mutate

    def _country() -> tuple[str, UUID, Callable[[], None]]:
        row_id = vault_reads.list_reference(ReferenceList.COUNTRY, mode=PRIVATE)[0].pk

        def mutate() -> None:
            vault.rename_reference(
                ReferenceList.COUNTRY, row_id, mode=PRIVATE, name_vi="Nước đổi", name_en="Changed"
            )

        return COUNTRY, row_id, mutate

    def _language() -> tuple[str, UUID, Callable[[], None]]:
        row_id = vault_reads.list_reference(ReferenceList.LANGUAGE, mode=PRIVATE)[0].pk

        def mutate() -> None:
            vault.rename_reference(
                ReferenceList.LANGUAGE, row_id, mode=PRIVATE, name_vi="Tiếng đổi", name_en="Changed"
            )

        return LANGUAGE, row_id, mutate

    def _currency() -> tuple[str, UUID, Callable[[], None]]:
        row_id = currency_id("USD")

        def mutate() -> None:
            vault.rename_reference(
                ReferenceList.CURRENCY, row_id, mode=PRIVATE, name_vi="Đô đổi", name_en="Changed"
            )

        return CURRENCY, row_id, mutate

    def _platform() -> tuple[str, UUID, Callable[[], None]]:
        plat = people.create_platform(name="Mạng cũ")

        def mutate() -> None:
            people.rename_platform(plat.pk, mode=PRIVATE, name="Mạng mới")

        return PLATFORM, plat.pk, mutate

    def _credit() -> tuple[str, UUID, Callable[[], None]]:
        credit = people.add_credit(
            make_film("Phim vai").pk,
            mode=PRIVATE,
            person_id=make_person("Diễn viên").pk,
            role=CreditRole.ACTOR,
            character="Vai cũ",
        )

        def mutate() -> None:
            people.update_credit(
                credit.pk,
                mode=PRIVATE,
                changes={"role": CreditRole.DIRECTOR, "character": "", "position": 9},
            )

        return CREDIT, credit.pk, mutate

    def _chapter() -> tuple[str, UUID, Callable[[], None]]:
        story = make_fiction("Truyện chương")
        chapter = add_chapter(
            story.pk,
            mode=PRIVATE,
            number=Decimal("12.5"),
            title="Tên cũ",
            note="Ghi chú cũ",
            summary="Tóm tắt cũ",
        )

        def mutate() -> None:
            update_chapter(
                chapter.pk,
                mode=PRIVATE,
                changes={
                    "volume": 2,
                    "number": Decimal("13"),
                    "title": "Tên mới",
                    "note": "Ghi chú mới",
                    "summary": "Tóm tắt mới",
                },
            )

        return "fiction.chapter", chapter.pk, mutate

    def _episode() -> tuple[str, UUID, Callable[[], None]]:
        movie = make_film("Phim có tập")
        [ep] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=1, last=1)
        film.update_episode(
            ep.pk,
            mode=PRIVATE,
            changes={"title": "Tên cũ", "note": "Ghi chú cũ", "summary": "Tóm tắt cũ"},
        )

        def mutate() -> None:
            film.update_episode(
                ep.pk,
                mode=PRIVATE,
                changes={
                    "season": 2,
                    "number": 3,
                    "title": "Tên mới",
                    "note": "Ghi chú mới",
                    "summary": "Tóm tắt mới",
                },
            )

        return "film.episode", ep.pk, mutate

    def _arc() -> tuple[str, UUID, Callable[[], None]]:
        story = make_fiction("Truyện có giai đoạn")
        arc = vault.add_arc(
            story.pk,
            mode=PRIVATE,
            name="Giai đoạn cũ",
            first=RangeEnd(None, Decimal("1")),
            last=RangeEnd(None, Decimal("10")),
            summary="Tóm tắt cũ",
        )

        def mutate() -> None:
            vault.update_arc(
                arc.pk,
                mode=PRIVATE,
                changes={
                    "name": "Giai đoạn mới",
                    "first": RangeEnd(2, Decimal("3")),
                    "last": RangeEnd(2, Decimal("8")),
                    "summary": "Tóm tắt mới",
                },
            )

        return "vault.workarc", arc.pk, mutate

    return {
        "fiction.fiction": _fiction,
        "fiction.chapter": _chapter,
        "film.film": _film,
        "film.episode": _episode,
        "vault.workarc": _arc,
        "people.person": _person,
        "people.account": _account,
        "finance.wallet": _wallet,
        "knowledge.note": _note,
        "feed.source": _source,
        "feed.article": _article,
        "location.place": _place,
        "collection.collection": _collection,
        CATEGORY: _category,
        LEDGER: _ledger,
        BUDGET: _budget,
        RECURRING: _recurring,
        RECURRING_TURN: _recurring_turn,
        BANK_MAIL: _bank_mail,
        ITEM: _collection_item,
        MEDIA: _media,
        TAG_GROUP_ENTITY: _tag_group,
        TAG_ENTITY: _tag,
        COUNTRY: _country,
        LANGUAGE: _language,
        CURRENCY: _currency,
        PLATFORM: _platform,
        CREDIT: _credit,
    }


def test_every_synced_kind_taken_back_whole_equals_the_backup(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shapes = internal.RecordShapes.now()
    all_kinds = set(shapes.modules) | (set(internal.record_models()) - {ENTRY_ENTITY})
    examples = _every_kind_examples(settings, tmp_path, monkeypatch)
    # A synced kind without an example (or explicit never-edited test) fails here.
    assert not set(examples) & NEVER_EDITED
    assert set(examples) | NEVER_EDITED == all_kinds

    for kind, build in sorted(examples.items()):
        entity, pk, mutate = build()
        then = _backup()
        mutate()
        rev_before = records.record_rev(records.current_record(entity, pk))
        assert rev_before is not None

        _take(then, entity, pk)

        after = _plain_now(entity, pk)
        assert _without_never_asked(after) == _without_never_asked(then.records[entity, pk]), kind
        rev_after = records.record_rev(records.current_record(entity, pk))
        assert rev_after is not None, kind
        assert rev_after != rev_before, kind
        change = SyncChange.objects.filter(entity=entity, entity_id=pk).order_by("-id").first()
        assert change is not None
        assert (change.base_rev, change.rev, change.operation) == (
            rev_before,
            rev_after,
            SyncOperation.UPSERT,
        ), kind


def test_wallet_check_in_backup_is_unchanged_and_deleted_one_is_read_only() -> None:
    wallet = make_wallet("Ví đối chiếu")
    check = finance.create_wallet_check(
        wallet.pk, mode=PRIVATE, now=FINANCE_NOW, balance="1500000", checked_on=DAY
    )
    then = _backup()

    # Never edited: its version in a backup is unchanged and cannot be taken back.
    unchanged = _one(then, WALLET_CHECK, check.pk)
    assert (unchanged.state, unchanged.can_take_back, unchanged.why_not) == (
        State.EQUAL,
        False,
        WhyNot.NOTHING,
    )
    with pytest.raises(services.TakeBackNotAllowed) as refused:
        _take(then, WALLET_CHECK, check.pk)
    assert refused.value.reason is WhyNot.NOTHING

    # A deleted check can be looked at in the backup, and taking it back is refused.
    finance.delete_wallet_check(check.pk, mode=PRIVATE)
    gone = _one(then, WALLET_CHECK, check.pk)
    assert (gone.state, gone.can_take_back, gone.rev) == (State.GONE, False, None)
    by_field = {row.field: (row.here, row.there, row.differs) for row in gone.rows}
    assert by_field["Số dư thực tế"] == (comparison.EMPTY, "1500000 VND", True)
    with pytest.raises(services.RecordGone):
        services.take_back(
            then,
            WALLET_CHECK,
            check.pk,
            picks={},
            seen=services.SeenNow(rev=check.rev),
            mode=PRIVATE,
            still_private=lambda: True,
            now=TAKEN_AT,
        )


# --- 3. never asked, each alone ----------------------------------------------------------------


def test_nsfw_now_and_not_then_stays_nsfw_and_hides_old_text() -> None:
    story = make_fiction("Mèo thường", nsfw=False)
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": f"Cũ {CANARY}"})
    then = _backup()
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=LATER)
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})

    version = _one(then, ENTRY_ENTITY, story.pk)
    assert version.can_take_back is True
    [nsfw_row] = [row for row in version.rows if row.field == "NSFW"]
    assert (nsfw_row.differs, nsfw_row.choice) == (True, "")
    assert "(giữ như bây giờ)" in nsfw_row.note

    _take(then, ENTRY_ENTITY, story.pk)

    row = Entry.objects.get(pk=story.pk)
    assert row.nsfw is True
    assert _plain_now(ENTRY_ENTITY, story.pk)["module"]["row"]["review"] == f"Cũ {CANARY}"
    assert list(fiction_reads.list_fiction(mode=PUBLIC)) == []
    search = vault_reads.search_global(CANARY, mode=PUBLIC, tag_ids=())
    assert search.groups == []
    assert not Chunk.objects.filter(page_id=story.pk).exists()


def test_nsfw_only_change_from_normal_to_nsfw_has_nothing_to_take_back() -> None:
    story = make_fiction("Mèo thường", nsfw=False)
    then = _backup()
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=LATER)
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert (version.can_take_back, version.why_not) == (False, WhyNot.NOTHING)


def test_place_is_never_asked_for_credit_and_collection_item() -> None:
    story, other_story = make_fiction("Mèo"), make_fiction("Chó")
    movie, shelf = make_film("Phim"), make_collection("Kệ")
    credit = people.add_credit(
        movie.pk, mode=PRIVATE, person_id=make_person("A").pk, role=CreditRole.ACTOR, character="Cũ"
    )
    people.add_credit(movie.pk, mode=PRIVATE, person_id=make_person("B").pk, role=CreditRole.ACTOR)
    item = collection.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk, note="Cũ")
    collection.add_item(shelf.pk, mode=PRIVATE, entry_id=other_story.pk)
    then = _backup()

    people.update_credit(credit.pk, mode=PRIVATE, changes={"position": 2})
    collection.update_item(item.pk, mode=PRIVATE, changes={"position": 2})
    assert _one(then, CREDIT, credit.pk).why_not is WhyNot.NOTHING
    assert _one(then, ITEM, item.pk).why_not is WhyNot.NOTHING

    people.update_credit(credit.pk, mode=PRIVATE, changes={"character": "Mới", "position": 2})
    collection.update_item(item.pk, mode=PRIVATE, changes={"note": "Mới", "position": 2})
    _take(then, CREDIT, credit.pk)
    _take(then, ITEM, item.pk)
    assert Credit.objects.get(pk=credit.pk).position == 2
    assert Credit.objects.get(pk=credit.pk).character == "Cũ"
    assert CollectionItem.objects.get(pk=item.pk).position == 2
    assert CollectionItem.objects.get(pk=item.pk).note == "Cũ"


def test_created_at_is_never_asked() -> None:
    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    then = _backup()
    changed_created = T0 + timedelta(days=5)
    Entry.objects.filter(pk=story.pk).update(created_at=changed_created)
    assert _one(then, ENTRY_ENTITY, story.pk).why_not is WhyNot.NOTHING

    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    _take(then, ENTRY_ENTITY, story.pk)
    assert Entry.objects.get(pk=story.pk).created_at == changed_created
    assert _plain_now(ENTRY_ENTITY, story.pk)["module"]["row"]["review"] == "Cũ"


def test_currency_code_and_minor_units_are_never_asked() -> None:
    usd = currency_id("USD")
    then = _backup()
    Currency.objects.filter(pk=usd).update(minor_units=3, code="USX")
    assert _one(then, CURRENCY, usd).why_not is WhyNot.NOTHING

    vault.rename_reference(
        ReferenceList.CURRENCY, usd, mode=PRIVATE, name_vi="Đô mới", name_en="New USD"
    )
    _take(then, CURRENCY, usd)
    row = Currency.objects.get(pk=usd)
    assert (row.minor_units, row.code) == (3, "USX")
    assert row.name_vi == then.records[CURRENCY, usd]["row"]["name_vi"]


def test_live_now_and_in_the_trash_then_stays_live() -> None:
    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    then = _backup()
    vault.restore_entry(story.pk, mode=PRIVATE, now=LATER)
    assert _one(then, ENTRY_ENTITY, story.pk).why_not is WhyNot.NOTHING

    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    _take(then, ENTRY_ENTITY, story.pk)
    assert Entry.objects.get(pk=story.pk).deleted_at is None
    assert _plain_now(ENTRY_ENTITY, story.pk)["module"]["row"]["review"] == "Cũ"


# --- 4. in the trash now -----------------------------------------------------------------------


def test_in_the_trash_now_comes_out_with_and_without_other_changes() -> None:
    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    then = _backup()
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)

    version = _one(then, ENTRY_ENTITY, story.pk)
    assert (version.can_take_back, version.is_in_trash) == (True, True)
    assert comparison.choices_of(version.rows) == frozenset()
    _take(then, ENTRY_ENTITY, story.pk)
    assert Entry.objects.get(pk=story.pk).deleted_at is None

    # With another difference, picking "Bây giờ" on every row still takes it out of the trash.
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    version = _one(then, ENTRY_ENTITY, story.pk)
    choices = comparison.choices_of(version.rows)
    assert choices == {"fiction.fiction.review"}
    _take(then, ENTRY_ENTITY, story.pk, keep=choices)
    assert Entry.objects.get(pk=story.pk).deleted_at is None
    assert _plain_now(ENTRY_ENTITY, story.pk)["module"]["row"]["review"] == "Mới"

    # Trashed both then and now with no other differences still comes out.
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    then_trashed = _backup()
    assert _one(then_trashed, ENTRY_ENTITY, story.pk).can_take_back is True
    _take(then_trashed, ENTRY_ENTITY, story.pk)
    assert Entry.objects.get(pk=story.pk).deleted_at is None


# --- 6. hidden then, not now -------------------------------------------------------------------


def test_hidden_then_entry_and_trashed_entry() -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": f"Cũ {CANARY}"})
    then = _backup()
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=False, now=LATER)
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})

    assert _one(then, ENTRY_ENTITY, story.pk).why_not is WhyNot.NSFW_THEN
    with pytest.raises(services.TakeBackNotAllowed) as refused:
        _take(then, ENTRY_ENTITY, story.pk)
    assert refused.value.reason is WhyNot.NSFW_THEN

    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    assert _one(then, ENTRY_ENTITY, story.pk).why_not is WhyNot.NSFW_THEN_IN_TRASH
    with pytest.raises(services.TakeBackNotAllowed) as refused_trash:
        _take(then, ENTRY_ENTITY, story.pk)
    assert refused_trash.value.reason is WhyNot.NSFW_THEN_IN_TRASH


def test_hidden_then_linked_records_refused_unless_another_link_is_nsfw(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_drive(settings, tmp_path / "drive", monkeypatch)
    movie = make_film(f"Phim {CANARY}", nsfw=True)
    actor = make_person("Diễn viên thường")
    shelf = make_collection(f"Kệ {CANARY}", nsfw=True)
    story = make_fiction(f"Truyện {CANARY}", nsfw=True)
    credit = people.add_credit(
        movie.pk, mode=PRIVATE, person_id=actor.pk, role=CreditRole.ACTOR, character=f"Cũ {CANARY}"
    )
    item = collection.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk, note=f"Cũ {CANARY}")
    [pic] = add_media(
        movie.pk, mode=PRIVATE, files=[upload("a.png", data=picture_bytes(color="red"))]
    )
    set_primary(pic.pk, mode=PRIVATE, primary=False)
    then = _backup()

    vault.set_nsfw(movie.pk, mode=PRIVATE, nsfw=False, now=LATER)
    people.update_credit(credit.pk, mode=PRIVATE, changes={"character": "Mới"})
    set_primary(pic.pk, mode=PRIVATE, primary=True)
    # Sync can leave a collection item whose ends lost their mark (manual unmark drops it).
    Entry.objects.filter(pk__in=[story.pk, shelf.pk]).update(nsfw=False)
    collection.update_item(item.pk, mode=PRIVATE, changes={"note": "Mới"})

    for entity, pk in (
        (CREDIT, credit.pk),
        (ITEM, item.pk),
        (MEDIA, pic.pk),
    ):
        assert _one(then, entity, pk).why_not is WhyNot.NSFW_LINK_THEN
        with pytest.raises(services.TakeBackNotAllowed) as refused:
            _take(then, entity, pk)
        assert refused.value.reason is WhyNot.NSFW_LINK_THEN

    # If the other linked entry is NSFW now, the record is still hidden and can be taken back.
    vault.set_nsfw(actor.pk, mode=PRIVATE, nsfw=True, now=LATER)
    assert _one(then, CREDIT, credit.pk).can_take_back is True
    _take(then, CREDIT, credit.pk)
    assert _plain_now(CREDIT, credit.pk)["row"]["character"] == f"Cũ {CANARY}"


def test_account_whose_holder_was_nsfw_can_still_be_taken_back() -> None:
    holder = make_person(f"Chủ {CANARY}", nsfw=True)
    account = make_account("Kênh thường", person=holder, nsfw=False)
    people.update_account(account.pk, mode=PRIVATE, now=T0, changes={"note": "Cũ"})
    then = _backup()
    vault.set_nsfw(holder.pk, mode=PRIVATE, nsfw=False, now=LATER)
    people.update_account(account.pk, mode=PRIVATE, now=LATER, changes={"note": "Mới"})

    assert _one(then, ENTRY_ENTITY, account.pk).can_take_back is True
    _take(then, ENTRY_ENTITY, account.pk)
    assert _plain_now(ENTRY_ENTITY, account.pk)["module"]["row"]["note"] == "Cũ"


def test_hidden_then_tags_and_groups() -> None:
    hidden = make_fiction(f"Ẩn {CANARY}", nsfw=True)
    normal = make_fiction("Thường")
    trashed = make_fiction("Rác")

    g_only = vault.create_group(mode=PRIVATE, name=f"Nhóm ẩn {CANARY}")
    t_only = vault.create_tag(g_only.pk, mode=PRIVATE, name=f"Tag ẩn {CANARY}")
    vault.tag_entry(hidden.pk, t_only.pk, mode=PRIVATE, now=T0)

    g_both = vault.create_group(mode=PRIVATE, name="Nhóm chung")
    t_both = vault.create_tag(g_both.pk, mode=PRIVATE, name="Tag chung")
    vault.tag_entry(hidden.pk, t_both.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(normal.pk, t_both.pk, mode=PRIVATE, now=T0)

    g_mixed = vault.create_group(mode=PRIVATE, name="Nhóm hai tag")
    t_mixed_nsfw = vault.create_tag(g_mixed.pk, mode=PRIVATE, name=f"Riêng ẩn {CANARY}")
    t_mixed_pub = vault.create_tag(g_mixed.pk, mode=PRIVATE, name="Riêng thường")
    vault.tag_entry(hidden.pk, t_mixed_nsfw.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(normal.pk, t_mixed_pub.pk, mode=PRIVATE, now=T0)

    g_trash = vault.create_group(mode=PRIVATE, name=f"Nhóm rác {CANARY}")
    t_trash = vault.create_tag(g_trash.pk, mode=PRIVATE, name=f"Tag rác {CANARY}")
    vault.tag_entry(hidden.pk, t_trash.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(trashed.pk, t_trash.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    then = _backup()
    # Whatever holds now (even after moving the tag onto a normal entry), the backup state rules.
    vault.tag_entry(normal.pk, t_only.pk, mode=PRIVATE, now=LATER)
    vault.restore_entry(trashed.pk, mode=PRIVATE, now=LATER)
    for tag, new_name in (
        (t_only, "Đổi 1"),
        (t_both, "Đổi 2"),
        (t_mixed_nsfw, "Đổi 3"),
        (t_trash, "Đổi 4"),
    ):
        vault.rename_tag(tag.pk, mode=PRIVATE, name=new_name)
    for group, new_name in (
        (g_only, "Nhóm đổi 1"),
        (g_both, "Nhóm đổi 2"),
        (g_mixed, "Nhóm đổi 3"),
        (g_trash, "Nhóm đổi 4"),
    ):
        vault.update_group(group.pk, mode=PRIVATE, name=new_name, single_choice=False, position=0)

    for entity, pk in (
        (TAG_ENTITY, t_only.pk),
        (TAG_GROUP_ENTITY, g_only.pk),
        (TAG_ENTITY, t_mixed_nsfw.pk),
        (TAG_ENTITY, t_trash.pk),
        (TAG_GROUP_ENTITY, g_trash.pk),
    ):
        assert _one(then, entity, pk).why_not is WhyNot.NSFW_TAG_THEN
        with pytest.raises(services.TakeBackNotAllowed) as refused:
            _take(then, entity, pk)
        assert refused.value.reason is WhyNot.NSFW_TAG_THEN

    for entity, pk in (
        (TAG_ENTITY, t_both.pk),
        (TAG_GROUP_ENTITY, g_both.pk),
        (TAG_GROUP_ENTITY, g_mixed.pk),
    ):
        assert _one(then, entity, pk).can_take_back is True
        _take(then, entity, pk)


# --- 7 & 8. PIN, mode, seen, conflict, purged, bad choices ------------------------------------


def test_mode_public_is_refused_without_touching_the_database() -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    then = _backup()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    version = _one(then, ENTRY_ENTITY, story.pk)
    with CaptureQueriesContext(connection) as captured, pytest.raises(services.NeedsPin):
        services.take_back(
            then,
            ENTRY_ENTITY,
            story.pk,
            picks=_picks(version),
            seen=_seen(version),
            mode=PUBLIC,
            still_private=lambda: True,
            now=TAKEN_AT,
        )
    assert len(captured) == 0


def test_pin_ended_inside_transaction_writes_nothing() -> None:
    story = make_fiction("Mèo")
    then = _backup()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.PinEnded):
        _take(then, ENTRY_ENTITY, story.pk, still_private=lambda: False)
    assert (snapshot(), SyncChange.objects.count()) == before


def test_seen_guards_refuse_and_write_nothing() -> None:
    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    then = _backup()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    version = _one(then, ENTRY_ENTITY, story.pk)
    shown_seen = _seen(version)
    offered = _picks(version)

    # Mark changed without rev changing (as `mark_nsfw` does).
    Entry.objects.filter(pk=story.pk).update(nsfw=True)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackStale):
        services.take_back(
            then,
            ENTRY_ENTITY,
            story.pk,
            picks=offered,
            seen=shown_seen,
            mode=PRIVATE,
            still_private=lambda: True,
            now=TAKEN_AT,
        )
    assert (snapshot(), SyncChange.objects.count()) == before
    Entry.objects.filter(pk=story.pk).update(nsfw=False)

    # Missing or unknown choice.
    for bad_picks in ({}, {**offered, "vault.entry.rating": Side.HERE}):
        with pytest.raises(services.TakeBackStale):
            services.take_back(
                then,
                ENTRY_ENTITY,
                story.pk,
                picks=bad_picks,
                seen=shown_seen,
                mode=PRIVATE,
                still_private=lambda: True,
                now=TAKEN_AT,
            )

    # Rev changed meanwhile.
    vault.set_favorite(story.pk, mode=PRIVATE, favorite=True, now=LATER)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackStale):
        services.take_back(
            then,
            ENTRY_ENTITY,
            story.pk,
            picks=offered,
            seen=shown_seen,
            mode=PRIVATE,
            still_private=lambda: True,
            now=TAKEN_AT,
        )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Conflict opened meanwhile (rev still matches the fresh page).
    fresh = _one(then, ENTRY_ENTITY, story.pk)
    conflict_rec = record_of(ENTRY_ENTITY, story.pk)
    conflict_rec["entry"]["rating"] = 9
    hold(ENTRY_ENTITY, story.pk, conflict_rec)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackNotAllowed) as refused:
        services.take_back(
            then,
            ENTRY_ENTITY,
            story.pk,
            picks=_picks(fresh),
            seen=_seen(fresh),
            mode=PRIVATE,
            still_private=lambda: True,
            now=TAKEN_AT,
        )
    assert refused.value.reason is WhyNot.CONFLICT
    assert (snapshot(), SyncChange.objects.count()) == before

    # Purged meanwhile.
    _purge(story)
    with pytest.raises(services.RecordGone):
        services.take_back(
            then,
            ENTRY_ENTITY,
            story.pk,
            picks=_picks(fresh),
            seen=_seen(fresh),
            mode=PRIVATE,
            still_private=lambda: True,
            now=TAKEN_AT,
        )


# --- 9. links gone -----------------------------------------------------------------------------


def test_links_gone_deleted_tag_dropped_and_deleted_holder_emptied() -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm xóa")
    kept_tag = vault.create_tag(group.pk, mode=PRIVATE, name="Còn")
    gone_tag = vault.create_tag(group.pk, mode=PRIVATE, name="Sẽ xóa")
    story = make_fiction("Mèo")
    vault.tag_entry(story.pk, kept_tag.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(story.pk, gone_tag.pk, mode=PRIVATE, now=T0)
    holder = make_person("Chủ sẽ xóa")
    account = make_account("Kênh", person=holder)
    people.update_account(account.pk, mode=PRIVATE, now=T0, changes={"note": "Cũ"})
    then = _backup()

    vault.delete_tag(gone_tag.pk, mode=PRIVATE)
    vault.set_entry_tags(story.pk, [], mode=PRIVATE, now=LATER)
    _purge(holder)
    people.update_account(account.pk, mode=PRIVATE, now=LATER, changes={"note": "Mới"})

    assert _one(then, ENTRY_ENTITY, story.pk).has_lost_links is True
    assert _one(then, ENTRY_ENTITY, account.pk).has_lost_links is True
    _take(then, ENTRY_ENTITY, story.pk)
    _take(then, ENTRY_ENTITY, account.pk)

    assert [t.pk for t in vault_reads.list_entry_tags(story.pk, mode=PRIVATE)] == [kept_tag.pk]
    assert _plain_now(ENTRY_ENTITY, account.pk)["module"]["row"]["holder_id"] is None
    assert _plain_now(ENTRY_ENTITY, account.pk)["module"]["row"]["note"] == "Cũ"


def test_link_purged_after_page_opened_is_stale_then_fresh_page_cuts() -> None:
    # Holder A (then) beside holder B (now): purging A leaves the account's rev unchanged.
    holder_a = make_person("Chủ A")
    holder_b = make_person("Chủ B")
    account = make_account("Kênh đổi chủ", person=holder_a)
    # Tag on story (then), untagged now: deleting the tag leaves the story's rev unchanged.
    group = vault.create_group(mode=PRIVATE, name="Nhóm xóa sau")
    kept_tag = vault.create_tag(group.pk, mode=PRIVATE, name="Còn lại")
    gone_tag = vault.create_tag(group.pk, mode=PRIVATE, name="Mất sau")
    story = make_fiction("Truyện đổi tag")
    vault.tag_entry(story.pk, kept_tag.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(story.pk, gone_tag.pk, mode=PRIVATE, now=T0)
    then = _backup()

    people.update_account(account.pk, mode=PRIVATE, now=LATER, changes={"person": holder_b.pk})
    vault.set_entry_tags(story.pk, [], mode=PRIVATE, now=LATER)

    acc_shown = _one(then, ENTRY_ENTITY, account.pk)
    story_shown = _one(then, ENTRY_ENTITY, story.pk)
    assert acc_shown.lost_links == frozenset()
    assert story_shown.lost_links == frozenset()

    # A trashed (not purged) holder is still here, not lost.
    vault.trash_entry(holder_a.pk, mode=PRIVATE, now=LATER)
    assert comparison.lost_links(then.records[ENTRY_ENTITY, account.pk]) == frozenset()

    # Now purge holder A and delete the tag: neither record's rev moves.
    vault.purge_entry(holder_a.pk, mode=PRIVATE)
    vault.delete_tag(gone_tag.pk, mode=PRIVATE)
    assert records.record_rev(records.current_record(ENTRY_ENTITY, account.pk)) == acc_shown.rev
    assert records.record_rev(records.current_record(ENTRY_ENTITY, story.pk)) == story_shown.rev

    before = snapshot(), SyncChange.objects.count()
    for pk, shown in ((account.pk, acc_shown), (story.pk, story_shown)):
        with pytest.raises(services.TakeBackStale):
            services.take_back(
                then,
                ENTRY_ENTITY,
                pk,
                picks=_picks(shown),
                seen=_seen(shown),
                mode=PRIVATE,
                still_private=lambda: True,
                now=TAKEN_AT,
            )
    assert (snapshot(), SyncChange.objects.count()) == before
    assert _plain_now(ENTRY_ENTITY, account.pk)["module"]["row"]["holder_id"] == str(holder_b.pk)

    # A fresh page shows both lost links and lets the owner go ahead, cutting them as today.
    acc_fresh = _one(then, ENTRY_ENTITY, account.pk)
    story_fresh = _one(then, ENTRY_ENTITY, story.pk)
    assert acc_fresh.lost_links == frozenset({holder_a.pk})
    assert story_fresh.lost_links == frozenset({gone_tag.pk})
    _take(then, ENTRY_ENTITY, account.pk)
    _take(then, ENTRY_ENTITY, story.pk)
    assert _plain_now(ENTRY_ENTITY, account.pk)["module"]["row"]["holder_id"] is None
    assert [t.pk for t in vault_reads.list_entry_tags(story.pk, mode=PRIVATE)] == [kept_tag.pk]


def test_links_gone_required_platform_deleted_vs_unknown_deletion() -> None:
    old_plat = people.create_platform(name="Mạng cũ")
    old_plat_id = old_plat.pk
    new_plat = people.create_platform(name="Mạng mới")
    account = make_account("Kênh", platform=old_plat, handle="@a")
    then = _backup()
    people.update_account(account.pk, mode=PRIVATE, now=LATER, changes={"platform": new_plat.pk})
    vault.delete_record(old_plat)

    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackLinkDeleted) as deleted:
        _take(then, ENTRY_ENTITY, account.pk)
    assert deleted.value.public_message == (
        "Chưa lấy lại được: bản cũ cần một mục không còn trên máy này. "
        "Chọn “Bây giờ” ở dòng có “(đã mất)”."
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Neither here nor known as deleted (e.g. after a restore without its tombstone).
    SyncChange.objects.filter(entity=PLATFORM, entity_id=old_plat_id).delete()
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackMissingLink) as missing:
        _take(then, ENTRY_ENTITY, account.pk)
    assert missing.value.public_message == (
        "Chưa lấy lại được: một mục mà bản cũ nhắc tới chưa về tới máy này. "
        "Đồng bộ rồi thử lại, hoặc chọn “Bây giờ” ở dòng có “(đã mất)”."
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Also when the platform is absent here and waits in an open upsert conflict.
    forget(old_plat_id)
    hold(PLATFORM, old_plat_id, then.records[PLATFORM, old_plat_id])
    with pytest.raises(services.TakeBackMissingLink):
        _take(then, ENTRY_ENTITY, account.pk)


# --- 10. module rules and clashes --------------------------------------------------------------


def test_module_rules_refuse_with_their_own_text() -> None:
    # Wallet's first day after its entries.
    wallet = make_wallet("Ví quy tắc", opened_on=date(2026, 12, 10))
    then_wallet = _backup()
    finance.update_wallet(
        wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"opened_on": date(2026, 12, 1)}
    )
    book(wallet, make_category("Ăn"), "10000", occurred_on=date(2026, 12, 5))
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as wallet_err:
        _take(then_wallet, ENTRY_ENTITY, wallet.pk)
    assert (
        wallet_err.value.public_message
        == f"Chưa lấy lại được: {finance.WalletStartAfterEntries.public_message}"
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Wallet's first day in the backup is after today.
    future_wallet = make_wallet(
        "Ví tương lai", now=datetime(2026, 12, 30, 10, 0, tzinfo=UTC), opened_on=date(2026, 12, 30)
    )
    then_future_wallet = _backup()
    finance.update_wallet(
        future_wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"opened_on": date(2026, 12, 1)}
    )
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as future_wallet_err:
        _take(then_future_wallet, ENTRY_ENTITY, future_wallet.pk)
    assert (
        future_wallet_err.value.public_message
        == f"Chưa lấy lại được: {finance.WalletDateAfterToday.public_message}"
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Ledger entry in a wallet closed since.
    w_closed = make_wallet("Ví đóng", opened_on=date(2026, 12, 1))
    ledger = book(w_closed, make_category("Mua"), "20000", occurred_on=date(2026, 12, 5))
    then_ledger = _backup()
    finance.update_ledger_entry(ledger.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "Sửa"})
    finance.update_wallet(w_closed.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"closed": True})
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as ledger_err:
        _take(then_ledger, LEDGER, ledger.pk)
    assert (
        ledger_err.value.public_message
        == f"Chưa lấy lại được: {finance.WalletClosed.public_message}"
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Two tags of a group that became "chỉ chọn một".
    group = vault.create_group(mode=PRIVATE, name="Kết thúc thử", single_choice=False)
    t1 = vault.create_tag(group.pk, mode=PRIVATE, name="HE")
    t2 = vault.create_tag(group.pk, mode=PRIVATE, name="BE")
    story = make_fiction("Truyện hai tag")
    vault.tag_entry(story.pk, t1.pk, mode=PRIVATE, now=T0)
    vault.tag_entry(story.pk, t2.pk, mode=PRIVATE, now=T0)
    then_story = _backup()
    vault.set_entry_tags(story.pk, [t1.pk], mode=PRIVATE, now=LATER)
    vault.update_group(group.pk, mode=PRIVATE, name="Kết thúc thử", single_choice=True, position=0)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as tag_err:
        _take(then_story, ENTRY_ENTITY, story.pk)
    assert (
        tag_err.value.public_message == f"Chưa lấy lại được: {vault.OneTagPerGroup.public_message}"
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Trashed feed source taken back from backup: allowed when address is free, refused when used.
    rss_url = "https://example.test/take-back.rss"
    feed_source = make_source(url=rss_url, name="Nguồn bản cũ")
    then_source = _backup()
    vault.trash_entry(feed_source.pk, mode=PRIVATE, now=LATER)
    _take(then_source, ENTRY_ENTITY, feed_source.pk)
    assert Entry.objects.get(pk=feed_source.pk).deleted_at is None

    vault.trash_entry(feed_source.pk, mode=PRIVATE, now=LATER + timedelta(seconds=1))
    make_source(url=rss_url, name="Nguồn mới trùng địa chỉ")
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as source_err:
        _take(then_source, ENTRY_ENTITY, feed_source.pk)
    assert (
        source_err.value.public_message == f"Chưa lấy lại được: {feed.SourceExists.public_message}"
    )
    assert Entry.objects.get(pk=feed_source.pk).deleted_at is not None
    assert (snapshot(), SyncChange.objects.count()) == before

    # Mixing "Chính tôi" with any relationship field from the backup is refused and writes nothing.
    for changes, pick in (
        ({"relationships": [RelationshipKind.FRIEND]}, "people.personrelationship"),
        ({"relationship_note": "anh họ"}, "people.person.relationship_note"),
        ({"lost_contact": True}, "people.person.lost_contact"),
    ):
        person = make_person(
            "Người trộn bản cũ",
            role=PersonRole.ACQUAINTANCE,
            details=people.PersonDetails(**changes),
        )
        then_person = _backup()
        people.update_person(
            person.pk,
            mode=PRIVATE,
            now=LATER,
            changes={
                "role": PersonRole.ME,
                "relationships": [],
                "relationship_note": "",
                "lost_contact": False,
            },
        )
        shown = _one(then_person, ENTRY_ENTITY, person.pk)
        picks = {c: (Side.THERE if c == pick else Side.HERE) for c in _picks(shown)}
        before = snapshot(), SyncChange.objects.count()
        with pytest.raises(services.TakeBackRuleRefused) as me_err:
            services.take_back(
                then_person,
                ENTRY_ENTITY,
                person.pk,
                picks=picks,
                seen=_seen(shown),
                mode=PRIVATE,
                still_private=lambda: True,
                now=TAKEN_AT,
            )
        assert me_err.value.public_message == (
            f"Chưa lấy lại được: {people.MeHasNoRelationship.public_message}"
        )
        assert (snapshot(), SyncChange.objects.count()) == before

        # Reverse: "Chính tôi" in the backup, relationship field here now, only role taken.
        then_me = _backup()
        people.update_person(
            person.pk,
            mode=PRIVATE,
            now=LATER + timedelta(seconds=1),
            changes={"role": PersonRole.ACQUAINTANCE, **changes},
        )
        shown_me = _one(then_me, ENTRY_ENTITY, person.pk)
        picks_me = {
            c: (Side.THERE if c == "people.person.role" else Side.HERE) for c in _picks(shown_me)
        }
        before = snapshot(), SyncChange.objects.count()
        with pytest.raises(services.TakeBackRuleRefused) as rev_err:
            services.take_back(
                then_me,
                ENTRY_ENTITY,
                person.pk,
                picks=picks_me,
                seen=_seen(shown_me),
                mode=PRIVATE,
                still_private=lambda: True,
                now=TAKEN_AT,
            )
        assert rev_err.value.public_message == (
            f"Chưa lấy lại được: {people.MeHasNoRelationship.public_message}"
        )
        assert (snapshot(), SyncChange.objects.count()) == before

    # Bank mail: taking back WAITING over SETTLED or lowering round is refused and writes nothing.
    from apps.finance.adapters import RawMail
    from apps.finance.models import BankMail, LedgerFlow
    from apps.finance.tests.mail_samples import mb_card_mail

    wallet = make_wallet("Ví lấy lại thư", mail_tails="4321")
    cat = make_category("Cà phê lấy lại")
    finance.take_mails(
        [
            RawMail(
                "tbrefuse1",
                FINANCE_NOW,
                mb_card_mail(occurred=f"{DAY:%Y-%m-%d} 08:30:05", payee="SHOP REFUSE TB"),
            )
        ],
        mailbox="a" * 64,
        now=FINANCE_NOW,
    )
    mail = BankMail.objects.get(message_id="tbrefuse1")
    then_waiting = _backup()
    entry = finance.enter_mail(
        mail.pk,
        mode=PRIVATE,
        now=FINANCE_NOW,
        values={"flow": LedgerFlow.EXPENSE, "wallet": wallet.pk, "category": cat.pk},
        remember=True,
        expected_state=None,
    )
    finance.delete_ledger_entry(entry.pk, mode=PRIVATE)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as mail_err:
        _take(then_waiting, BANK_MAIL, mail.pk)
    assert mail_err.value.public_message == (
        "Chưa lấy lại được: Muốn ghi lại khoản này thì bấm “Đưa lại” ở trang “Thư ngân hàng”."
    )
    assert (snapshot(), SyncChange.objects.count()) == before

    # Lowering round (from round 1 back to settled round 0) is also refused and writes nothing.
    then_settled_r0 = _backup()
    finance.reopen_mail(mail.pk, mode=PRIVATE)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackRuleRefused) as round_err:
        _take(then_settled_r0, BANK_MAIL, mail.pk)
    assert round_err.value.public_message == (
        "Chưa lấy lại được: Muốn ghi lại khoản này thì bấm “Đưa lại” ở trang “Thư ngân hàng”."
    )
    assert (snapshot(), SyncChange.objects.count()) == before


def test_clashes_refuse_with_the_clash_text(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_drive(settings, tmp_path / "drive", monkeypatch)
    clash_text = (
        "Chưa lấy lại được: bản cũ trùng hoặc vướng một bản ghi đang có, ví dụ trùng tên hoặc "
        "trùng ID. Sửa bản ghi đó trước, hoặc chọn “Bây giờ” ở dòng đó."
    )

    # Tag name clash.
    group = vault.create_group(mode=PRIVATE, name="Nhóm trùng")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tên cũ")
    then_tag = _backup()
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tên mới")
    vault.create_tag(group.pk, mode=PRIVATE, name="Tên cũ")
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackClash) as tag_clash:
        _take(then_tag, TAG_ENTITY, tag.pk)
    assert tag_clash.value.public_message == clash_text
    assert (snapshot(), SyncChange.objects.count()) == before

    # Account external_id clash.
    acc = make_account("Kênh 1", external_id="ext-123")
    then_acc = _backup()
    people.update_account(acc.pk, mode=PRIVATE, now=LATER, changes={"external_id": "ext-999"})
    make_account("Kênh 2", platform=acc.platform, external_id="ext-123")
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackClash) as acc_clash:
        _take(then_acc, ENTRY_ENTITY, acc.pk)
    assert acc_clash.value.public_message == clash_text
    assert (snapshot(), SyncChange.objects.count()) == before

    # Second main picture clash.
    story = make_fiction("Truyện hai ảnh")
    [pic1] = add_media(
        story.pk, mode=PRIVATE, files=[upload("1.png", data=picture_bytes(color="red"))]
    )
    set_primary(pic1.pk, mode=PRIVATE, primary=True)
    then_pic = _backup()
    [pic2] = add_media(
        story.pk, mode=PRIVATE, files=[upload("2.png", data=picture_bytes(color="blue"))]
    )
    set_primary(pic2.pk, mode=PRIVATE, primary=True)
    assert Media.objects.get(pk=pic1.pk).is_primary is False
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeBackClash) as pic_clash:
        _take(then_pic, MEDIA, pic1.pk)
    assert pic_clash.value.public_message == clash_text
    assert (snapshot(), SyncChange.objects.count()) == before


def test_taking_back_a_place_restores_its_old_visit_date() -> None:
    from apps.location.models import Place

    place = make_place("Quán cũ ngày ghé", last_visited_on="05/2019")
    then = _backup()
    location.update_place(place.pk, mode=PRIVATE, now=LATER, changes={"last_visited_on": "2026"})
    assert Place.objects.get(pk=place.pk).last_visited_on == "2026"

    view = _one(then, ENTRY_ENTITY, place.pk)
    by_field = {row.field: (row.here, row.there, row.differs) for row in view.rows}
    assert by_field["Ghé gần nhất"] == ("2026", "05/2019", True)

    _take(then, ENTRY_ENTITY, place.pk)
    assert Place.objects.get(pk=place.pk).last_visited_on == "2019-05"


def test_taking_back_a_place_restores_its_old_price() -> None:
    from apps.location.models import Place
    from apps.vault.models import Currency

    vnd = Currency.objects.get(code="VND")
    usd = Currency.objects.get(code="USD")
    place = make_place("Quán cũ giá", price="50.000 - 80.000")
    then = _backup()
    location.update_place(
        place.pk, mode=PRIVATE, now=LATER, changes={"price": "12.50", "currency": usd.pk}
    )
    updated = Place.objects.get(pk=place.pk)
    assert (updated.price_low, updated.price_high, updated.currency_id) == (1_250, None, usd.pk)

    view = _one(then, ENTRY_ENTITY, place.pk)
    by_field = {row.field: (row.here, row.there, row.differs) for row in view.rows}
    assert by_field["Giá thấp nhất"] == ("12.50 USD", "50000 VND", True)
    assert by_field["Giá cao nhất"] == ("—", "80000 VND", True)

    _take(then, ENTRY_ENTITY, place.pk)
    restored = Place.objects.get(pk=place.pk)
    assert (restored.price_low, restored.price_high, restored.currency_id) == (
        50_000,
        80_000,
        vnd.pk,
    )


def test_taking_back_a_picture_restores_its_old_caption(
    settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.media.services import update_media

    configure_drive(settings, tmp_path / "drive", monkeypatch)
    story = make_fiction("Truyện ảnh cũ chú thích")
    [pic] = add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload("c.png", data=picture_bytes(color="red"))],
        caption="Bàn cạnh cửa sổ",
    )
    then = _backup()
    update_media(pic.pk, mode=PRIVATE, changes={"caption": "Góc khác"})
    assert Media.objects.get(pk=pic.pk).caption == "Góc khác"

    view = _one(then, MEDIA, pic.pk)
    by_field = {row.field: (row.here, row.there, row.differs) for row in view.rows}
    assert by_field["Chú thích"] == ("Góc khác", "Bàn cạnh cửa sổ", True)

    _take(then, MEDIA, pic.pk)
    assert Media.objects.get(pk=pic.pk).caption == "Bàn cạnh cửa sổ"
