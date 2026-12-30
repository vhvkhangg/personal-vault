"""Canary fixtures: the hidden records are the NSFW entries, with what belongs to them.

"PRIVATE" in this package means a record that PUBLIC mode hides, "PUBLIC" one it shows.
Every text field of a PRIVATE record contains `CANARY`, so any PUBLIC-mode response that
contains it has leaked. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.utils import timezone

from apps.assistant.adapters import pack
from apps.assistant.indexing import index_source
from apps.assistant.models import Chunk
from apps.assistant.tests.entries import leftover_chunk
from apps.collection.services import add_item, create_collection
from apps.collection.tests.factories import leftover_item
from apps.feed import selectors as feed_reads
from apps.feed import services as feed
from apps.feed.adapters import FetchAnswer
from apps.feed.tests.factories import FakeFetcher, FakePictures, rss, rss_item
from apps.fiction.models import Chapter, FictionFormat
from apps.fiction.services import add_chapter, create_fiction
from apps.film.models import Episode, FilmFormat, FilmStyle
from apps.film.services import add_episodes, create_film, update_episode, update_film
from apps.finance import mails as finance_mails
from apps.finance import recurring as finance_recurring
from apps.finance import services as finance
from apps.finance.adapters import RawMail
from apps.finance.models import (
    BankMail,
    Budget,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    Recurring,
    RepeatUnit,
    Wallet,
    WalletCheck,
    WalletType,
)
from apps.finance.tests.mail_samples import advertising_mail, mb_card_mail, momo_mail
from apps.knowledge.models import Note
from apps.knowledge.services import create_note, update_note
from apps.location.models import Province, Ward
from apps.location.services import create_place
from apps.media.models import Media
from apps.media.services import add_media, original_path, trash_media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.people.models import (
    Credit,
    CreditRole,
    FollowStatus,
    Person,
    PersonRole,
    Platform,
    RelationshipKind,
)
from apps.people.services import (
    AccountIdentity,
    PersonDetails,
    add_credit,
    add_decision,
    create_account,
    create_person,
    create_platform,
)
from apps.reader.models import Page
from apps.reader.scan_hooks import ScannedText
from apps.vault.models import (
    Country,
    Currency,
    Entry,
    NameLanguage,
    ProgressStatus,
    Tag,
    TagGroup,
    WorkArc,
)
from apps.vault.services import (
    NewName,
    WorkData,
    add_arc,
    add_name,
    create_group,
    create_tag,
    set_favorite,
    tag_entry,
    trash_entry,
)
from shared.clock import SystemClock
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind, RangeEnd
from tests.canary.testapp.apps import MARKABLE_KIND, PLAIN_KIND, UNKNOWN_KIND
from tests.canary.testapp.models import CanaryLine, CanaryNote

CANARY = "CANARY-PRIVATE"
CANARY_GMAIL_ADDRESS = "canary-bank@gmail.example"
# In the review of the normal story and the normal film: what the assistant must show in
# both modes, where it never shows the canary.
NORMAL_MARKER = "plainmarker"


@dataclass
class Fixtures:
    public_ids: list[UUID] = field(default_factory=list)
    private_ids: list[UUID] = field(default_factory=list)  # entries and child records
    # PRIVATE ids no endpoint takes (tag links): searched for in answers, never sent.
    secret_ids: list[UUID] = field(default_factory=list)
    private_names: list[str] = field(default_factory=list)  # for dedup/search bodies
    missing_id: UUID = field(default_factory=new_id)  # an id that matches nothing
    public_person: UUID | None = None  # one fixed PUBLIC person (a body's second id)
    purgeable_person: UUID | None = None  # a trashed PUBLIC person with PRIVATE links
    public_work: UUID | None = None  # one fixed PUBLIC story (a credit's work, a source)
    public_collection: UUID | None = None  # one fixed PUBLIC parent for item writes
    private_collection: UUID | None = None  # the live NSFW one
    public_filled: UUID | None = None  # a PUBLIC one that fills itself, by a PRIVATE tag
    public_wallet: UUID | None = None  # source for ledger writes with a second id
    public_recurring: UUID | None = None  # one waiting repeat with a look-alike and a past turn
    public_review_state: str = ""  # row token for public_recurring on today
    public_reopen_state: str = ""  # turn token for public_recurring 7 days ago
    public_waiting_mail: UUID | None = None  # one waiting bank mail (tail 4321)
    public_waiting_mail_state: str = ""  # row token for public_waiting_mail
    public_skipped_mail: UUID | None = None  # one skipped bank mail (reopenable)
    public_skipped_mail_state: str = ""  # settled token for public_skipped_mail
    feed_fetcher: FakeFetcher = field(default_factory=FakeFetcher)
    picture_fetcher: FakePictures = field(default_factory=FakePictures)
    # Probe ids by target, worked out once while every fixture exists (the differential
    # check deletes the PRIVATE ones and must send the same requests again).
    probe_ids: dict[tuple[str, ...], list[UUID]] = field(default_factory=dict)


def _note(
    fixtures: Fixtures,
    *,
    private: bool,
    body: str = "synthetic body",
    alias: str | None = None,
    **entry_fields: object,
) -> CanaryNote:
    marker = f" {CANARY}" if private else ""
    number = len(fixtures.public_ids) + len(fixtures.private_ids)  # distinct names
    note = CanaryNote.objects.create(
        title=f"synthetic note {number}{marker}", body=f"{body}{marker}", **entry_fields
    )
    line = CanaryLine.objects.create(entry=note, text=f"synthetic line{marker}")
    # Names go through the vault service, like every module's create path will.
    name = add_name(
        note.pk,
        mode=PrivacyMode.PRIVATE,
        text=note.title,
        language=NameLanguage.EN,
        primary=True,
        now=SystemClock().now(),
    )
    # Guard the fixture itself: the canary must sit exactly on the PRIVATE records.
    assert note.nsfw is private, entry_fields
    ids = [note.pk, line.pk, name.pk]
    texts = [note.title]
    if alias is not None:  # a CJK alias exercises the substring/trigram path
        extra = add_name(
            note.pk,
            mode=PrivacyMode.PRIVATE,
            text=alias,
            language=NameLanguage.ZH,
            primary=False,
            now=SystemClock().now(),
        )
        ids.append(extra.pk)
        texts.append(alias)
    (fixtures.private_ids if private else fixtures.public_ids).extend(ids)
    if private:
        fixtures.private_names.extend(texts)
    return note


def build_fixtures() -> Fixtures:
    fixtures = Fixtures()
    # PUBLIC: a kind that may be NSFW, one that may not, and one nobody registered.
    _note(fixtures, private=False, kind=MARKABLE_KIND, alias="花园日记")
    _note(fixtures, private=False, kind=PLAIN_KIND)
    _note(fixtures, private=False, kind=UNKNOWN_KIND)
    # PRIVATE: only the mark hides. A row can carry it whatever its kind says (received
    # from the other machine), and it hides there too.
    _note(fixtures, private=True, kind=MARKABLE_KIND, nsfw=True)
    hidden_entry = _note(  # competes with the PUBLIC "花园日记" in the trigram path
        fixtures, private=True, kind=MARKABLE_KIND, nsfw=True, alias="花园日落"
    )
    _note(fixtures, private=True, kind=PLAIN_KIND, nsfw=True, alias="秘密")  # 2 characters
    _note(fixtures, private=True, kind=UNKNOWN_KIND, nsfw=True, alias="秘密花园")  # 4 characters
    # Trashed notes, with their names and tags: one PUBLIC and one PRIVATE.
    to_trash = [
        _note(fixtures, private=False, kind=MARKABLE_KIND),
        _note(fixtures, private=True, kind=MARKABLE_KIND, nsfw=True),
    ]
    entries_to_trash = (
        _stories(fixtures)
        + _films(fixtures)
        + _people(fixtures)
        + _accounts(fixtures)
        + _wallets(fixtures)
        + _knowledge_notes(fixtures)
    )
    _credits(fixtures)
    _categories(fixtures)
    _ledger(fixtures)
    entries_to_trash += _collections(
        fixtures, hidden_entry=hidden_entry.pk, trashed_entry=to_trash[0].pk
    )
    _filled_collections(fixtures)
    _media(fixtures, hidden_entry=hidden_entry.pk, trashed_entry=to_trash[0].pk)
    _note_pictures(fixtures)
    _places(fixtures)
    _feeds(fixtures)
    _reader_pages(fixtures)
    _tag_entries(fixtures)
    for entry_id in entries_to_trash:
        trash_entry(entry_id, mode=PrivacyMode.PRIVATE, now=SystemClock().now())
    for note in to_trash:
        trash_entry(note.pk, mode=PrivacyMode.PRIVATE, now=SystemClock().now())
    _received_trashed_wallet_ledger(fixtures)
    _leftover_chunks(fixtures)
    return fixtures


def _leftover_chunks(fixtures: Fixtures) -> None:
    """An NSFW entry has no chunk. These two stand for ones its index step failed to drop:
    no answer may show them, count them or rank by them. Planted last, as an index step
    would drop them again.

    For "quartz", word ranks are Quartz mineral, Gravel, Slate. The visible vectors put
    Slate ahead in fusion. The leftover ones would push both down enough for Gravel to win,
    even if a later filter hid the hits."""
    hidden = Entry.objects.filter(pk__in=fixtures.private_ids, deleted_at__isnull=True)
    assert not Chunk.objects.filter(page_id__in=fixtures.private_ids).exists()
    for kind in ("fiction.fiction", "film.film"):
        row = hidden.filter(kind=kind).order_by("pk")[0]
        body = f"quartz reticentname reticentreview Beside {CANARY}"
        leftover_chunk(row, body, vector=[1.0, 0.0])


def _reader_pages(fixtures: Fixtures) -> None:
    """A Reader page is never NSFW."""
    now = SystemClock().now()
    public = Page.objects.create(
        source="ideaverse",
        path="Reader sample.md",
        title="Reader sample",
        folder="CORE",
        position=1,
        size=10,
        modified_at=now,
        scanned_at=now,
        html="<p>Visible sample</p>",
    )
    fixtures.public_ids.append(public.pk)
    index_source(
        "ideaverse",
        [
            ScannedText(
                public.pk,
                public.title,
                "# Quartz mineral\nquartz\n# Gravel\nquartz quartz\n# Slate\nquartz elsewhere",
            )
        ],
    )
    for heading, vector in ((2, [0.0, 1.0]), (3, [0.6, 0.8])):
        Chunk.objects.filter(page_id=public.pk, heading=heading).update(
            vector=pack(vector), vector_model=settings.EMBED_MODEL
        )


def _feeds(fixtures: Fixtures) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    for index in range(3):
        url = f"https://canary-feed.test/{index}/rss"
        source = feed.create_source(
            mode=mode, now=now, names=[NewName(f"Synthetic RSS {index}", NameLanguage.EN)], url=url
        )
        saved = feed.create_article(
            mode=mode, now=now,
            names=[NewName(f"Synthetic saved article {index}", NameLanguage.EN)],
            # One saved copy has the link of a new item.
            url=f"https://feed-items.test/{'0/new' if index == 1 else f'{index}/saved'}",
            summary=f"Synthetic feed summary {index}",
        )  # fmt: skip
        item = rss_item(
            "item", title=f"Synthetic feed item {index}",
            summary=f"Synthetic item summary {index}", url=f"https://feed-items.test/{index}/new",
            picture=f"https://feed-items.test/{index}/new.png",
        )  # fmt: skip
        fixtures.picture_fetcher.answers[f"https://feed-items.test/{index}/new.png"] = (
            picture_bytes()
        )
        fixtures.feed_fetcher.answers[url] = FetchAnswer(200, rss(item))
        for entry in (source, saved):
            fixtures.public_ids.extend([entry.pk, *entry.names.values_list("pk", flat=True)])
            if index:
                set_favorite(entry.pk, mode=mode, now=now, favorite=True)
    feed.fetch_sources([], mode=mode, now=now, fetcher=fixtures.feed_fetcher)
    fixtures.feed_fetcher.answers["https://canary-feed.test/2/rss"] = FetchAnswer(403)
    fixtures.public_ids.extend(feed_reads.list_items(mode=mode).values_list("pk", flat=True))


def _places(fixtures: Fixtures) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    ward = Ward.objects.get(province__code="68", name="Phường Xuân Hương - Đà Lạt")
    for code, coordinates in (
        ("79", "10.772300, 106.698000"),
        ("68", "11.930501, 108.447901"),
        (None, "35.689502, 139.691702"),
    ):
        name = f"Synthetic place {code or 'abroad'}"
        place = create_place(
            mode=mode, now=now, names=[NewName(name, NameLanguage.EN)],
            fields={
                "street": "Synthetic street",
                "review": "Synthetic review",
                "coordinates": coordinates,
                "place_type": "food",
                "status": "visited",
                "last_visited_on": "05/2025",
                "price": "50.000 - 80.000" if code else "12.50",
                "currency": None if code else Currency.objects.get(code="USD").pk,
                "province": Province.objects.get(code=code).pk if code else None,
                "ward": ward.pk if code == "68" else None,
                "country": Country.objects.get(code="JP").pk if not code else None,
            },
        )  # fmt: skip
        fixtures.public_ids.extend([place.pk, *place.names.values_list("pk", flat=True)])


def _media(fixtures: Fixtures, *, hidden_entry: UUID, trashed_entry: UUID) -> None:
    """A picture is hidden when its entry is: NSFW, or in the trash."""
    now = SystemClock().now()
    public_entry = fixtures.public_ids[0]
    for entry, data, in_trash, caption in (
        (public_entry, picture_bytes(), False, "Bàn cạnh cửa sổ"),
        (public_entry, picture_bytes(color="yellow"), False, "Góc ban công"),
        (public_entry, picture_bytes(color="purple"), True, "Ảnh đã bỏ"),
        (hidden_entry, private_picture(), False, f"Chú thích {CANARY}"),
        (hidden_entry, private_picture(color="purple"), True, f"Thùng rác {CANARY}"),
        (trashed_entry, private_picture(), False, f"Mục xóa {CANARY}"),
        (trashed_entry, private_picture(color="blue"), False, f"Mục xóa phụ {CANARY}"),
    ):
        [row] = add_media(
            entry, mode=PrivacyMode.PRIVATE, files=[upload(data=data)], caption=caption, now=now
        )
        if in_trash:
            trash_media(row.pk, mode=PrivacyMode.PRIVATE, now=now)
        if in_trash or entry == hidden_entry:
            # So that "Kiểm tra ảnh" has lines: of each NSFW picture, and of the normal one in the
            # trash, whose original is served to nobody. Those of the normal entry in the trash
            # keep their files: that page alone shows them, by design.
            (Path(settings.SYNC_DIR or "") / "PV-Media" / original_path(row)).unlink()
        ids = fixtures.public_ids if entry == public_entry else fixtures.private_ids
        ids.append(row.pk)


def _note_pictures(fixtures: Fixtures) -> None:
    """A note with a picture of its own in its text, and the code of every hidden picture."""
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    note = Note.objects.get(names__text="Synthetic kitchen note plain")
    [own] = add_media(
        note.pk,
        mode=mode,
        files=[upload(data=picture_bytes(color="orange"))],
        caption="Phin",
        now=now,
    )
    fixtures.public_ids.append(own.pk)
    pictures = Media.objects.filter(pk__in=[own.pk, *fixtures.private_ids]).order_by("pk")
    codes = "\n\n".join(f"![](anh:{picture.pk.hex[-12:]})" for picture in pictures)
    update_note(note.pk, mode=mode, now=now, changes={"body": f"{note.body}\n\n{codes}"})


def _collections(fixtures: Fixtures, *, hidden_entry: UUID, trashed_entry: UUID) -> list[UUID]:
    """Two normal collections and two NSFW ones, one of these for the trash, each holding
    entries of its own kind; and in every live one a mixed item, as two machines leave it,
    which no mode shows. Returns the ids to trash."""
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    made = []
    for name, nsfw in (
        ("Synthetic winter collection", False),
        ("Synthetic second winter collection", False),
        (f"Synthetic third winter collection {CANARY}", True),
        (f"Synthetic trashed winter collection {CANARY}", True),
    ):
        marker = f" {CANARY}" if nsfw else ""
        row = create_collection(
            mode=mode,
            now=now,
            names=[NewName(name, NameLanguage.EN)],
            description=f"synthetic winter anthology{marker}",
            nsfw=nsfw,
        )
        set_favorite(row.pk, mode=mode, now=now, favorite=True)
        ids = [row.pk, *row.names.values_list("pk", flat=True)]
        (fixtures.private_ids if nsfw else fixtures.public_ids).extend(ids)
        if nsfw:
            fixtures.private_names.append(name)
        made.append(row)
    first, second, hidden, trashed = made
    fixtures.public_collection, fixtures.private_collection = first.pk, hidden.pk
    visible = fixtures.public_ids[0]
    assert fixtures.public_person is not None
    for row, entry_id in (
        (first, visible),
        (first, hidden_entry),  # mixed
        (first, fixtures.public_person),
        (first, trashed_entry),
        (second, visible),
        (second, hidden_entry),  # mixed
        (hidden, hidden_entry),
        (hidden, visible),  # mixed
        (hidden, fixtures.public_person),  # mixed, on an entry that has an admin page
        (trashed, hidden_entry),
    ):
        entry = Entry.objects.get(pk=entry_id)
        private = row.nsfw or entry.nsfw
        note = f"synthetic item note {CANARY}" if private else "synthetic item note"
        if row.nsfw == entry.nsfw:
            item = add_item(row.pk, mode=mode, entry_id=entry_id, note=note)
        else:
            item = leftover_item(row, entry, note=note, position=2)
        (fixtures.private_ids if private else fixtures.public_ids).append(item.pk)
    return [trashed.pk]


def _filled_collections(fixtures: Fixtures) -> None:
    """Two that fill themselves by the same conditions, which normal and NSFW stories and films
    meet: the normal one shows and counts only the normal ones, with the PIN too."""
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    for name, nsfw in (
        ("Synthetic filled collection", False),
        (f"Synthetic second filled collection {CANARY}", True),
    ):
        row = create_collection(
            mode=mode,
            now=now,
            names=[NewName(name, NameLanguage.EN)],
            nsfw=nsfw,
            rule={"kinds": ["fiction.fiction", "film.film"], "order": "newest"},
        )
        ids = [row.pk, *row.names.values_list("pk", flat=True)]
        (fixtures.private_ids if nsfw else fixtures.public_ids).extend(ids)
        if nsfw:
            fixtures.private_names.append(name)


def _knowledge_notes(fixtures: Fixtures) -> list[UUID]:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    # A hidden story has the words of a link as a name: the link must never find it.
    words = "Synthetic linked words"
    story = Entry.objects.filter(pk__in=fixtures.private_ids, kind="fiction.fiction").earliest("id")
    same_words = add_name(
        story.pk, mode=mode, text=words, language=NameLanguage.EN, primary=False, now=now
    )
    fixtures.private_ids.append(same_words.pk)
    made = []
    for label in ("plain", "aliased", "trashed"):
        names = [NewName(f"Synthetic kitchen note {label}", NameLanguage.EN)]
        body = "synthetic kitchen guide"
        if label == "aliased":
            names.append(NewName("Sổ pha chế thử", NameLanguage.VI))
            body += f" after [[Synthetic kitchen note plain]] and [[{words}]]"
        note = create_note(mode=mode, now=now, names=names, body=body)
        set_favorite(note.pk, mode=mode, now=now, favorite=True)
        fixtures.public_ids.extend([note.pk, *note.names.values_list("pk", flat=True)])
        made.append(note.pk)
    return made[-1:]


def _tag_entries(fixtures: Fixtures) -> None:
    """Tag the fixture entries, including Feed, with a shared tag and two PRIVATE tags."""
    group = create_group(mode=PrivacyMode.PRIVATE, name=f"Group {CANARY}")
    secret = create_tag(group.pk, mode=PrivacyMode.PRIVATE, name=f"Secret {CANARY}")
    shared = Tag.objects.get(name="Cổ Trang")
    beside = create_tag(shared.group_id, mode=PrivacyMode.PRIVATE, name=f"Beside {CANARY}")
    fixtures.private_ids.extend([group.pk, secret.pk, beside.pk])
    fixtures.private_names.append(secret.name)  # searched and dedup-checked like a name
    fixtures.public_ids.append(shared.pk)
    now = SystemClock().now()
    for entry in Entry.objects.filter(pk__in=fixtures.private_ids):
        for tag in (secret, beside, shared):
            link = tag_entry(entry.pk, tag.pk, mode=PrivacyMode.PRIVATE, now=now)
            fixtures.secret_ids.append(link.pk)
    for entry in Entry.objects.filter(pk__in=fixtures.public_ids):
        tag_entry(entry.pk, shared.pk, mode=PrivacyMode.PRIVATE, now=now)
    _filled_by_a_secret_tag(fixtures, secret.pk)


def _filled_by_a_secret_tag(fixtures: Fixtures, secret: UUID) -> None:
    """A normal collection whose conditions name a tag that is only on NSFW entries: without the
    PIN it is empty and nothing says which tag; with it, every normal story is in it."""
    row = create_collection(
        mode=PrivacyMode.PRIVATE,
        now=SystemClock().now(),
        names=[NewName("Synthetic filled collection by tag", NameLanguage.EN)],
        rule={"kinds": ["fiction.fiction"], "without_tags": [str(secret)]},
    )
    fixtures.public_filled = row.pk
    fixtures.public_ids.extend([row.pk, *row.names.values_list("pk", flat=True)])


def _stories(fixtures: Fixtures) -> list[UUID]:
    """Stories (fiction): one PUBLIC, and PRIVATE ones with the canary in every text field
    (names, authors, review). One PRIVATE story is a comic in progress from Vietnam (the
    filters), one goes to the trash. Returns the ids to trash."""
    now = SystemClock().now()
    vietnam = Country.objects.get(code="VN")
    to_trash = []
    for private, comic, trashed in (
        (False, False, False),
        (True, True, False),
        (True, False, False),
        (True, False, True),
    ):
        marker = f" {CANARY}" if private else ""
        number = len(fixtures.public_ids) + len(fixtures.private_ids)
        title = f"synthetic story {number}{marker}" + (" reticentname" if private else "")
        story = create_fiction(
            mode=PrivacyMode.PRIVATE,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            format=FictionFormat.COMIC if comic else FictionFormat.TEXT,
            chapter_count=10,
            progress=Place(0, PlaceKind.CHAPTER, Decimal("1")),
            work=WorkData(
                review=f"synthetic review{marker} "
                + ("reticentreview" if private else NORMAL_MARKER),
                summary=f"synthetic story summary{marker}",
                ideas=f"synthetic story ideas{marker}",
                status=ProgressStatus.IN_PROGRESS if comic else None,
                country_id=vietnam.pk if comic else None,
            ),
            nsfw=private,
        )
        if private:
            alias = f"synthetic story alias {number}{marker}"
            add_name(
                story.pk, mode=PrivacyMode.PRIVATE, text=alias, language=NameLanguage.EN,
                primary=False, now=now,
            )  # fmt: skip
        chapter = add_chapter(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            number=Decimal("2"),
            title=f"synthetic chapter title{marker}",
            marked=True,
            note=f"synthetic chapter note{marker}",
            summary=f"synthetic chapter summary{marker}",
        )
        arc = add_arc(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            name=f"synthetic story arc{marker}",
            first=RangeEnd(None, Decimal("1")),
            last=RangeEnd(None, Decimal("5")),
            summary=f"synthetic story arc summary{marker}",
        )
        if trashed:
            to_trash.append(story.pk)
        ids = [
            story.pk,
            *Entry.objects.get(pk=story.pk).names.values_list("pk", flat=True),
            chapter.pk,
            arc.pk,
        ]
        (fixtures.private_ids if private else fixtures.public_ids).extend(ids)
        if private:
            fixtures.private_names.append(title)
    return to_trash


def _films(fixtures: Fixtures) -> list[UUID]:
    """Films: one PUBLIC, and PRIVATE ones with the canary in every text field (names,
    review, episode titles). One PRIVATE film is an animated series from Japan in progress
    (the filters), one goes to the trash. Each has two episodes. Returns the ids to trash."""
    now = SystemClock().now()
    japan = Country.objects.get(code="JP")
    private_mode = PrivacyMode.PRIVATE
    to_trash = []
    for private, anime, trashed in (
        (False, False, False),
        (True, True, False),
        (True, False, False),
        (True, False, True),
    ):
        marker = f" {CANARY}" if private else ""
        number = len(fixtures.public_ids) + len(fixtures.private_ids)
        title = f"synthetic film {number}{marker}" + (" reticentname" if private else "")
        film = create_film(
            mode=private_mode,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            format=FilmFormat.SERIES if anime else FilmFormat.MOVIE,
            style=FilmStyle.ANIMATION if anime else FilmStyle.LIVE_ACTION,
            work=WorkData(
                review=f"synthetic film review{marker} "
                + ("reticentreview" if private else NORMAL_MARKER),
                summary=f"synthetic film summary{marker}",
                ideas=f"synthetic film ideas{marker}",
                status=ProgressStatus.IN_PROGRESS if anime else None,
                country_id=japan.pk if anime else None,
            ),
            nsfw=private,
        )
        if private:
            alias = f"synthetic film alias {number}{marker}"
            add_name(
                film.pk, mode=private_mode, text=alias, language=NameLanguage.EN, primary=False,
                now=now,
            )  # fmt: skip
        episodes = add_episodes(film.pk, mode=private_mode, season=1, first=1, last=2)
        for episode in episodes:
            update_episode(
                episode.pk,
                mode=private_mode,
                changes={
                    "title": f"synthetic episode{marker}",
                    "note": f"synthetic episode note{marker}",
                    "summary": f"synthetic episode summary{marker}",
                },
            )
        arc = add_arc(
            film.pk,
            mode=private_mode,
            name=f"synthetic film arc{marker}",
            first=RangeEnd(1, Decimal("1")),
            last=RangeEnd(1, Decimal("2")),
            summary=f"synthetic film arc summary{marker}",
        )
        if trashed:
            to_trash.append(film.pk)
        names = Entry.objects.get(pk=film.pk).names.values_list("pk", flat=True)
        episode_ids = Episode.objects.filter(film=film).values_list("pk", flat=True)
        (fixtures.private_ids if private else fixtures.public_ids).extend(
            [film.pk, *names, *episode_ids, arc.pk]
        )
        if private:
            fixtures.private_names.append(title)
    return to_trash


def _people(fixtures: Fixtures) -> list[UUID]:
    """People: PUBLIC ones (a creator, a public figure, an acquaintance) and a PRIVATE one
    of every role, one of each trashed; with relationships and relationship notes. The
    canary is in every PRIVATE name, note and relationship note. Returns the ids to trash."""
    now = SystemClock().now()
    japan = Country.objects.get(code="JP")
    mode = PrivacyMode.PRIVATE
    made = []
    for private, role, trashed, kinds, lost in (
        (False, PersonRole.CREATOR, False, (), False),
        (False, PersonRole.PUBLIC_FIGURE, False, (), False),
        (False, PersonRole.ACQUAINTANCE, False, (RelationshipKind.FRIEND,), True),
        (
            True,
            PersonRole.ACQUAINTANCE,
            False,
            (RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE),
            True,
        ),
        (True, PersonRole.ME, False, (), False),
        (True, PersonRole.CREATOR, False, (), False),
        (True, PersonRole.PUBLIC_FIGURE, False, (RelationshipKind.FAMILY,), False),
        (True, PersonRole.ACQUAINTANCE, True, (RelationshipKind.FRIEND,), True),
        (False, PersonRole.CREATOR, True, (), False),  # purged in PUBLIC mode with its credits
    ):
        marker = f" {CANARY}" if private else ""
        number = len(fixtures.public_ids) + len(fixtures.private_ids)
        title = f"synthetic person {number}{marker}"
        rel_note = "" if role == PersonRole.ME else f"synthetic relationship note{marker}"
        person = create_person(
            mode=mode,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            role=role,
            details=PersonDetails(
                relationships=kinds,
                relationship_note=rel_note,
                lost_contact=lost,
                country_id=japan.pk,
                note=f"synthetic person note{marker}",
            ),
            nsfw=private,
        )
        if private:
            alias = f"synthetic person alias {number}{marker}"
            add_name(
                person.pk, mode=mode, text=alias, language=NameLanguage.EN, primary=False, now=now
            )
            fixtures.private_names.append(title)
        names = Entry.objects.get(pk=person.pk).names.values_list("pk", flat=True)
        rels = person.relationships.values_list("pk", flat=True)
        (fixtures.private_ids if private else fixtures.public_ids).extend(
            [person.pk, *names, *rels]
        )
        made.append((person, private, trashed))
    public = [p for p, private, trashed in made if not (private or trashed)]
    trashed_public = next(p for p, private, trashed in made if trashed and not private)
    fixtures.public_person = public[0].pk
    fixtures.purgeable_person = trashed_public.pk
    return [p.pk for p, _, trashed in made if trashed]


# A fixed external id on a PRIVATE account: the clash probe sends it.
PRIVATE_EXTERNAL_ID = f"{CANARY}-EXT"
TRASHED_EXTERNAL_ID = f"{CANARY}-TRASHED-EXT"  # a hidden account in the trash
# A digits-only id on a PRIVATE Facebook account: the quick-check profile.php?id= probe sends it.
PRIVATE_FACEBOOK_ID = "1000999888777"
# The same PRIVATE account's handle and link: the quick check probes paste them.
PRIVATE_HANDLE = f"{CANARY}-handle"
PRIVATE_LINK = f"https://example.com/@{CANARY}-link"
# A PRIVATE YouTube /watch?v= link with capitals: quick check matches exact case only.
PRIVATE_YOUTUBE_VIDEO = f"https://www.youtube.com/watch?v={CANARY}-AbC"


def _accounts(fixtures: Fixtures) -> list[UUID]:
    """Accounts: PUBLIC ones (one of a PRIVATE person) and PRIVATE ones, one trashed, one
    held by the PUBLIC person that gets purged; the canary in every PRIVATE name, handle,
    id, link and note. A platform the owner added, used only by a PRIVATE account: a
    platform is never hidden. Returns the ids to trash."""
    now = SystemClock().now()
    mode = PrivacyMode.PRIVATE
    added_platform = create_platform(name="Synthetic added platform")
    fixtures.public_ids.append(added_platform.pk)
    tiktok = Platform.objects.get(name="TikTok")
    facebook = Platform.objects.get(name="Facebook")
    hidden_person = Person.objects.filter(
        pk__in=fixtures.private_ids, role=PersonRole.ACQUAINTANCE
    ).first()
    assert hidden_person is not None
    to_trash: list[UUID] = []
    for private, platform, holder, trashed in (
        (False, tiktok, None, False),
        (False, tiktok, hidden_person.pk, False),  # its person never shows in PUBLIC
        (True, added_platform, None, False),
        (True, tiktok, fixtures.purgeable_person, False),
        (True, facebook, hidden_person.pk, False),
        (True, tiktok, None, True),
    ):
        marker = f" {CANARY}" if private else ""
        number = len(fixtures.public_ids) + len(fixtures.private_ids)
        title = f"synthetic account {number}{marker}"
        clash = private and not to_trash and platform == tiktok and holder is not None
        if platform == facebook:
            identity = AccountIdentity(external_id=PRIVATE_FACEBOOK_ID)
        else:
            identity = AccountIdentity(
                handle=PRIVATE_HANDLE if clash else f"synthetic_handle_{number}{marker}",
                external_id=(
                    PRIVATE_EXTERNAL_ID
                    if clash
                    else TRASHED_EXTERNAL_ID
                    if trashed
                    else f"synthetic-id-{number}{marker}"
                ),
                url=(
                    PRIVATE_LINK
                    if clash
                    else PRIVATE_YOUTUBE_VIDEO
                    if platform == added_platform
                    else f"https://example.com/{number}{marker}"
                ),
            )
        account = create_account(
            mode=mode,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            platform_id=platform.pk,
            identity=identity,
            person_id=holder,
            note=f"synthetic account note{marker}",
            nsfw=private,
        )
        decisions = [
            add_decision(
                account.pk, mode=mode, now=now, status=status,
                reason=f"synthetic reason{marker}", seen_at=f"synthetic place{marker}",
            ).pk
            # A PRIVATE account's current decision is one no PUBLIC account has, so a
            # current-decision leak would show on PUBLIC rows and in the status filter.
            for status in (
                (FollowStatus.CONSIDERING, FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED)
                if private else (FollowStatus.CONSIDERING, FollowStatus.FOLLOWED)
            )
        ]  # fmt: skip
        if trashed:
            to_trash.append(account.pk)
        names = Entry.objects.get(pk=account.pk).names.values_list("pk", flat=True)
        (fixtures.private_ids if private else fixtures.public_ids).extend(
            [account.pk, *names, *decisions]
        )
        if private:
            fixtures.private_names.append(title)
    return to_trash


def _credits(fixtures: Fixtures) -> None:
    """Credits public-public, PUBLIC work-PRIVATE person, PRIVATE work-PUBLIC person and
    one with a trashed end, the canary in the characters of hidden ones; films adapted
    from a PUBLIC, a PRIVATE and a trashed story (docs/modules/people.md → Slice 5)."""
    now = SystemClock().now()
    mode = PrivacyMode.PRIVATE
    entries = Entry.objects.order_by("pk")

    def first(ids: list[UUID], kind: str, **more: object) -> UUID:
        found = entries.filter(pk__in=ids, kind=kind, **more).values_list("pk", flat=True)
        return found[0]

    story, film = (
        first(fixtures.public_ids, "fiction.fiction"),
        first(fixtures.public_ids, "film.film"),
    )
    hidden_story = first(fixtures.private_ids, "fiction.fiction")
    hidden_film = first(fixtures.private_ids, "film.film")  # for the filters of the section
    trashed_story = entries.filter(pk__in=fixtures.private_ids, kind="fiction.fiction").values_list(
        "pk", flat=True
    )[2]  # the NSFW one that goes to the trash
    creator = fixtures.public_person
    star = first(fixtures.public_ids, "people.person", person__role=PersonRole.PUBLIC_FIGURE)
    friend = first(fixtures.private_ids, "people.person", person__role=PersonRole.ACQUAINTANCE)
    assert creator is not None
    assert fixtures.purgeable_person is not None
    fixtures.public_work = story
    for work, person, role, private in (
        (story, creator, CreditRole.AUTHOR, False),
        (film, star, CreditRole.ACTOR, False),
        (story, friend, CreditRole.AUTHOR, True),
        (story, friend, CreditRole.ARTIST, True),
        (film, friend, CreditRole.DIRECTOR, True),
        (film, friend, CreditRole.ACTOR, True),
        (hidden_story, creator, CreditRole.AUTHOR, True),
        (hidden_film, creator, CreditRole.DIRECTOR, True),
        (film, fixtures.purgeable_person, CreditRole.DIRECTOR, True),  # a trashed end
        (hidden_story, fixtures.purgeable_person, CreditRole.ARTIST, True),  # trashed normal + NSFW
    ):
        marker = f" {CANARY}" if private else ""
        character = f"synthetic character{marker}" if role == CreditRole.ACTOR else ""
        made = add_credit(work, mode=mode, person_id=person, role=role, character=character)
        (fixtures.private_ids if private else fixtures.public_ids).append(made.pk)
    for adapted_id in (film, hidden_film):
        update_film(adapted_id, mode=mode, now=now, changes={"adapted_from": hidden_story})
    for number, source in enumerate((story, trashed_story)):
        adapted = create_film(
            mode=mode, now=now, format=FilmFormat.MOVIE, style=FilmStyle.LIVE_ACTION,
            names=[NewName(f"synthetic adapted film {number}", NameLanguage.VI)],
            adapted_from=source,
        )  # fmt: skip
        names = Entry.objects.get(pk=adapted.pk).names.values_list("pk", flat=True)
        fixtures.public_ids.extend([adapted.pk, *names])


def _wallets(fixtures: Fixtures) -> list[UUID]:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    prev_month_day = timezone.localdate(now).replace(day=1) - timedelta(days=1)
    vnd, usd = Currency.objects.get(code="VND"), Currency.objects.get(code="USD")
    trashed = []
    for wallet_type in WalletType:
        currency = usd if wallet_type is WalletType.SAVINGS else vnd
        wallet = finance.create_wallet(
            mode=mode, now=now, names=[NewName(f"Synthetic {wallet_type}", NameLanguage.EN)],
            wallet_type=wallet_type, currency_id=currency.pk,
            opening_balance='73000',
            opened_on=prev_month_day,
            note='synthetic wallet reserve',
            mail_tails="momo" if wallet_type is WalletType.E_WALLET else "",
        )  # fmt: skip
        fixtures.public_ids.extend([wallet.pk, *wallet.names.values_list("pk", flat=True)])
        if wallet_type is WalletType.OTHER:
            trashed.append(wallet.pk)
    return trashed


def _categories(fixtures: Fixtures) -> None:
    fixtures.public_ids.extend(Category.objects.filter(seeded=True).values_list("pk", flat=True))
    for flow in CategoryFlow:
        parent = finance.create_category(name=f"Synthetic {flow}", flow=flow)
        child = finance.create_category(name="Synthetic child", flow=flow, parent_id=parent.pk)
        fixtures.public_ids.extend([parent.pk, child.pk])


def _ledger(fixtures: Fixtures) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    prev_month_day = timezone.localdate(now).replace(day=1) - timedelta(days=1)
    wallets = {wallet.wallet_type: wallet for wallet in Wallet.objects.all()}
    cash, bank, e_wallet, usd = (
        wallets[kind]
        for kind in (WalletType.CASH, WalletType.BANK, WalletType.E_WALLET, WalletType.SAVINGS)
    )
    expense = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Synthetic child")
    income = Category.objects.get(flow=CategoryFlow.INCOME, name="Synthetic child")
    rows = [
        finance.create_ledger_entry(
            mode=mode,
            now=now,
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=expense.pk,
            amount="45000",
            note="Synthetic expense",
        )
        for wallet in (cash, bank)
    ]
    rows.extend(
        [
            finance.create_ledger_entry(
                mode=mode,
                now=now,
                flow=LedgerFlow.EXPENSE,
                wallet_id=e_wallet.pk,
                category_id=expense.pk,
                amount="50000",
                occurred_on=prev_month_day,
                note="Synthetic previous month expense",
            ),
            finance.create_ledger_entry(
                mode=mode,
                now=now,
                flow=LedgerFlow.EXPENSE,
                wallet_id=cash.pk,
                category_id=expense.pk,
                amount="45000",
                note="Synthetic expense repeat",
            ),
            finance.create_ledger_entry(
                mode=mode,
                now=now,
                flow=LedgerFlow.INCOME,
                wallet_id=cash.pk,
                category_id=income.pk,
                amount="20000000",
                note="Synthetic income",
            ),
            finance.create_ledger_entry(
                mode=mode,
                now=now,
                flow=LedgerFlow.TRANSFER,
                wallet_id=usd.pk,
                to_wallet_id=cash.pk,
                amount="100",
                to_amount="2540000",
                note="Synthetic conversion",
            ),
        ]
    )
    # Cash visible balance is 73000 - 45000 - 45000 + 20000000 + 2540000 = 22523000;
    # 22478000 is off by -45000 so bank's 45000 expense is returned as an `other_wallet` hint.
    check = finance.create_wallet_check(cash.pk, mode=mode, now=now, balance="22478000")
    this_month = timezone.localdate(now).replace(day=1)
    vnd = Currency.objects.get(code="VND")
    finance.set_budgets(
        mode=mode,
        now=now,
        month=this_month,
        currency_id=vnd.pk,
        amounts={expense.pk: "100000"},
        only_this_month=False,
    )
    budget = Budget.objects.get(category=expense, currency=vnd, month=this_month)
    today = timezone.localdate(now)
    week_ago = today - timedelta(days=7)
    repeat = finance.create_recurring(
        mode=mode,
        now=now - timedelta(days=7),
        name="Synthetic repeat",
        flow=LedgerFlow.EXPENSE,
        wallet_id=cash.pk,
        category_id=expense.pk,
        amount="45000",
        unit=RepeatUnit.WEEK,
        every=1,
        first_on=week_ago,
    )
    past_turn = finance.skip_turn(repeat.pk, week_ago, mode=mode, now=now)
    finance.take_mails(
        [
            RawMail(
                "canarymail1",
                now,
                mb_card_mail(
                    occurred=f"{today:%Y-%m-%d} 08:30:00",
                    card="400000....4321",
                    payee="Synthetic cafe",
                ),
            ),
            RawMail(
                "canarymail2",
                now,
                momo_mail(
                    occurred=f"{today:%Y-%m-%d} 09:00:00",
                    amount="17.000",
                    payee="Synthetic mail shop",
                    reference="CANARYMOMO1",
                    paid_from="Ví MoMo",
                ),
            ),
            RawMail(
                "canarymail3",
                now,
                mb_card_mail(
                    occurred=f"{today:%Y-%m-%d} 08:45:00",
                    card="400000....4321",
                    payee="Synthetic skipped shop",
                ),
            ),
            RawMail(
                "canarymail4",
                now,
                advertising_mail(subject="Synthetic bank notice"),
            ),
        ],
        mailbox=finance.mailbox_of(CANARY_GMAIL_ADDRESS),
        now=now,
    )
    mail_category = finance.create_category(name="Synthetic mail", flow=CategoryFlow.EXPENSE)
    bank_mail = BankMail.objects.get(message_id="canarymail1")
    entered_mail = BankMail.objects.get(message_id="canarymail2")
    skipped_mail = BankMail.objects.get(message_id="canarymail3")
    other_mail = BankMail.objects.get(message_id="canarymail4")
    mail_entry = finance.enter_mail(
        entered_mail.pk,
        mode=mode,
        now=now,
        values={"flow": LedgerFlow.EXPENSE, "category": mail_category.pk},
        remember=True,
        expected_state=None,
    )
    skipped_mail = finance.skip_mail(skipped_mail.pk, mode=mode)
    review_state = finance_recurring.waiting_row_state(
        repeat.pk, today, mode=PrivacyMode.PUBLIC, today=today
    )
    assert review_state is not None
    reopen_state = finance_recurring.row_state(repeat, week_ago, turn=past_turn, look_alike=None)
    waiting_mail_state = finance_mails.waiting_row_state(bank_mail.pk, mode=PrivacyMode.PUBLIC)
    assert waiting_mail_state is not None
    skipped_mail_state = finance_mails.settled_mail_state(skipped_mail)
    fixtures.public_wallet = cash.pk
    fixtures.public_recurring = repeat.pk
    fixtures.public_review_state = review_state
    fixtures.public_reopen_state = reopen_state
    fixtures.public_waiting_mail = bank_mail.pk
    fixtures.public_waiting_mail_state = waiting_mail_state
    fixtures.public_skipped_mail = skipped_mail.pk
    fixtures.public_skipped_mail_state = skipped_mail_state
    fixtures.public_ids.extend(
        [
            *(entry.pk for entry in rows),
            check.pk,
            budget.pk,
            repeat.pk,
            past_turn.pk,
            mail_category.pk,
            bank_mail.pk,
            entered_mail.pk,
            skipped_mail.pk,
            other_mail.pk,
            mail_entry.pk,
        ]
    )
    finance.update_wallet(bank.pk, mode=mode, now=now, changes={"closed": True})


def _received_trashed_wallet_ledger(fixtures: Fixtures) -> None:
    """Build entries on a trashed wallet the way it can still arise: received from peer."""
    today = timezone.localdate(SystemClock().now())
    wallets = {wallet.wallet_type: wallet for wallet in Wallet.objects.all()}
    cash, trash = wallets[WalletType.CASH], wallets[WalletType.OTHER]
    expense = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Synthetic child")
    rows = [
        LedgerEntry.objects.create(
            flow=LedgerFlow.EXPENSE,
            wallet=trash,
            category=expense,
            amount=45000,
            occurred_on=today,
            note="Synthetic expense",
        ),
        LedgerEntry.objects.create(
            flow=LedgerFlow.TRANSFER,
            wallet=cash,
            to_wallet=trash,
            amount=70000,
            to_amount=70000,
            occurred_on=today,
            note="Synthetic transfer to a trashed wallet",
        ),
    ]
    trashed_check = WalletCheck.objects.create(wallet=trash, checked_on=today, balance=0)
    trashed_repeat = Recurring.objects.create(
        name="Synthetic trashed repeat",
        flow=LedgerFlow.EXPENSE,
        wallet=trash,
        category=expense,
        amount=45000,
        unit=RepeatUnit.MONTH,
        every=1,
        first_on=today,
        remind_from=today,
    )
    fixtures.public_ids.extend([*(entry.pk for entry in rows), trashed_check.pk, trashed_repeat.pk])


def delete_private(fixtures: Fixtures) -> None:
    """Remove every PRIVATE fixture: entries with everything that belongs to them (in any
    app, by cascade), then records that no PRIVATE entry owns (pictures and credits with a
    trashed PUBLIC end, tags, groups)."""
    Media.objects.filter(pk__in=fixtures.private_ids).delete()
    Chunk.objects.filter(page_id__in=fixtures.private_ids).delete()
    Credit.objects.filter(pk__in=fixtures.private_ids).delete()
    Chapter.objects.filter(pk__in=fixtures.private_ids).delete()
    Episode.objects.filter(pk__in=fixtures.private_ids).delete()
    WorkArc.objects.filter(pk__in=fixtures.private_ids).delete()
    Entry.objects.filter(pk__in=fixtures.private_ids).delete()
    Tag.objects.filter(pk__in=fixtures.private_ids).delete()
    TagGroup.objects.filter(pk__in=fixtures.private_ids).delete()
