"""Canary fixtures: every resolution path of effective sensitivity, PUBLIC and PRIVATE.

Every text field of a PRIVATE record contains `CANARY`, so any PUBLIC-mode response that
contains it has leaked. Synthetic data only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from django.conf import settings
from django.utils import timezone

from apps.assistant.adapters import pack, write_rows
from apps.assistant.indexing import index_source
from apps.assistant.models import Chunk
from apps.collection.services import add_item, create_collection
from apps.feed import selectors as feed_reads
from apps.feed import services as feed
from apps.feed.adapters import FetchAnswer
from apps.feed.tests.factories import FakeFetcher, rss, rss_item
from apps.fiction.models import FictionFormat
from apps.fiction.services import create_fiction
from apps.film.models import Episode, FilmFormat, FilmStyle
from apps.film.services import add_episodes, create_film, update_episode, update_film
from apps.finance import services as finance
from apps.finance.models import Category, CategoryFlow, LedgerEntry, LedgerFlow, Wallet, WalletType
from apps.knowledge.services import create_note
from apps.location.models import Province, Ward
from apps.location.services import create_place
from apps.media.models import Media
from apps.media.services import add_media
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
    add_relationship,
    create_account,
    create_person,
    create_platform,
)
from apps.reader.models import LinkStatus, Page, PageHeading, PageLink
from apps.reader.scan_hooks import ScannedText
from apps.vault.models import Country, Currency, Entry, NameLanguage, ProgressStatus, Tag, TagGroup
from apps.vault.sensitivity import effective_sensitivity
from apps.vault.services import (
    NewName,
    WorkData,
    add_name,
    create_group,
    create_tag,
    set_favorite,
    set_sensitivity,
    tag_entry,
    trash_entry,
)
from shared.clock import SystemClock
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.canary.testapp.apps import (
    CONDITIONAL_KIND,
    JOINED_KIND,
    PRIVATE_KIND,
    PUBLIC_KIND,
    UNKNOWN_KIND,
)
from tests.canary.testapp.models import CanaryLine, CanaryNote

CANARY = "CANARY-PRIVATE"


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
    private_wallet: UUID | None = None  # source for ledger writes with a second id
    feed_fetcher: FakeFetcher = field(default_factory=FakeFetcher)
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
    expected = Sensitivity.PRIVATE if private else Sensitivity.PUBLIC
    # Guard the fixture itself: the canary must sit exactly on the PRIVATE records.
    assert effective_sensitivity(note) is expected, entry_fields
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
    # PUBLIC: module default, override on a PRIVATE kind, condition met.
    _note(fixtures, private=False, kind=PUBLIC_KIND, alias="花园日记")
    _note(fixtures, private=False, kind=PRIVATE_KIND, sensitivity_override=Sensitivity.PUBLIC)
    _note(fixtures, private=False, kind=CONDITIONAL_KIND, rating=7)
    _note(fixtures, private=False, kind=JOINED_KIND, body="shown body")
    # PRIVATE: one per resolution path.
    _note(fixtures, private=True, kind=PUBLIC_KIND, nsfw=True)
    private_override = _note(  # competes with the PUBLIC "花园日记" in the trigram path
        fixtures,
        private=True,
        kind=PUBLIC_KIND,
        sensitivity_override=Sensitivity.PRIVATE,
        alias="花园日落",
    )
    _note(fixtures, private=True, kind=PRIVATE_KIND, alias="秘密")  # 2 characters
    _note(fixtures, private=True, kind=CONDITIONAL_KIND, rating=2)
    _note(fixtures, private=True, kind=UNKNOWN_KIND, alias="秘密花园")  # 4 characters
    _note(fixtures, private=True, kind="")
    _note(
        fixtures, private=True, kind=PUBLIC_KIND, nsfw=True, sensitivity_override=Sensitivity.PUBLIC
    )
    _note(fixtures, private=True, kind=UNKNOWN_KIND, sensitivity_override=Sensitivity.PUBLIC)
    _note(fixtures, private=True, kind=CONDITIONAL_KIND)  # rating unknown
    _note(fixtures, private=True, kind=JOINED_KIND)  # child condition not met
    # Trashed notes, with their names and tags: one PUBLIC, and PRIVATE ones by module
    # default, NSFW and an unmet child condition.
    to_trash = [
        _note(fixtures, private=False, kind=PUBLIC_KIND),
        _note(fixtures, private=True, kind=PRIVATE_KIND),
        _note(fixtures, private=True, kind=PUBLIC_KIND, nsfw=True),
        _note(fixtures, private=True, kind=JOINED_KIND),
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
    _collections(fixtures, hidden_entry=private_override.pk, trashed_entry=to_trash[0].pk)
    _media(fixtures, hidden_entry=private_override.pk, trashed_entry=to_trash[0].pk)
    _places(fixtures)
    _feeds(fixtures)
    _reader_pages(fixtures)
    _tag_entries(fixtures)
    for entry_id in entries_to_trash:
        trash_entry(entry_id, mode=PrivacyMode.PRIVATE, now=SystemClock().now())
    for note in to_trash:
        trash_entry(note.pk, mode=PrivacyMode.PRIVATE, now=SystemClock().now())
    _received_trashed_wallet_ledger(fixtures)
    return fixtures


def _reader_pages(fixtures: Fixtures) -> None:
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
    hidden = Page.objects.bulk_create(
        [
            Page(
                source="canary-private",
                path=f"{CANARY}/{number}.md",
                title=f"Synthetic {CANARY} {number}",
                folder=CANARY,
                frontmatter={"marker": CANARY},
                html=f"<p>{CANARY}</p>",
                position=number,
                size=20,
                modified_at=now,
                scanned_at=now,
            )
            for number in (1, 2)
        ]
    )
    fixtures.private_ids.extend(page.pk for page in hidden)
    fixtures.private_names.extend(page.title for page in hidden)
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
    index_source(
        "canary-private",
        [
            ScannedText(page.pk, page.title, f"---\nmarker: {CANARY}\n---\n# {CANARY}\n{CANARY}")
            for page in hidden
        ],
    )
    # For "quartz", word ranks are Quartz mineral, Gravel, Slate. The visible
    # vectors put Slate ahead in fusion. Hidden vectors would push both down
    # enough for Gravel to win, even if a later page filter hid the PRIVATE hits.
    for heading, vector in ((2, [0.0, 1.0]), (3, [0.6, 0.8])):
        Chunk.objects.filter(page_id=public.pk, heading=heading).update(
            vector=pack(vector), vector_model=settings.EMBED_MODEL
        )
    private_chunks = Chunk.objects.filter(source="canary-private")
    private_chunks.update(vector=pack([1.0, 0.0]), vector_model=settings.EMBED_MODEL)
    stale = private_chunks.earliest("number")
    private_chunks.filter(pk=stale.pk).update(sensitivity=Sensitivity.PUBLIC)
    write_rows(stale, public=True)
    PageHeading.objects.bulk_create(
        PageHeading(page=page, order=1, level=1, line=1, text=CANARY) for page in hidden
    )
    PageLink.objects.bulk_create(
        [
            PageLink(
                page=hidden[0],
                target_page=hidden[1],
                order=1,
                line=2,
                target=CANARY,
                status=LinkStatus.OK,
                embed=False,
                markdown=False,
            ),
            PageLink(
                page=hidden[1],
                target_page=public,
                order=1,
                line=2,
                target=public.title,
                status=LinkStatus.OK,
                embed=False,
                markdown=False,
            ),
        ]
    )


def _feeds(fixtures: Fixtures) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    hidden_sources = set()
    for index, (nsfw, override) in enumerate(
        [(False, None), (True, None), (False, Sensitivity.PRIVATE)]
    ):
        hidden = nsfw or override is not None
        marker = f" {CANARY}" if hidden else ""
        path = f"/{CANARY}" if hidden else ""
        url = f"https://canary-feed.test/{index}/rss{path}"
        saved_host = "canary-private.test" if override is Sensitivity.PRIVATE else "feed-items.test"
        name, title = f"Synthetic RSS {index}{marker}", f"Synthetic saved article {index}{marker}"
        source = feed.create_source(
            mode=mode, now=now, names=[NewName(name, NameLanguage.EN)], url=url,
            nsfw=nsfw, sensitivity_override=override,
        )  # fmt: skip
        saved = feed.create_article(
            mode=mode, now=now, names=[NewName(title, NameLanguage.EN)],
            # A hidden saved copy competes with the PUBLIC new item of the same link.
            url=f"https://{saved_host}/{'0/new' if nsfw else f'{index}/saved{path}'}",
            summary=f"Synthetic feed summary {index}{marker}", nsfw=nsfw,
            sensitivity_override=override,
        )  # fmt: skip
        item = rss_item(
            "item", title=f"Synthetic feed item {index}{marker}",
            summary=f"Synthetic item summary {index}{marker}",
            url=f"https://feed-items.test/{index}/new{path}",
        )  # fmt: skip
        fixtures.feed_fetcher.answers[url] = FetchAnswer(200, rss(item))
        ids = fixtures.private_ids if hidden else fixtures.public_ids
        for entry in (source, saved):
            ids.extend([entry.pk, *entry.names.values_list("pk", flat=True)])
        if hidden:
            for entry in (source, saved):
                set_favorite(entry.pk, mode=mode, now=now, favorite=True)
            fixtures.private_names.extend([name, title])
            hidden_sources.add(source.pk)
    feed.fetch_sources([], mode=mode, now=now, fetcher=fixtures.feed_fetcher)
    fixtures.feed_fetcher.answers[f"https://canary-feed.test/2/rss/{CANARY}"] = FetchAnswer(403)
    for item_id, source_id in feed_reads.list_items(mode=mode).values_list("pk", "source_id"):
        ids = fixtures.private_ids if source_id in hidden_sources else fixtures.public_ids
        ids.append(item_id)


def _places(fixtures: Fixtures) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    private_ward = Ward.objects.get(province__code="68", name="Phường Xuân Hương - Đà Lạt")
    for nsfw, override, code, coordinates in (
        (False, None, "79", "10.772300, 106.698000"),
        (False, Sensitivity.PRIVATE, "68", "11.930501, 108.447901"),
        (True, None, None, "35.689502, 139.691702"),
    ):
        hidden = nsfw or override is not None
        marker = f" {CANARY}" if hidden else ""
        name = f"Synthetic place {code or 'abroad'}{marker}" + (" reticentname" if hidden else "")
        fields = {
            "street": f"Synthetic street{marker}",
            "review": f"Synthetic review{marker}" + (" reticentreview" if hidden else ""),
            "coordinates": coordinates,
            "place_type": "food",
            "status": "visited",
        }  # fmt: skip
        place = create_place(
            mode=mode, now=now, names=[NewName(name, NameLanguage.EN)], nsfw=nsfw,
            sensitivity_override=override,
            fields={
                **fields,
                "province": Province.objects.get(code=code).pk if code else None,
                "ward": private_ward.pk if code == "68" else None,
                "country": Country.objects.get(code="JP").pk if not code else None,
            },
        )  # fmt: skip
        ids = fixtures.private_ids if hidden else fixtures.public_ids
        ids.extend([place.pk, *place.names.values_list("pk", flat=True)])
        if hidden:
            fixtures.private_names.append(name)


def _media(fixtures: Fixtures, *, hidden_entry: UUID, trashed_entry: UUID) -> None:
    now = SystemClock().now()
    public_entry = fixtures.public_ids[0]
    for entry, mark_private, data in (
        (public_entry, False, picture_bytes()),
        (public_entry, True, private_picture()),
        (hidden_entry, False, private_picture()),
        (trashed_entry, False, private_picture()),
        (trashed_entry, True, private_picture(color="blue")),
    ):
        [row] = add_media(
            entry,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=data)],
            private=mark_private,
            now=now,
        )
        ids = fixtures.private_ids if mark_private or entry != public_entry else fixtures.public_ids
        ids.append(row.pk)


def _collections(fixtures: Fixtures, *, hidden_entry: UUID, trashed_entry: UUID) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    public_name = "Synthetic winter collection"
    private_name = f"Synthetic winter collection {CANARY}"
    public, private = [
        create_collection(
            mode=mode,
            now=now,
            names=[NewName(name, NameLanguage.EN)],
            description=f"synthetic winter anthology{marker}",
            nsfw=bool(marker),
        )
        for name, marker in ((public_name, ""), (private_name, f" {CANARY}"))
    ]
    fixtures.public_collection = public.pk
    fixtures.public_ids.extend([public.pk, *public.names.values_list("pk", flat=True)])
    fixtures.private_ids.extend([private.pk, *private.names.values_list("pk", flat=True)])
    fixtures.private_names.append(private_name)
    set_favorite(public.pk, mode=mode, now=now, favorite=True)
    set_favorite(private.pk, mode=mode, now=now, favorite=True)
    visible = fixtures.public_ids[0]
    assert fixtures.public_person is not None
    for collection_id, entry_id, is_private in (
        (public.pk, visible, False),
        (public.pk, hidden_entry, True),
        (public.pk, fixtures.public_person, False),
        (public.pk, trashed_entry, False),
        (private.pk, visible, True),
    ):
        note = f"synthetic item note {CANARY}" if is_private else "synthetic item note"
        item = add_item(collection_id, mode=mode, entry_id=entry_id, note=note)
        (fixtures.private_ids if is_private else fixtures.public_ids).append(item.pk)


def _knowledge_notes(fixtures: Fixtures) -> list[UUID]:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    to_trash = []
    for label, nsfw, override in (
        ("public", False, None),
        ("nsfw", True, None),
        ("override", False, Sensitivity.PRIVATE),
        ("trashed", True, None),
    ):
        private = nsfw or override is Sensitivity.PRIVATE
        marker = f" {CANARY}" if private else ""
        name = f"Synthetic kitchen note {label}{marker}"
        names = [NewName(name, NameLanguage.EN)]
        if label == "override":
            names.append(NewName(f"Sổ pha chế {CANARY}", NameLanguage.VI))
        note = create_note(
            mode=mode,
            now=now,
            names=names,
            body=f"synthetic kitchen guide{marker}",
            nsfw=nsfw,
            sensitivity_override=override,
        )
        set_favorite(note.pk, mode=mode, now=now, favorite=True)
        ids = [note.pk, *note.names.values_list("pk", flat=True)]
        (fixtures.private_ids if private else fixtures.public_ids).extend(ids)
        if private:
            fixtures.private_names.extend(name.text for name in names)
        if label == "trashed":
            to_trash.append(note.pk)
    return to_trash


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


def _stories(fixtures: Fixtures) -> list[UUID]:
    """Stories (fiction): one PUBLIC, and PRIVATE ones by NSFW and by override, with the
    canary in every text field (names, authors, review). One PRIVATE story is a comic in
    progress from Vietnam (the filters), one goes to the trash. Returns the ids to trash."""
    now = SystemClock().now()
    vietnam = Country.objects.get(code="VN")
    to_trash = []
    for private, extra, comic, trashed in (
        (False, {}, False, False),
        (True, {"nsfw": True}, True, False),
        (True, {"sensitivity_override": Sensitivity.PRIVATE}, False, False),
        (True, {"nsfw": True}, False, True),
    ):
        marker = f" {CANARY}" if private else ""
        number = len(fixtures.public_ids) + len(fixtures.private_ids)
        title = f"synthetic story {number}{marker}" + (" reticentname" if private else "")
        story = create_fiction(
            mode=PrivacyMode.PRIVATE,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            format=FictionFormat.COMIC if comic else FictionFormat.TEXT,
            work=WorkData(
                review=f"synthetic review{marker}" + (" reticentreview" if private else ""),
                status=ProgressStatus.IN_PROGRESS if comic else None,
                country_id=vietnam.pk if comic else None,
            ),
            **extra,
        )
        if private:
            alias = f"synthetic story alias {number}{marker}"
            add_name(
                story.pk, mode=PrivacyMode.PRIVATE, text=alias, language=NameLanguage.EN,
                primary=False, now=now,
            )  # fmt: skip
        if trashed:
            to_trash.append(story.pk)
        ids = [story.pk, *Entry.objects.get(pk=story.pk).names.values_list("pk", flat=True)]
        (fixtures.private_ids if private else fixtures.public_ids).extend(ids)
        if private:
            fixtures.private_names.append(title)
    return to_trash


def _films(fixtures: Fixtures) -> list[UUID]:
    """Films: one PUBLIC, and PRIVATE ones by NSFW and by override, with the canary in
    every text field (names, review, episode titles). One PRIVATE film is
    an animated series from Japan in progress (the filters), one goes to the trash. Each
    has two episodes, one watched. Returns the ids to trash."""
    now = SystemClock().now()
    japan = Country.objects.get(code="JP")
    private_mode = PrivacyMode.PRIVATE
    to_trash = []
    for private, extra, anime, trashed in (
        (False, {}, False, False),
        (True, {"nsfw": True}, True, False),
        (True, {"sensitivity_override": Sensitivity.PRIVATE}, False, False),
        (True, {"nsfw": True}, False, True),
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
                review=f"synthetic film review{marker}" + (" reticentreview" if private else ""),
                status=ProgressStatus.IN_PROGRESS if anime else None,
                country_id=japan.pk if anime else None,
            ),
            **extra,
        )
        if private:
            alias = f"synthetic film alias {number}{marker}"
            add_name(
                film.pk, mode=private_mode, text=alias, language=NameLanguage.EN, primary=False,
                now=now,
            )  # fmt: skip
        episodes = add_episodes(film.pk, mode=private_mode, now=now, season=1, first=1, last=2)
        for episode, watched in zip(episodes, (True, False), strict=True):
            changes = {"title": f"synthetic episode{marker}", "watched": watched}
            update_episode(episode.pk, mode=private_mode, now=now, changes=changes)
        if trashed:
            to_trash.append(film.pk)
        names = Entry.objects.get(pk=film.pk).names.values_list("pk", flat=True)
        episode_ids = Episode.objects.filter(film=film).values_list("pk", flat=True)
        (fixtures.private_ids if private else fixtures.public_ids).extend(
            [film.pk, *names, *episode_ids]
        )
        if private:
            fixtures.private_names.append(title)
    return to_trash


def _people(fixtures: Fixtures) -> list[UUID]:
    """People: PUBLIC by role (a creator, a public figure) and PRIVATE by role (an
    acquaintance, "Chính tôi" even pinned PUBLIC), NSFW and override, one trashed; and
    relationships public-public, public-private and private-private. The canary is in
    every PRIVATE name, note and description. Returns the ids to trash."""
    now = SystemClock().now()
    japan = Country.objects.get(code="JP")
    mode = PrivacyMode.PRIVATE
    made = []
    for private, role, extra, trashed in (
        (False, PersonRole.CREATOR, {}, False),
        (False, PersonRole.PUBLIC_FIGURE, {}, False),
        (True, PersonRole.ACQUAINTANCE, {}, False),
        (True, PersonRole.ME, {"sensitivity_override": Sensitivity.PUBLIC}, False),
        (True, PersonRole.CREATOR, {"nsfw": True}, False),
        (True, PersonRole.PUBLIC_FIGURE, {"sensitivity_override": Sensitivity.PRIVATE}, False),
        (True, PersonRole.ACQUAINTANCE, {}, True),
        (False, PersonRole.CREATOR, {}, True),  # purged in PUBLIC mode with its links
    ):
        marker = f" {CANARY}" if private else ""
        number = len(fixtures.public_ids) + len(fixtures.private_ids)
        title = f"synthetic person {number}{marker}"
        person = create_person(
            mode=mode,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            role=role,
            details=PersonDetails(
                country_id=japan.pk, note=f"synthetic person note{marker}", height_cm=170
            ),
            **extra,
        )
        if private:
            alias = f"synthetic person alias {number}{marker}"
            add_name(
                person.pk, mode=mode, text=alias, language=NameLanguage.EN, primary=False, now=now
            )
            fixtures.private_names.append(title)
        names = Entry.objects.get(pk=person.pk).names.values_list("pk", flat=True)
        (fixtures.private_ids if private else fixtures.public_ids).extend([person.pk, *names])
        made.append((person, private, trashed))
    public = [p for p, private, trashed in made if not (private or trashed)]
    trashed_public = next(p for p, private, trashed in made if trashed and not private)
    hidden = [p for p, private, _ in made if private]
    fixtures.public_person = public[0].pk
    fixtures.purgeable_person = trashed_public.pk
    for first, second, private in (
        (public[0], public[1], False),
        (public[0], hidden[0], True),
        (hidden[0], hidden[1], True),
        (public[0], hidden[1], True),  # to "Chính tôi", pinned PUBLIC but never shown
        (public[1], made[-2][0], True),  # to the trashed PRIVATE person
        (trashed_public, hidden[0], True),  # deleted when the PUBLIC one is purged
    ):
        marker = f" {CANARY}" if private else ""
        link = add_relationship(
            first.pk, mode=mode, other_id=second.pk, kind=RelationshipKind.FRIEND,
            in_contact=not private, description=f"synthetic relationship{marker}",
        )  # fmt: skip
        (fixtures.private_ids if private else fixtures.public_ids).append(link.pk)
    return [p.pk for p, _, trashed in made if trashed]


# A fixed external id on a PRIVATE account: the clash probe sends it.
PRIVATE_EXTERNAL_ID = f"{CANARY}-EXT"
TRASHED_EXTERNAL_ID = f"{CANARY}-TRASHED-EXT"  # a hidden account in the trash
# A digits-only id on a PRIVATE Facebook account: the quick-check profile.php?id= probe sends it.
PRIVATE_FACEBOOK_ID = "1000999888777"
# The same PRIVATE account's handle and link: the quick check probes paste them.
PRIVATE_HANDLE = f"{CANARY}-handle"
PRIVATE_LINK = f"https://example.com/@{CANARY}-link"


def _accounts(fixtures: Fixtures) -> list[UUID]:
    """Accounts: Công khai ones (one of a PRIVATE person) and Cá nhân ones by NSFW and by
    override, one trashed, one held by the PUBLIC person that gets purged; the canary in
    every PRIVATE name, handle, id, link and note. A platform the owner added, used only
    by PRIVATE accounts and named with the canary. Returns the ids to trash."""
    now = SystemClock().now()
    mode = PrivacyMode.PRIVATE
    secret_platform = create_platform(mode=mode, name=f"Platform {CANARY}")
    fixtures.private_ids.append(secret_platform.pk)
    tiktok = Platform.objects.get(name="TikTok")
    facebook = Platform.objects.get(name="Facebook")
    hidden_person = Person.objects.filter(
        pk__in=fixtures.private_ids, role=PersonRole.ACQUAINTANCE
    ).first()
    assert hidden_person is not None
    to_trash: list[UUID] = []
    for private, platform, extra, holder, trashed in (
        (False, tiktok, {}, None, False),
        (False, tiktok, {}, hidden_person.pk, False),  # its person never shows in PUBLIC
        (True, secret_platform, {"nsfw": True}, None, False),
        (True, tiktok, {"sensitivity_override": Sensitivity.PRIVATE}, fixtures.purgeable_person,
         False),
        (True, facebook, {"sensitivity_override": Sensitivity.PRIVATE}, None, False),
        (True, tiktok, {"nsfw": True}, None, True),
    ):  # fmt: skip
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
                url=PRIVATE_LINK if clash else f"https://example.com/{number}{marker}",
            )
        account = create_account(
            mode=mode,
            now=now,
            names=[NewName(title, NameLanguage.VI)],
            platform_id=platform.pk,
            identity=identity,
            person_id=holder,
            note=f"synthetic account note{marker}",
            **extra,
        )
        decisions = [
            add_decision(
                account.pk, mode=mode, now=now, status=status,
                reason=f"synthetic reason{marker}", seen_at=f"synthetic place{marker}",
            ).pk
            # A Cá nhân account's current decision is one no Công khai account has, so a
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
        (story, friend, CreditRole.ARTIST, True),
        (film, friend, CreditRole.ACTOR, True),
        (hidden_story, creator, CreditRole.AUTHOR, True),
        (film, fixtures.purgeable_person, CreditRole.DIRECTOR, True),  # a trashed end
    ):
        marker = f" {CANARY}" if private else ""
        character = f"synthetic character{marker}" if role == CreditRole.ACTOR else ""
        made = add_credit(work, mode=mode, person_id=person, role=role, character=character)
        (fixtures.private_ids if private else fixtures.public_ids).append(made.pk)
    update_film(film, mode=mode, now=now, changes={"adapted_from": hidden_story})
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
    vnd, usd = Currency.objects.get(code="VND"), Currency.objects.get(code="USD")
    shared_tag = Tag.objects.get(name="Cổ Trang")
    trashed = []
    for wallet_type in WalletType:
        name = f"Synthetic {wallet_type} {CANARY}"
        currency = usd if wallet_type is WalletType.SAVINGS else vnd
        wallet = finance.create_wallet(
            mode=mode, now=now, names=[NewName(name, NameLanguage.EN)],
            wallet_type=wallet_type, currency_id=currency.pk,
            opening_balance='73000',
            note=f'synthetic wallet reserve {CANARY}',
        )  # fmt: skip
        tag_entry(wallet.pk, shared_tag.pk, mode=mode, now=now)
        fixtures.private_ids.extend([wallet.pk, *wallet.names.values_list("pk", flat=True)])
        fixtures.private_names.append(name)
        if wallet_type is WalletType.CASH:
            # Simulate an override already stored on a row despite the write guard.
            Entry.objects.filter(pk=wallet.pk).update(sensitivity_override=Sensitivity.PUBLIC)
        if wallet_type is WalletType.CREDIT_CARD:
            set_sensitivity(wallet.pk, mode=mode, now=now, override=None, nsfw=True)
        if wallet_type is WalletType.OTHER:
            trashed.append(wallet.pk)
    return trashed


def _categories(fixtures: Fixtures) -> None:
    fixtures.private_ids.extend(Category.objects.filter(seeded=True).values_list("pk", flat=True))
    for flow in CategoryFlow:
        parent = finance.create_category(
            mode=PrivacyMode.PRIVATE, name=f"Synthetic {flow} {CANARY}", flow=flow
        )
        child = finance.create_category(
            mode=PrivacyMode.PRIVATE,
            name=f"Synthetic child {CANARY}",
            flow=flow,
            parent_id=parent.pk,
        )
        fixtures.private_ids.extend([parent.pk, child.pk])


def _ledger(fixtures: Fixtures) -> None:
    mode, now = PrivacyMode.PRIVATE, SystemClock().now()
    wallets = {wallet.wallet_type: wallet for wallet in Wallet.objects.all()}
    cash, bank, usd = (
        wallets[kind] for kind in (WalletType.CASH, WalletType.BANK, WalletType.SAVINGS)
    )
    expense = Category.objects.get(flow=CategoryFlow.EXPENSE, name=f"Synthetic child {CANARY}")
    income = Category.objects.get(flow=CategoryFlow.INCOME, name=f"Synthetic child {CANARY}")
    rows = [
        finance.create_ledger_entry(
            mode=mode,
            now=now,
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=expense.pk,
            amount="45000",
            note=f"Synthetic expense {CANARY}",
        )
        for wallet in (cash, bank)
    ]
    rows.extend(
        [
            finance.create_ledger_entry(
                mode=mode,
                now=now,
                flow=LedgerFlow.INCOME,
                wallet_id=cash.pk,
                category_id=income.pk,
                amount="20000000",
                note=f"Synthetic income {CANARY}",
            ),
            finance.create_ledger_entry(
                mode=mode,
                now=now,
                flow=LedgerFlow.TRANSFER,
                wallet_id=usd.pk,
                to_wallet_id=cash.pk,
                amount="100",
                to_amount="2540000",
                note=f"Synthetic conversion {CANARY}",
            ),
        ]
    )
    fixtures.private_wallet = cash.pk
    fixtures.private_ids.extend(entry.pk for entry in rows)
    finance.update_wallet(bank.pk, mode=mode, now=now, changes={"closed": True})


def _received_trashed_wallet_ledger(fixtures: Fixtures) -> None:
    """Build entries on a trashed wallet the way it can still arise: received from peer."""
    today = timezone.localdate(SystemClock().now())
    wallets = {wallet.wallet_type: wallet for wallet in Wallet.objects.all()}
    cash, trash = wallets[WalletType.CASH], wallets[WalletType.OTHER]
    expense = Category.objects.get(flow=CategoryFlow.EXPENSE, name=f"Synthetic child {CANARY}")
    rows = [
        LedgerEntry.objects.create(
            flow=LedgerFlow.EXPENSE,
            wallet=trash,
            category=expense,
            amount=45000,
            occurred_on=today,
            note=f"Synthetic expense {CANARY}",
        ),
        LedgerEntry.objects.create(
            flow=LedgerFlow.TRANSFER,
            wallet=cash,
            to_wallet=trash,
            amount=70000,
            to_amount=70000,
            occurred_on=today,
            note=f"Synthetic transfer to a trashed wallet {CANARY}",
        ),
    ]
    fixtures.private_ids.extend(entry.pk for entry in rows)


def delete_private(fixtures: Fixtures) -> None:
    """Remove every PRIVATE fixture: entries with everything that belongs to them (in any
    app, by cascade), then records that no PRIVATE entry owns (platforms, credits with a
    trashed PUBLIC end, tags, groups, categories)."""
    Media.objects.filter(pk__in=fixtures.private_ids).delete()
    index_source("canary-private", [])
    Page.objects.filter(pk__in=fixtures.private_ids).delete()
    Credit.objects.filter(pk__in=fixtures.private_ids).delete()
    Entry.objects.filter(pk__in=fixtures.private_ids).delete()
    Platform.objects.filter(pk__in=fixtures.private_ids).delete()
    Tag.objects.filter(pk__in=fixtures.private_ids).delete()
    TagGroup.objects.filter(pk__in=fixtures.private_ids).delete()
    categories = Category.objects.filter(pk__in=fixtures.private_ids)
    categories.filter(parent__isnull=False).delete()
    categories.delete()
