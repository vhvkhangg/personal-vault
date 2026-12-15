from collections.abc import Callable
from datetime import timedelta
from unicodedata import normalize
from uuid import uuid4

import pytest

from apps.feed import selectors, services
from apps.feed.tests.factories import ARTICLE_URL, FEED_URL, T0, article, source
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage, SyncChange
from apps.vault.selectors import PRIMARY_NAME, EntryNotFound
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
NAMES = [vault.NewName("Tiêu đề thử", NameLanguage.VI)]
SOURCE_ERROR = (
    "Địa chỉ phải bắt đầu bằng http:// hoặc https://, ví dụ: "
    "https://vnexpress.net/rss/tin-moi-nhat.rss."
)
ARTICLE_ERROR = "Link phải bắt đầu bằng http:// hoặc https://, ví dụ: https://example.com/bai-viet."


@pytest.mark.parametrize("url", [FEED_URL, "http://example.test:8080/rss", "https://x.test"])
def test_clean_url_accepts_http_and_https_with_a_host(url: str) -> None:
    assert services.clean_url(f"  {url} \n") == url


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.test",
        "javascript:example",
        "https:///feed",
        "https://[invalid",
        "https://x.test:abc/feed",
        "https://example.test/" + "a" * 1_980,
        "",
    ],
)
def test_invalid_links_are_rejected_with_the_field_message(url: str) -> None:
    with pytest.raises(services.InvalidFeedUrl) as invalid_source:
        source(url=url)
    with pytest.raises(services.InvalidArticleUrl) as invalid_article:
        article(url=url)
    assert invalid_source.value.public_message == SOURCE_ERROR
    assert invalid_article.value.public_message == ARTICLE_ERROR
    assert not Entry.objects.filter(kind__startswith="feed.").exists()


@pytest.mark.django_db
def test_source_writes_trim_and_normalize_url_and_skip_unchanged_updates() -> None:
    received = source(url="  https://example.test/Tâm  ")
    assert received.url == "https://example.test/Tâm"
    assert received.pk.version == 7
    assert str(received) == str(received.pk)
    assert getattr(received, PRIMARY_NAME) == "Nguồn thử"
    count = SyncChange.objects.count()
    same = services.update_source(
        received.pk, mode=PUBLIC, now=T0 + timedelta(hours=1),
        changes={"url": " https://example.test/Tâm "},
    )  # fmt: skip
    assert same.rev == received.rev
    assert SyncChange.objects.count() == count
    changed = services.update_source(
        received.pk, mode=PUBLIC, now=T0 + timedelta(hours=2),
        changes={"url": "https://example.test/moi"},
    )  # fmt: skip
    assert changed.url == "https://example.test/moi"
    assert changed.rev != received.rev


@pytest.mark.django_db
def test_source_stores_nfc_and_refuses_its_composed_duplicate() -> None:
    composed = "https://example.test/rss/tiếng-việt"
    decomposed = normalize("NFD", composed)
    assert decomposed != composed
    received = source(url=decomposed)
    received.refresh_from_db()
    assert received.url == composed
    with pytest.raises(services.SourceExists):
        source(url=composed)


@pytest.mark.django_db
def test_live_sources_use_exact_addresses_and_hide_private_match_details() -> None:
    public = source()
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    for mode, address, error, message in [
        (PUBLIC, public.url, services.SourceExists, "Đã có nguồn tin với địa chỉ này."),
        (PRIVATE, hidden.url, services.SourceExists, "Đã có nguồn tin với địa chỉ này."),
        (PUBLIC, hidden.url, services.PrivateSourceExists, "Đã có trong mục riêng tư"),
    ]:
        with pytest.raises(error) as duplicate:
            services.create_source(mode=mode, now=T0, url=f" {address} ", names=NAMES)
        assert duplicate.value.public_message == message
    other = source(url=FEED_URL.upper())
    with pytest.raises(services.PrivateSourceExists):
        services.update_source(other.pk, mode=PUBLIC, now=T0, changes={"url": hidden.url})
    vault.trash_entry(public.pk, mode=PRIVATE, now=T0)
    assert source().pk != public.pk


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["source", "article"])
@pytest.mark.parametrize(
    ("nsfw", "override", "error"),
    [
        (True, None, vault.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PRIVATE, vault.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PUBLIC, vault.PublicModeCanOnlyHide),
    ],
)
def test_public_cannot_create_private_entries_or_pin_public(
    kind: str, nsfw: bool, override: Sensitivity | None, error: type[Exception]
) -> None:
    create = services.create_source if kind == "source" else services.create_article
    with pytest.raises(error):
        create(
            mode=PUBLIC, now=T0, url=FEED_URL, nsfw=nsfw, sensitivity_override=override,
            names=[vault.NewName("Tiêu đề CANARY-PRIVATE", NameLanguage.VI)],
        )  # fmt: skip
    assert not Entry.objects.filter(kind__startswith="feed.").exists()
    assert not SyncChange.objects.exists()


@pytest.mark.django_db
def test_hidden_trashed_and_missing_records_cannot_be_updated() -> None:
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    saved = article(name="Bài CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    reads = [(hidden.pk, selectors.get_source), (saved.pk, selectors.get_article)]
    patches: list[Callable[[PrivacyMode], Entry]] = [
        lambda mode: services.update_source(hidden.pk, mode=mode, now=T0, changes={"url": ""}),
        lambda mode: services.update_article(saved.pk, mode=mode, now=T0, changes={"url": ""}),
    ]
    for (entry_id, get), update in zip(reads, patches, strict=True):
        with pytest.raises(EntryNotFound):
            get(entry_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            update(PUBLIC)
        with pytest.raises(EntryNotFound):
            get(uuid4(), mode=PRIVATE)
        vault.trash_entry(entry_id, mode=PRIVATE, now=T0)
        with pytest.raises(EntryNotFound):
            update(PRIVATE)


@pytest.mark.django_db
def test_article_manual_create_update_validates_fields_and_allows_shared_link() -> None:
    first = article(summary="  Tóm tắt  ")
    second = article()
    assert first.pk != second.pk
    assert first.url == second.url == ARTICLE_URL
    assert first.site == "example.test"
    assert first.summary == "Tóm tắt"
    assert first.published_at is None
    assert str(first) == str(first.pk)
    revised = services.update_article(
        first.pk, mode=PUBLIC, now=T0 + timedelta(minutes=3),
        changes={"url": "https://www.new.test/a", "summary": " Dài ", "published_at": T0},
    )  # fmt: skip
    assert (revised.site, revised.summary, revised.published_at) == ("new.test", "Dài", T0)
    before = SyncChange.objects.count()
    assert (
        services.update_article(revised.pk, mode=PUBLIC, now=T0, changes={"summary": "Dài"}).rev
        == revised.rev
    )
    assert SyncChange.objects.count() == before
    updated = services.update_article(
        revised.pk, mode=PUBLIC, now=T0, changes={"published_at": None}
    )
    assert updated.published_at is None


@pytest.mark.django_db
def test_article_summary_limit_has_one_message_and_leaves_old_values() -> None:
    saved = article(summary=" " + "a" * 600 + " ")
    assert len(saved.summary) == 600
    with pytest.raises(services.SummaryTooLong) as invalid:
        services.update_article(
            saved.pk, mode=PUBLIC, now=T0,
            changes={"summary": "a" * 601, "url": "https://new.test/a"},
        )  # fmt: skip
    assert invalid.value.public_message == "Tóm tắt dài quá 600 ký tự."
    assert selectors.get_article(saved.pk, mode=PUBLIC).url == saved.url
    with pytest.raises(services.SummaryTooLong):
        article(summary="a" * 601)
