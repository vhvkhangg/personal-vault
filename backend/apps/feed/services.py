from __future__ import annotations

import logging
from collections import deque
from collections.abc import Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from time import monotonic
from typing import TypedDict
from urllib.parse import urlsplit
from uuid import UUID

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.feed import selectors
from apps.feed.adapters import FeedFetcher, FetchAnswer, FetchFailed, PictureFetcher
from apps.feed.addresses import clean_url as clean_url
from apps.feed.addresses import public_image_url as public_image_url
from apps.feed.models import (
    ARTICLE_URL_EXAMPLE,
    FEED_URL_HELP,
    FIRST_YEAR,
    LAST_YEAR,
    MARK_MAX,
    SITE_MAX,
    SUMMARY_MAX,
    VALIDATOR_MAX,
    Article,
    FetchOutcome,
    FetchState,
    Item,
    Source,
)
from apps.feed.parsing import (
    UNTITLED,
    ParsedFeed,
    ParsedItem,
    is_possible_date,
    parse_feed,
    strip_tracking,
)
from apps.feed.selectors import ItemNotFound as ItemNotFound
from apps.media import services as media
from apps.vault import services as vault
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage
from apps.vault.selectors import NSFW_EXACT_MESSAGE, PRIMARY_NAME, EntryNotFound, VaultError
from shared.privacy import PrivacyMode
from shared.text import clean_multiline, vietnamese_sort_key

logger = logging.getLogger(__name__)
_ITEM_LIMIT = 500
PICTURES_AT_ONCE = 8
PICTURES_SECONDS = 60  # for all pictures of one "Lưu bài"


class InvalidFeedUrl(VaultError, ValueError):
    public_message = (
        "Địa chỉ phải bắt đầu bằng http:// hoặc https://, ví dụ: "
        "https://vnexpress.net/rss/tin-moi-nhat.rss."
    )


class InvalidArticleUrl(VaultError, ValueError):
    public_message = f"Link phải bắt đầu bằng http:// hoặc https://, ví dụ: {ARTICLE_URL_EXAMPLE}"


class SummaryTooLong(VaultError, ValueError):
    public_message = "Tóm tắt dài quá 600 ký tự."


class InvalidPublishedAt(VaultError, ValueError):
    public_message = f"Ngày đăng phải từ năm {FIRST_YEAR} đến năm {LAST_YEAR}."


class TooManyItems(VaultError, ValueError):
    public_message = "Mỗi lần đánh dấu được tối đa 1.000 bài."


class SourceExists(VaultError, ValueError):
    public_message = "Đã có nguồn tin với địa chỉ này."


class HiddenSourceExists(SourceExists):
    public_message = NSFW_EXACT_MESSAGE


def check_source_url(text: object, *, mode: PrivacyMode, excluding: UUID | None = None) -> str:
    url = clean_url(text)
    if not url:
        raise InvalidFeedUrl
    match = selectors.source_address_match(url, mode=mode, excluding=excluding)
    if match == "hidden":
        raise HiddenSourceExists
    if match is not None:
        raise SourceExists
    return url


def check_source_restore(source_id: UUID, mode: PrivacyMode) -> None:
    url = selectors.stored_address(source_id, mode=mode)
    if url is not None:
        check_source_url(url, mode=mode, excluding=source_id)


def check_article_url(text: object) -> str:
    url = clean_url(text)
    if not url:
        raise InvalidArticleUrl
    return strip_tracking(url)


def clean_summary(text: str) -> str:
    cleaned = clean_multiline(text)
    if len(cleaned) > SUMMARY_MAX:
        raise SummaryTooLong
    return cleaned


def _site(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")[:SITE_MAX]


def clean_published_at(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    moment = timezone.make_aware(value) if timezone.is_naive(value) else value
    if not is_possible_date(moment):
        raise InvalidPublishedAt
    return moment


@transaction.atomic
def create_source(
    *, mode: PrivacyMode, now: datetime, names: Sequence[vault.NewName], url: str
) -> Source:  # fmt: skip
    entry_id = vault.create_named_entry(
        Source, mode=mode, now=now, names=names, url=check_source_url(url, mode=mode)
    )
    return selectors.get_source(entry_id, mode=mode)


@transaction.atomic
def update_source(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, str]
) -> Source:
    source = selectors.get_source(entry_id, mode=mode)
    if "url" not in changes or clean_url(changes["url"]) == source.url:
        return source
    source.url = check_source_url(changes["url"], mode=mode, excluding=entry_id)
    vault.save_with_stamp(source, now=now, fields=["url"])
    return selectors.get_source(entry_id, mode=mode)


@transaction.atomic
def create_article(
    *, mode: PrivacyMode, now: datetime, names: Sequence[vault.NewName], url: str,
    summary: str = "", published_at: datetime | None = None,
) -> Article:  # fmt: skip
    url = check_article_url(url)
    entry_id = vault.create_named_entry(
        Article, mode=mode, now=now, names=names, url=url, site=_site(url),
        summary=clean_summary(summary), published_at=clean_published_at(published_at),
    )  # fmt: skip
    return selectors.get_article(entry_id, mode=mode)


class ArticleChanges(TypedDict, total=False):
    url: str
    summary: str
    published_at: datetime | None


@transaction.atomic
def update_article(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: ArticleChanges
) -> Article:
    article = selectors.get_article(entry_id, mode=mode)
    fields: dict[str, object] = {}
    if "url" in changes:
        url = check_article_url(changes["url"])
        fields.update(url=url, site=_site(url))
    if "summary" in changes:
        fields["summary"] = clean_summary(changes["summary"])
    if "published_at" in changes:
        fields["published_at"] = clean_published_at(changes["published_at"])
    changed = [field for field, value in fields.items() if getattr(article, field) != value]
    if changed:
        for field in changed:
            setattr(article, field, fields[field])
        vault.save_with_stamp(article, now=now, fields=changed)
    return article


def fetch_message(outcome: str, *, status_code: int | None, new_count: int) -> str:
    match outcome:
        case FetchOutcome.NEW:
            return f"{new_count} bài mới"
        case FetchOutcome.NOTHING_NEW:
            return "Không có bài mới"
        case FetchOutcome.REFUSED:
            return (
                f"Trang từ chối cho app đọc RSS (lỗi {status_code}). "
                "Hãy tìm địa chỉ RSS khác của trang."
            )
        case FetchOutcome.NOT_FOUND:
            return (
                f"Không tìm thấy RSS ở địa chỉ này (lỗi {status_code}). Hãy kiểm tra lại địa chỉ."
            )
        case FetchOutcome.HTTP_ERROR:
            return f"Trang báo lỗi {status_code}. Hãy thử lại sau."
        case FetchOutcome.NETWORK:
            return "Không kết nối được tới trang (mạng lỗi hoặc trang không trả lời sau 20 giây)."
        case FetchOutcome.TOO_LARGE:
            return "RSS lớn quá 5 MB nên app bỏ qua."
        case _:
            return f"Địa chỉ này không phải RSS/Atom. {FEED_URL_HELP}"


@dataclass(frozen=True)
class SourceResult:
    source_id: UUID
    outcome: FetchOutcome
    status_code: int | None
    new_count: int
    source_name: str

    @property
    def failed(self) -> bool:
        return self.outcome not in (FetchOutcome.NEW, FetchOutcome.NOTHING_NEW)

    def message(self) -> str:
        return fetch_message(self.outcome, status_code=self.status_code, new_count=self.new_count)


@dataclass(frozen=True)
class FetchRun:
    results: tuple[SourceResult, ...]

    def summary_text(self) -> str:
        if not self.results:
            return "Chưa có nguồn tin nào. Hãy thêm ở Nguồn tin."
        count = sum(result.new_count for result in self.results)
        text = f"Đã lấy {len(self.results)} nguồn: {count} bài mới."
        failed = [
            f"{result.source_name}: {result.message()}" for result in self.results if result.failed
        ]
        if failed:
            text += f" {len(failed)} nguồn lỗi — " + "; ".join(failed)
        return text


def _update_corrected_items(
    stored: Mapping[str, Item], newest: Sequence[ParsedItem], *, mode: PrivacyMode
) -> None:
    pending: list[tuple[Item, str, str, str, str]] = []
    for item in newest:
        row = stored.get(item.key)
        if row is None:
            continue
        title = item.title if item.title != UNTITLED else row.title
        summary = item.summary or row.summary
        url = item.url or row.url
        image_url = item.image_url or row.image_url
        if (title, summary, url, image_url) != (row.title, row.summary, row.url, row.image_url):
            pending.append((row, title, summary, url, image_url))
    if not pending:
        return
    saved = selectors.saved_item_ids([row.pk for row, *_ in pending], mode=mode)
    to_update: list[Item] = []
    for row, title, summary, url, image_url in pending:
        if row.pk not in saved:
            row.title, row.summary, row.url, row.image_url = title, summary, url, image_url
            to_update.append(row)
    if to_update:
        fields = ["title", "summary", "url", "image_url"]
        Item.objects.bulk_update(to_update, fields, batch_size=200)


def _upsert_items(
    items: QuerySet[Item], source: Source, parsed: ParsedFeed,
    *, mode: PrivacyMode, now: datetime,
) -> list[UUID]:  # fmt: skip
    incoming: dict[str, ParsedItem] = {}
    for item in parsed.items:
        incoming.setdefault(item.key, item)
    # Rank the feed before diffing so its discarded tail cannot return as new on retries.
    newest = sorted(incoming.values(), key=lambda item: item.sort_at, reverse=True)[:_ITEM_LIMIT]
    retained_keys = {item.key for item in newest}
    kept = items.only("pk", "key", "title", "summary", "url", "image_url")
    stored = {row.key: row for row in kept}
    existing = set(stored)
    # Older app versions or a changed feed order can leave the discarded tail in the cache.
    items.filter(key__in=existing.intersection(incoming) - retained_keys).delete()
    seen_keys = existing.intersection(retained_keys)
    items.filter(in_latest_feed=True).exclude(key__in=seen_keys).update(in_latest_feed=False)
    items.filter(key__in=seen_keys).update(last_seen_at=now, in_latest_feed=True)
    _update_corrected_items(stored, newest, mode=mode)
    added = Item.objects.bulk_create([
        Item(
            source=source, key=item.key, url=item.url, title=item.title, summary=item.summary,
            image_url=item.image_url, published_at=item.published_at, first_seen_at=now,
            last_seen_at=now, in_latest_feed=True, sort_at=item.sort_at,
        )
        for item in newest if item.key not in existing
    ])  # fmt: skip
    return [item.pk for item in added]


def _prune_items(items: QuerySet[Item], *, now: datetime) -> None:
    items.filter(in_latest_feed=False, last_seen_at__lte=now - timedelta(days=30)).delete()
    latest = items.order_by("-sort_at", "id").values("pk")[:_ITEM_LIMIT]
    items.exclude(pk__in=latest).delete()


def _outcome(answer: FetchAnswer, parsed: ParsedFeed | None, count: int) -> FetchOutcome:
    if answer.status == 304:
        return FetchOutcome.NOTHING_NEW
    if answer.status in (401, 403, 429):
        return FetchOutcome.REFUSED
    if answer.status in (404, 410):
        return FetchOutcome.NOT_FOUND
    if answer.status >= 300:
        return FetchOutcome.HTTP_ERROR
    if parsed is None:
        return FetchOutcome.NOT_A_FEED
    return FetchOutcome.NEW if count else FetchOutcome.NOTHING_NEW


def _validator(header: str) -> str:
    if len(header) > VALIDATOR_MAX or "\r" in header or "\n" in header:
        return ""
    return header


@transaction.atomic
def _record_fetch(
    source: Source, reply: FetchAnswer | FetchFailed, parsed: ParsedFeed | None,
    *, mode: PrivacyMode, now: datetime,
) -> SourceResult | None:  # fmt: skip
    try:
        current = selectors.get_source(source.pk, mode=mode)
    except EntryNotFound:
        return None
    state = getattr(current, "fetchstate", None)
    if current.url != source.url:
        return None
    moved = state is not None and state.fetched_url != current.url
    items = selectors.items_for_fetch(current.pk, mode=mode)
    if moved:
        items.delete()
    code = None if isinstance(reply, FetchFailed) else reply.status
    added: list[UUID] = []
    if parsed is not None or code == 304:
        if parsed is not None:
            added = _upsert_items(items, current, parsed, mode=mode, now=now)
        else:
            items.filter(in_latest_feed=True).update(last_seen_at=now)
        _prune_items(items, now=now)
    count = items.filter(pk__in=added).count()
    outcome = reply.outcome if isinstance(reply, FetchFailed) else _outcome(reply, parsed, count)
    defaults: dict[str, object] = {
        "checked_at": now,
        "outcome": outcome,
        "status_code": code,
        "new_count": count,
        "fetched_url": current.url,
    }
    if isinstance(reply, FetchAnswer) and reply.status == 200 and parsed is not None:
        defaults.update(etag=_validator(reply.etag), last_modified=_validator(reply.last_modified))
    elif moved:
        defaults.update(etag="", last_modified="")
    FetchState.objects.update_or_create(source=current, defaults=defaults)
    logger.info("feed fetch source_id=%s outcome=%s", current.pk, outcome.value)
    return SourceResult(
        current.pk, outcome, code, count, getattr(current, PRIMARY_NAME, None) or ""
    )


def _validators(source: Source) -> dict[str, str]:
    state = selectors.current_fetch_state(source)
    if state is None:
        return {"etag": "", "last_modified": ""}
    return {"etag": state.etag, "last_modified": state.last_modified}


def fetch_sources(
    source_ids: Sequence[UUID], *, mode: PrivacyMode, now: datetime, fetcher: FeedFetcher
) -> FetchRun:
    sources = selectors.sources_to_fetch(source_ids, mode=mode)
    if not sources:
        return FetchRun(())
    results = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [
            executor.submit(fetcher.fetch, source.url, **_validators(source)) for source in sources
        ]
        for source, future in zip(sources, futures, strict=True):
            reply: FetchAnswer | FetchFailed
            try:
                reply = future.result()
            except FetchFailed as error:
                reply = error
            parsed = (
                parse_feed(reply.body, now=now)
                if isinstance(reply, FetchAnswer) and 200 <= reply.status < 300
                else None
            )
            result = _record_fetch(source, reply, parsed, mode=mode, now=now)
            if result is not None:
                results.append(result)
    # A sync hide may land while another source in the same run is still replying.
    visible_ids = selectors.visible_source_ids([result.source_id for result in results], mode=mode)
    visible = [result for result in results if result.source_id in visible_ids]
    visible.sort(key=lambda result: (vietnamese_sort_key(result.source_name), result.source_id))
    return FetchRun(tuple(visible))


@dataclass(frozen=True)
class SaveResult:
    saved: tuple[UUID, ...]
    already_saved: int
    no_link: int
    pictures: Mapping[UUID, str]  # by saved article, the address `save_pictures` loads
    no_picture: int = 0

    def message(self) -> str:
        text = f"Đã lưu {len(self.saved)} bài." if self.saved else "Chưa lưu bài nào."
        if self.already_saved:
            text += f" {self.already_saved} bài đã lưu từ trước, bỏ qua."
        if self.no_link:
            text += f" {self.no_link} bài không có link nên không lưu được."
        if self.no_picture:
            text += f" {self.no_picture} bài không lưu được ảnh."
        return text


def _saved_title(item: Item) -> str:
    for text in (item.title, item.summary[:80]):
        if vault.normalized_if_valid(text, max_length=NAME_MAX_LENGTH) is not None:
            return text
    return UNTITLED


def _saved_date(item: Item) -> datetime | None:
    """No date rather than no article: one fetched before the rule may hold the year 1."""
    date = item.published_at
    return date if date is not None and is_possible_date(date) else None


@transaction.atomic
def save_items(item_ids: Sequence[UUID], *, mode: PrivacyMode, now: datetime) -> SaveResult:
    """Save the articles, all or none. `save_pictures` then loads their pictures."""
    saved: list[UUID] = []
    pictures: dict[UUID, str] = {}
    links: set[str] = set()
    already_saved = no_link = 0
    for item in selectors.items_to_save(item_ids, mode=mode):
        if not item.url:
            no_link += 1
        elif item.saved or item.url in links:
            already_saved += 1
        else:
            copied = create_article(
                mode=mode, now=now, names=[vault.NewName(_saved_title(item), NameLanguage.VI)],
                url=item.url, summary=item.summary, published_at=_saved_date(item),
            )  # fmt: skip
            saved.append(copied.pk)
            links.add(item.url)
            if item.image_url:
                pictures[copied.pk] = item.image_url
    return SaveResult(tuple(saved), already_saved, no_link, pictures)


def save_pictures(
    result: SaveResult, *, mode: PrivacyMode, now: datetime, fetcher: PictureFetcher
) -> SaveResult:
    """Keep the picture of each article `save_items` just saved, as its main image. Call it with
    no transaction open: the articles are safe by then, and a slow site must not hold up every
    other write. A picture that fails is counted and takes nothing back.

    Each is stored as it arrives, and another is asked for only when one is stored, so never
    more than `PICTURES_AT_ONCE` are in memory. The time limit is for waiting on the sites:
    storing what they sent does not use it up."""
    if not result.pictures:
        return result
    to_ask = deque(result.pictures.items())
    loads: dict[Future[bytes], UUID] = {}
    seconds_left = float(PICTURES_SECONDS)
    kept = 0
    executor = ThreadPoolExecutor(max_workers=PICTURES_AT_ONCE)
    try:
        while True:
            while to_ask and seconds_left > 0 and len(loads) < PICTURES_AT_ONCE:
                article_id, url = to_ask.popleft()
                loads[executor.submit(fetcher.fetch, url)] = article_id
            started = monotonic()
            arrived, _ = wait(loads, timeout=max(seconds_left, 0), return_when=FIRST_COMPLETED)
            seconds_left -= monotonic() - started
            if not arrived:
                break  # all are stored, or the time is over
            while arrived:
                load = arrived.pop()
                kept += _keep_picture(loads.pop(load), load, mode=mode, now=now)
    finally:
        # Not waited for: a load still running ends by itself, within its own time limit.
        executor.shutdown(wait=False, cancel_futures=True)
    for article_id in (*loads.values(), *dict(to_ask)):  # still loading, or never asked for
        _log_no_picture(article_id, TimeoutError())
    return replace(result, no_picture=len(result.pictures) - kept)


def _log_no_picture(article_id: UUID, error: Exception) -> None:
    logger.warning("article %s saved without its picture (%s)", article_id, type(error).__name__)


def _keep_picture(
    article_id: UUID, load: Future[bytes], *, mode: PrivacyMode, now: datetime
) -> bool:
    try:
        data = load.result()
        media.add_media(article_id, mode=mode, files=[SimpleUploadedFile("picture", data)], now=now)
    except Exception as error:  # a site may answer with anything; the article is already saved
        _log_no_picture(article_id, error)
        return False
    return True


@transaction.atomic
def mark_items(item_ids: Sequence[UUID], *, mode: PrivacyMode, read: bool, now: datetime) -> int:
    """Mark articles read or unread; how many changed. The mark stays on this machine."""
    if len(item_ids) > MARK_MAX:
        raise TooManyItems
    items = selectors.items_to_mark(item_ids, mode=mode).filter(read_at__isnull=read)
    return items.update(read_at=now if read else None)


def mark_all_read(items: QuerySet[Item], *, newest: UUID, now: datetime) -> int:
    """Mark what is unread in `items`, a list its reader saw, up to the article `newest`.

    Ids are ordered by time and made while a fetch is stored, so an article that came after
    the list was drawn has a later one; its `first_seen_at` may be earlier than the list."""
    return items.filter(read_at__isnull=True, pk__lte=newest).update(read_at=now)
