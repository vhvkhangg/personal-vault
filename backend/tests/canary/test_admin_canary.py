"""The canary scan of the admin without the PIN (docs/privacy.md → How it is tested).

The admin shows normal entries after the login alone, so each of its pages is opened over
the canary vault: no canary, no hidden id, a hidden id answers like an unknown one, and
every answer is the same once the hidden records are gone. Models come from the admin's own
registry and pages from its URLs: one that nobody listed here fails the test."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator
from datetime import timedelta
from decimal import Decimal
from difflib import unified_diff
from importlib import import_module
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus, urlencode
from uuid import UUID

import pytest
from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Model
from django.test import Client
from django.urls import URLPattern, URLResolver
from django.utils import timezone

from apps.assistant.models import Chunk
from apps.collection.models import Collection, CollectionItem
from apps.collection.services import add_item
from apps.fiction.models import Chapter, Fiction
from apps.fiction.services import update_fiction
from apps.film.models import Episode, Film
from apps.finance.models import WalletCheck
from apps.knowledge.models import Note
from apps.location.models import Place
from apps.media.models import Media
from apps.people.models import (
    ACCOUNT_EXISTS_MESSAGE,
    ONLY_ONE_ME_MESSAGE,
    Account,
    Credit,
    FollowDecision,
    Person,
)
from apps.portability import admin_urls as import_urls
from apps.portability.importers import IMPORTERS
from apps.portability.summaries import admin_urls as summary_urls
from apps.reader.models import Page
from apps.sync import adapters as sync_adapters
from apps.sync import services as sync
from apps.sync.models import Conflict, ConflictKind
from apps.sync.services.open_backup import LastOpened
from apps.sync.tests.conftest import SerializeCopy
from apps.sync.tests.laptop import NOW, item, record_now, with_rev
from apps.vault import admin_trash as trash_urls
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, Tag, TagGroup, WorkArc
from apps.vault.selectors import NSFW_EXACT_MESSAGE, record_token, state_token
from shared.clock import SystemClock
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.canary.factory import (
    CANARY,
    PRIVATE_EXTERNAL_ID,
    PRIVATE_FACEBOOK_ID,
    Fixtures,
    build_fixtures,
)
from tests.canary.factory import delete_private as delete_fixtures
from tests.canary.scan import _secrets
from tests.canary.test_canary import _Baseline, _baseline_vault, _test_world
from tests.helpers import make_owner_client, unlock

# A request: its path and, for a POST, its form.
type Ask = tuple[str, dict[str, Any] | None]

MODELS = sorted(admin.site._registry, key=lambda model: model._meta.label_lower)
ROW_PAGES = ("change", "delete", "history")
STANDARD_PAGES = ("changelist", "add", *ROW_PAGES)
MAX_ROWS = 12  # the fixture rows come first
HIDDEN_NOTICE = "Có xung đột cần PIN để xem."
PAGE_MODE = re.compile(r'<input type="hidden" name="pv_mode" value="(\w*)">')


def _hold(entry: Entry, kind: ConflictKind, **module_row: Any) -> UUID:
    """An open conflict on an entry: the other machine rated it, and changed `module_row`."""
    record, rev = record_now(ENTRY_ENTITY, entry.pk), new_id()
    assert record is not None
    record["entry"]["rating"] = 5
    record["module"]["row"].update(module_row)
    incoming = item(ENTRY_ENTITY, entry.pk, base=entry.rev, rev=rev,
                    record=with_rev(record, rev))  # fmt: skip
    conflict = Conflict.objects.create(
        entity=ENTRY_ENTITY, entity_id=entry.pk, kind=kind, machine="desktop", sequence=1,
        incoming=json.dumps(incoming, default=str), detected_at=SystemClock().now(),
    )  # fmt: skip
    return conflict.pk


def _normal_account() -> Account:
    """A normal account without a holder, not in the trash."""
    rows = Account.objects.filter(nsfw=False, holder=None, deleted_at__isnull=True)
    return rows.order_by("pk")[0]


def _build() -> Fixtures:
    """The canary vault, and what only the admin and sync leave behind: a conflict on a
    normal story, one on an NSFW story, one of a normal account with a hidden account, and
    a collection saved in admin while it was NSFW, so its history names a hidden item."""
    fixtures = build_fixtures()
    for ids in (fixtures.public_ids, fixtures.private_ids):
        story = Fiction.objects.filter(pk__in=ids, deleted_at__isnull=True).order_by("pk")[0]
        ids.append(_hold(story, ConflictKind.BOTH_EDITED))
    hidden = Account.objects.get(external_id=PRIVATE_EXTERNAL_ID)
    fixtures.private_ids.append(
        _hold(
            _normal_account(),
            ConflictKind.CLASH,
            platform_id=hidden.platform_id,
            external_id=PRIVATE_EXTERNAL_ID,
        )
    )
    make_owner_client()  # the one account: the history below belongs to it
    _save_collection_while_it_was_nsfw(fixtures)
    _back_up()
    return fixtures


def _back_up() -> None:
    """A real backup of this vault. It leaves out that the test app's migrations ran, or the child
    process, which does not have that app, would call the backup one of a newer app."""
    test_app = MigrationRecorder.Migration.objects.filter(app="canarytest")
    rows = list(test_app)
    assert rows
    test_app.delete()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sync_adapters, "database_copy", SerializeCopy())  # inside a transaction
        assert sync.backup_now(now=NOW) == f"laptop-{BACKUP}.bak.age"
    MigrationRecorder.Migration.objects.bulk_create(rows)


def _form_of(client: Client, url: str) -> dict[str, Any]:
    """What an opened add or change page sends back when nothing is typed."""
    page = client.get(url)
    assert page.status_code == 200, url
    forms = [page.context["adminform"].form]
    for inline in page.context["inline_admin_formsets"]:
        forms += [inline.formset.management_form, *inline.formset.initial_forms]
    values = {field.html_name: field.value() for form in forms for field in form}
    [made_in] = PAGE_MODE.findall(page.content.decode())
    return {
        "pv_mode": made_in,
        **{name: value for name, value in values.items() if value not in (None, False)},
    }


def _save_collection_while_it_was_nsfw(fixtures: Fixtures) -> None:
    assert fixtures.public_collection is not None
    client = _with_pin()
    shelf = Entry.objects.filter(pk=fixtures.public_collection)
    shelf.update(nsfw=True)  # past the services: they would take its items out
    url = f"/admin/collection/collection/{fixtures.public_collection}/change/"
    form = _form_of(client, url)
    hidden = CollectionItem.objects.get(
        collection=fixtures.public_collection, pk__in=fixtures.private_ids
    )
    [prefix] = [
        name.removesuffix("-id") for name, value in form.items()
        if name.endswith("-id") and str(value) == str(hidden.pk)
    ]  # fmt: skip
    form[f"{prefix}-note"] = f"synthetic other note {CANARY}"
    assert client.post(url, form).status_code == 302
    message = LogEntry.objects.get(object_id=str(fixtures.public_collection)).change_message
    assert str(hidden.pk) in message
    shelf.update(nsfw=False)


def _delete_private(fixtures: Fixtures) -> None:
    delete_fixtures(fixtures)
    Conflict.objects.filter(pk__in=fixtures.private_ids).delete()


@pytest.fixture(scope="module")
def baseline(
    django_db_setup: None, django_db_blocker: Any, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[_Baseline]:
    with (
        django_db_blocker.unblock(),
        _baseline_vault(tmp_path_factory.mktemp("admin-canary-drive"), build=_build) as built,
        django_db_blocker.block(),
    ):
        yield built


@pytest.fixture
def fixtures(baseline: _Baseline, tmp_path: Path) -> Iterator[Fixtures]:
    with _test_world(baseline, tmp_path / "drive") as built:
        yield built


def _logged_in() -> Client:
    client = Client()
    client.force_login(get_user_model().objects.get())
    return client


@pytest.fixture
def owner(fixtures: Fixtures) -> Client:
    return _logged_in()  # without the PIN


def _with_pin() -> Client:
    client = _logged_in()
    unlock(client)
    return client


# --- the pages --------------------------------------------------------------------------


def _page_names(patterns: Iterable[object], prefix: str = "") -> Iterator[str]:
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _page_names(pattern.url_patterns, prefix)
        elif isinstance(pattern, URLPattern):
            yield prefix + (pattern.name or str(pattern.pattern))


def _all_page_names() -> set[str]:
    return {
        *_page_names(admin.site.get_urls()),
        *_page_names(import_urls.urlpatterns, "import:"),
        *_page_names(summary_urls.urlpatterns, "summaries:"),
        *_page_names(trash_urls.urlpatterns, "trash:"),
    }


def _standard_names() -> set[str]:
    return {
        f"{model._meta.app_label}_{model._meta.model_name}_{page}"
        for model in MODELS
        for page in STANDARD_PAGES
    }


def _ids_and_an_unknown_one(fixtures: Fixtures, *more: UUID) -> list[UUID]:
    hidden = Entry.objects.filter(pk__in=fixtures.private_ids).values_list("pk", flat=True)
    return [*more, *hidden, fixtures.missing_id]


def _reader_paths(fixtures: Fixtures, path: str) -> list[Ask]:
    pages = Page.objects.values_list("pk", flat=True)
    return [(path.format(pk), None) for pk in _ids_and_an_unknown_one(fixtures, *pages)]


def _on_site(fixtures: Fixtures) -> list[Ask]:
    kind = ContentType.objects.get_for_model(Fiction).pk
    return [(f"/admin/r/{kind}/{pk}/", None) for pk in _ids_and_an_unknown_one(fixtures)]


def _nearby_asks(fixtures: Fixtures) -> list[Ask]:
    page = "/admin/location/place/nearby/"
    places = Place.objects.values_list("pk", flat=True)
    typed = {"coordinates": "11.930501, 108.447901", "radius": "30", "pv_mode": "PUBLIC"}
    return [
        (page, None),
        *(
            (f"{page}?place={pk}&radius=30", None)
            for pk in _ids_and_an_unknown_one(fixtures, *places)
        ),
        (page, typed),
    ]


def _note_page_asks(fixtures: Fixtures) -> list[Ask]:
    """Every note; one links to the name of a hidden story (`factory._knowledge_notes`)."""
    notes = Note.objects.values_list("pk", flat=True)
    return [
        (f"/admin/knowledge/note/read/{pk}", None)
        for pk in _ids_and_an_unknown_one(fixtures, *notes)
    ]


OLD = "/admin/sync/machine/old/"
OPEN_BACKUP = "apps.sync.services.open_backup"  # the package names its function so
BACKUP, NO_BACKUP = "20261201-160000", "20200101-000000"  # the one of `_back_up` (NOW), and none
SEARCH = "/admin/assistant/chunk/search/"
CHECK = "/admin/people/account/check/"
PICTURE_CHECK = "/admin/media/media/check/"
WARD_PICKER = "/admin/autocomplete/?app_label=location&model_name=place&field_name=ward&term="


def _old_records(fixtures: Fixtures) -> list[Ask]:
    entries = [f"{ENTRY_ENTITY}/{pk}/" for pk in _ids_and_an_unknown_one(fixtures)]
    hidden = Credit.objects.filter(pk__in=fixtures.private_ids).values_list("pk", flat=True)
    assert hidden
    credits = [f"people.credit/{pk}/" for pk in (*hidden, fixtures.missing_id)]
    hidden_chapters = Chapter.objects.filter(pk__in=fixtures.private_ids).values_list(
        "pk", flat=True
    )
    assert hidden_chapters
    chapters = [f"fiction.chapter/{pk}/" for pk in (*hidden_chapters, fixtures.missing_id)]
    hidden_episodes = Episode.objects.filter(pk__in=fixtures.private_ids).values_list(
        "pk", flat=True
    )
    assert hidden_episodes
    episodes = [f"film.episode/{pk}/" for pk in (*hidden_episodes, fixtures.missing_id)]
    hidden_arcs = WorkArc.objects.filter(pk__in=fixtures.private_ids).values_list("pk", flat=True)
    assert hidden_arcs
    arcs = [f"vault.workarc/{pk}/" for pk in (*hidden_arcs, fixtures.missing_id)]
    post = {"here_rev": str(fixtures.missing_id), "pick-fiction.fiction.review": "there"}
    return [
        (f"{OLD}{stamp}/{record}", form)
        for stamp in (BACKUP, NO_BACKUP)
        for record in (*entries, *credits, *chapters, *episodes, *arcs)
        for form in (None, post)
    ]


def _summary_ids(fixtures: Fixtures) -> tuple[list[UUID], list[UUID]]:
    public = [
        *Fiction.objects.filter(pk__in=fixtures.public_ids, deleted_at__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)[:1],
        *Film.objects.filter(pk__in=fixtures.public_ids, deleted_at__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)[:1],
    ]
    hidden = [
        *Fiction.objects.filter(pk__in=fixtures.private_ids)
        .order_by("pk")
        .values_list("pk", flat=True),
        *Film.objects.filter(pk__in=fixtures.private_ids)
        .order_by("pk")
        .values_list("pk", flat=True),
        fixtures.missing_id,
    ]
    return public, hidden


def _summary_page_asks(fixtures: Fixtures) -> list[Ask]:
    public, hidden = _summary_ids(fixtures)
    asks: list[Ask] = []
    for pk in (*public, *hidden):
        url = f"/admin/summaries/{pk}/"
        asks += [
            (url, None),
            (url, {"action": "prompt", "pv_mode": "PUBLIC", "scope": "whole"}),
            (url, {"action": "preview", "pv_mode": "PUBLIC", "pasted": "## Tóm tắt toàn bộ\nThử"}),
            (
                url,
                {
                    "action": "import",
                    "pv_mode": "PUBLIC",
                    "fingerprint": "stale",
                    "chosen": ["summary"],
                },
            ),
            (url, {"action": "cancel", "pv_mode": "PUBLIC"}),
        ]
    return asks


def _summary_text_asks(fixtures: Fixtures) -> list[Ask]:
    public, hidden = _summary_ids(fixtures)
    return [
        (f"/admin/summaries/{pk}/text/", form)
        for pk in (*public, *hidden)
        for form in (None, {"pv_mode": "PUBLIC", "scope": "whole"})
    ]


def _summary_export_asks(fixtures: Fixtures) -> list[Ask]:
    public, hidden = _summary_ids(fixtures)
    return [(f"/admin/summaries/{pk}/export/", None) for pk in (*public, *hidden)]


def _trash_entries(fixtures: Fixtures) -> tuple[Entry, Entry]:
    public = (
        Entry.objects.filter(pk__in=fixtures.public_ids, deleted_at__isnull=False)
        .exclude(kind="finance.wallet")
        .order_by("pk")[0]
    )
    hidden = Entry.objects.filter(pk__in=fixtures.private_ids, deleted_at__isnull=False).order_by(
        "pk"
    )[0]
    return public, hidden


def _trash_item_post(entry_id: UUID, token: str) -> dict[str, str]:
    return {
        "pv_mode": "PUBLIC",
        "trash_kind": "entry",
        "id": str(entry_id),
        "pv_state": token,
    }


def _trash_list_asks(_: Fixtures) -> list[Ask]:
    return [
        ("/admin/trash/", None),
        ("/admin/trash/?kind=fiction.fiction", None),
        ("/admin/trash/?kind=collection.collection", None),
        ("/admin/trash/?kind=media.media", None),
        ("/admin/trash/?kind=unknown.kind", None),
        ("/admin/trash/?page=2", None),
    ]


def _trash_confirm_delete_asks(fixtures: Fixtures) -> list[Ask]:
    public, hidden = _trash_entries(fixtures)
    hidden_token = record_token((hidden,))
    return [
        ("/admin/trash/delete/confirm/", None),
        ("/admin/trash/delete/confirm/", _trash_item_post(public.pk, record_token((public,)))),
        ("/admin/trash/delete/confirm/", _trash_item_post(hidden.pk, hidden_token)),
        ("/admin/trash/", None),
        ("/admin/trash/delete/confirm/", _trash_item_post(fixtures.missing_id, hidden_token)),
        ("/admin/trash/", None),
    ]


def _trash_item_action_asks(path: str, fixtures: Fixtures) -> list[Ask]:
    _, hidden = _trash_entries(fixtures)
    hidden_token = record_token((hidden,))
    return [
        (path, None),
        (path, _trash_item_post(hidden.pk, hidden_token)),
        ("/admin/trash/", None),
        (path, _trash_item_post(fixtures.missing_id, hidden_token)),
        ("/admin/trash/", None),
    ]


def _trash_confirm_empty_asks(_: Fixtures) -> list[Ask]:
    return [
        ("/admin/trash/empty/confirm/", None),
        ("/admin/trash/empty/confirm/", {"pv_mode": "PUBLIC"}),
        ("/admin/trash/empty/confirm/", {"pv_mode": "PUBLIC", "kind": "fiction.fiction"}),
    ]


def _trash_empty_asks(_: Fixtures) -> list[Ask]:
    return [
        ("/admin/trash/empty/", None),
        ("/admin/trash/empty/", {"pv_mode": "PUBLIC", "pv_state": "stale"}),
        ("/admin/trash/", None),
        (
            "/admin/trash/empty/",
            {"pv_mode": "PUBLIC", "pv_state": "stale", "kind": "fiction.fiction"},
        ),
    ]


# Every admin page besides the standard ones of a model, with the requests to send.
CUSTOM_PAGES: dict[str, Callable[[Fixtures], list[Ask]]] = {
    "index": lambda _: [("/admin/", None)],
    "app_list": lambda _: [
        (f"/admin/{label}/", None) for label in sorted({m._meta.app_label for m in MODELS})
    ],
    "password_change": lambda _: [("/admin/password_change/", None)],
    "password_change_done": lambda _: [("/admin/password_change/done/", None)],
    "jsi18n": lambda _: [("/admin/jsi18n/", None)],
    "autocomplete": lambda _: [(f"{WARD_PICKER}{term}", None) for term in ("Bến", CANARY)],
    "view_on_site": _on_site,
    "location_place_nearby": _nearby_asks,
    "knowledge_note_read": _note_page_asks,
    "(?P<url>.*)$": lambda _: [("/admin/nowhere/", None)],
    "finance_ledger_report": lambda f: _ledger_report_asks(f),
    "finance_ledger_budgets": lambda f: _ledger_budgets_asks(f),
    "finance_ledger_review": lambda f: _ledger_review_asks(f),
    "finance_ledger_review_mails": lambda f: _ledger_review_mails_asks(f),
    "finance_ledger_review_mail_skip": lambda f: _ledger_review_mail_skip_asks(f),
    "finance_ledger_review_mail_tail": lambda f: _ledger_review_mail_tail_asks(f),
    "finance_ledger_mail": lambda f: _ledger_mail_asks(f),
    "finance_ledger_mail_connect": lambda _: [
        ("/admin/finance/ledgerentry/mail/connect/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
    ],
    "finance_ledger_mail_reconnect": lambda _: [
        ("/admin/finance/ledgerentry/mail/reconnect/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
    ],
    "finance_ledger_mail_preview": lambda _: [
        ("/admin/finance/ledgerentry/mail/preview/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
    ],
    "finance_ledger_mail_start": lambda _: [
        ("/admin/finance/ledgerentry/mail/start/", {"read_from": ""}),
        ("/admin/finance/ledgerentry/mail/", None),
    ],
    "finance_ledger_mail_read": lambda _: [
        ("/admin/finance/ledgerentry/mail/read/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
    ],
    "finance_ledger_mail_disconnect": lambda _: [
        ("/admin/finance/ledgerentry/mail/disconnect/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
    ],
    "finance_ledger_mail_reopen": lambda f: _ledger_mail_reopen_asks(f),
    "finance_recurring_reopen": lambda f: _recurring_reopen_asks(f),
    "finance_ledger_duplicates": lambda f: [
        ("/admin/finance/ledgerentry/duplicates/", None),
        (f"/admin/finance/ledgerentry/duplicates/?entry={f.private_ids[0]}", None),
        (f"/admin/finance/ledgerentry/duplicates/?entry={f.missing_id}", None),
        (
            "/admin/finance/ledgerentry/duplicates/",
            {"entries": str(f.private_ids[0]), "pv_state": "wrong"},
        ),
        ("/admin/finance/ledgerentry/duplicates/", None),
        (
            "/admin/finance/ledgerentry/duplicates/",
            {"entries": str(f.missing_id), "pv_state": "wrong"},
        ),
        ("/admin/finance/ledgerentry/duplicates/", None),
    ],
    "finance_wallet_checks": lambda f: [
        (f"/admin/finance/wallet/{f.public_wallet}/checks/", None),
        (f"/admin/finance/wallet/{f.public_wallet}/checks/", {"balance": "bad"}),
        (f"/admin/finance/wallet/{f.private_ids[0]}/checks/", None),
        (f"/admin/finance/wallet/{f.missing_id}/checks/", None),
    ],
    "finance_wallet_check": lambda f: _wallet_check_asks(f),
    "people_check": lambda _: [
        (CHECK, None),
        (CHECK, {"text": "https://www.tiktok.com/@synthetic_nobody", "platform": ""}),
        (CHECK, {"text": f"https://www.facebook.com/profile.php?id={PRIVATE_FACEBOOK_ID}",
                 "platform": ""}),
    ],
    "reader_page_read_start": lambda _: [("/admin/reader/page/read/", None)],
    "reader_page_read": lambda f: _reader_paths(f, "/admin/reader/page/read/{}"),
    "assistant_chunk_search": lambda _: [
        (SEARCH, None),
        *((SEARCH, {"q": text, "scope": "all"}) for text in ("quartz", "reticentname", CANARY)),
    ],
    "assistant_chunk_lookup": lambda f: _reader_paths(f, "/admin/assistant/chunk/lookup/{}/"),
    "assistant_chunk_ask": lambda _: [("/admin/assistant/chunk/ask/", None)],
    "media_media_check": lambda _: [(PICTURE_CHECK, None)],
    # Nothing is mended here: a worker starts when the transaction of the test ends.
    "media_media_check_start": lambda _: [
        (f"{PICTURE_CHECK}start/", None),
        (f"{PICTURE_CHECK}start/", {"pv_mode": "PUBLIC"}),
        (PICTURE_CHECK, None),
    ],
    "media_media_repair": lambda _: [
        (f"{PICTURE_CHECK}repair/", None),
        (f"{PICTURE_CHECK}repair/", {"pv_mode": "PUBLIC"}),
        (PICTURE_CHECK, None),
    ],
    "sync_folder": lambda _: [("/admin/sync/machine/folder/", None)],
    "sync_restore": lambda _: [("/admin/sync/machine/restore/", None)],
    "sync_old": lambda _: [(OLD, None)],
    "sync_old_entry": lambda f: [
        (f"{OLD}entry/{pk}/", None) for pk in _ids_and_an_unknown_one(f)
    ],
    "sync_old_backup": lambda _: [
        (f"{OLD}{stamp}/", form)
        for stamp in (BACKUP, NO_BACKUP)
        for form in (None, {"q": CANARY}, {"q": "synthetic", "page": "2"})
    ],
    "sync_old_record": _old_records,
    "import:import": lambda _: [
        (f"/admin/import/{importer.module}/", None) for importer in IMPORTERS.all()
    ],
    "import:template": lambda _: [
        (f"/admin/import/{importer.module}/template.csv", None) for importer in IMPORTERS.all()
    ],
    "summaries:page": _summary_page_asks,
    "summaries:text": _summary_text_asks,
    "summaries:export": _summary_export_asks,
    "trash:list": _trash_list_asks,
    "trash:restore": lambda f: _trash_item_action_asks("/admin/trash/restore/", f),
    "trash:confirm_delete": _trash_confirm_delete_asks,
    "trash:delete": lambda f: _trash_item_action_asks("/admin/trash/delete/", f),
    "trash:confirm_empty": _trash_confirm_empty_asks,
    "trash:empty": _trash_empty_asks,
}  # fmt: skip

_ANSWER = "shows the answers of /api/assistant/answers, which test_canary probes"
_SYNC = "a button that answers with a redirect or a fixed text: tested in apps/sync"
ELSEWHERE = {
    "login": "before the login: Django's own page",
    "logout": "ends the session: tested in apps/users",
    "auth_user_password_change": "only a redirect: tested in apps/users (test_privacy_http)",
    "assistant_chunk_answer": _ANSWER,
    "assistant_chunk_answer_part": _ANSWER,
    "assistant_chunk_answer_stop": _ANSWER,
    "assistant_chunk_vectors": "starts a job: a fixed text",
    "assistant_chunk_reindex": "starts a job: a fixed text",
    "reader_page_scan": "reads the owner's folder: tested in apps/reader",
    "feed_item_fetch_all": "fetches feeds: tested in apps/feed",
    "feed_item_mark_read": "answers with a redirect and a count: tested in apps/feed",
    "sync_sync_now": _SYNC,
    "sync_backup_now": _SYNC,
    "sync_ask_resend": _SYNC,
    "sync_turn_on": _SYNC,
    "sync_look_folder": _SYNC,
    "sync_rename": _SYNC,
    "sync_conflict_keep": "a hidden id is 404: tested in apps/sync (test_public_sync)",
    "sync_conflict_take": "a hidden id is 404: tested in apps/sync (test_public_sync)",
    "sync_conflict_fields": "a hidden id is 404: tested in apps/sync (test_public_sync)",
}


def _says_a_hidden_one_exists(ask: Ask) -> bool:
    """The quick check of a hidden account's own id says that it exists, by a fixed text
    (docs/privacy.md → Dedup): the one request whose answer differs by design."""
    return ask[0] == CHECK and ask[1] is not None and PRIVATE_FACEBOOK_ID in ask[1]["text"]


# --- one answer --------------------------------------------------------------------------


def _send(client: Client, ask: Ask) -> tuple[int, str]:
    """Status and everything sent, with what is new at each render blanked."""
    path, form = ask
    response = client.get(path) if form is None else client.post(path, form)
    new_each_time = {"Content-Length", "Expires", "Last-Modified"}
    headers = "\n".join(
        f"{name}: {value}" for name, value in response.items() if name not in new_each_time
    )
    body = b"".join(response.streaming_content) if response.streaming else response.content  # type: ignore[attr-defined]
    text = f"{headers}\n{body.decode()}"
    text = re.sub(r'(name="csrfmiddlewaretoken" value=)"\w+"', r"\1", text)
    return response.status_code, text


def _comparable(text: str) -> str:
    """Without the parts that differ by design: the notice that a hidden conflict waits (a yes or
    no the owner asked for), the stale-form token, a digest of the row, and one number."""
    text = re.sub(r'(name="pv_state" value=)"\w+"', r"\1", text)
    text = text.replace(f"<p>{HIDDEN_NOTICE}</p>", "")
    # "Kiểm tra ảnh" alone counts the pictures of a normal entry in the trash, which
    # `_delete_private` takes away too. The number itself: `test_the_picture_check_page_...`.
    text = re.sub(r"\d+(?= ảnh\. 1 ảnh thiếu trên Google Drive)", "", text)
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def _check_same_without_hidden(
    client: Client, asks: list[Ask], answers: list[tuple[int, str]], fixtures: Fixtures
) -> None:
    """Every answer is the same once the hidden records are gone."""
    _delete_private(fixtures)
    found = []
    for ask, (status, text) in zip(asks, answers, strict=True):
        status_after, after = _send(client, ask)
        old, new = [f"{status}", *_comparable(text).splitlines()], _comparable(after).splitlines()
        changed = unified_diff(old, [f"{status_after}", *new], lineterm="", n=0)
        found += [f"{ask[0]}: {line.strip()[:200]}" for line in list(changed)[2:]]
    assert not found, "\n".join(found[:40])


def _leaks(text: str, ask: Ask, secrets: list[str]) -> list[str]:
    """The secrets in the answer that the request itself did not send."""
    path, form = ask
    sent = f"{unquote_plus(path)} {json.dumps(form, ensure_ascii=False, default=str)}"
    found = [secret for secret in secrets if secret in text and secret not in sent]
    return [f"{path} {form}: {secret}" for secret in found]


def _hidden_rows(model: type[Model], fixtures: Fixtures) -> list[Any]:
    pks = set(model._base_manager.values_list("pk", flat=True))
    return [pk for pk in fixtures.private_ids if pk in pks]


# --- a model's own pages ------------------------------------------------------------------


def _list_url(model: type[Model]) -> str:
    return f"/admin/{model._meta.app_label}/{model._meta.model_name}/"


def _filter_queries(client: Client, url: str) -> set[str]:
    """The link of every value of every filter that the list offers."""
    response = client.get(url)
    assert response.status_code == 200, url
    changelist = response.context["cl"]
    return {
        choice["query_string"]
        for spec in changelist.filter_specs
        for choice in spec.choices(changelist)
    }


def _model_asks(model: type[Model], fixtures: Fixtures, owner: Client) -> list[Ask]:
    """The list, each filter value (those offered with the PIN too: a forged one says
    nothing), searches, the add page, and the pages and delete confirmations of normal rows."""
    url = _list_url(model)
    names = [name for name in fixtures.private_names if CANARY not in name][:2]
    searches = [CANARY, "synthetic", "reticentname", *names]
    asks: list[Ask] = [(url, None), (f"{url}add/", None)]
    asks += [(f"{url}?{urlencode({'q': text})}", None) for text in searches]
    queries = _filter_queries(owner, url) | _filter_queries(_with_pin(), url)
    asks += [(f"{url}{query}", None) for query in sorted(queries)]
    listed = [row.pk for row in owner.get(url).context["cl"].result_list]
    rows = sorted(listed, key=lambda pk: pk not in fixtures.public_ids)[:MAX_ROWS]
    asks += [(f"{url}{pk}/{page}/", None) for pk in rows for page in ROW_PAGES]
    if rows:
        chosen = {"action": "delete_selected", "_selected_action": [str(pk) for pk in rows]}
        asks.append((url, chosen))
    return asks


def _model_secrets(model: type[Model], fixtures: Fixtures) -> list[str]:
    secrets = _secrets(fixtures)
    if model is not SyncChange:
        return secrets
    # The outbox names records by the NSFW rule alone: a normal one whose entry is in the
    # trash may be there, unlike on the other pages.
    normal = {
        *Media.objects.filter(entry__nsfw=False).values_list("pk", flat=True),
        *Credit.objects.filter(work__nsfw=False, person__nsfw=False).values_list("pk", flat=True),
    }
    return [s for s in secrets if s not in {str(pk) for pk in normal} | {pk.hex for pk in normal}]


# --- tests ----------------------------------------------------------------------------------


def test_every_admin_page_is_scanned_or_listed_with_a_reason() -> None:
    legacy = {"<path:object_id>/"}  # Django's redirect to the change page
    custom = _all_page_names() - _standard_names() - legacy
    assert custom == set(CUSTOM_PAGES) | set(ELSEWHERE)
    assert not set(CUSTOM_PAGES) & set(ELSEWHERE)


@pytest.mark.django_db
@pytest.mark.parametrize("name", CUSTOM_PAGES)
def test_a_custom_admin_page_hides_nsfw_without_the_pin(
    name: str, fixtures: Fixtures, owner: Client
) -> None:
    asks, secrets = CUSTOM_PAGES[name](fixtures), _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []
    unknown = str(fixtures.missing_id)
    by_request = {
        (ask[0], None if ask[1] is None else ask[1].get("action", "")): answer
        for ask, answer in zip(asks, answers, strict=True)
    }
    for (path, action), (status, text) in by_request.items():
        for pk in fixtures.private_ids:
            if str(pk) in path:
                expected_status, expected = by_request[(path.replace(str(pk), unknown), action)]
                assert (status, text.replace(str(pk), unknown)) == (expected_status, expected)
    same = [
        (ask, answer)
        for ask, answer in zip(asks, answers, strict=True)
        if not _says_a_hidden_one_exists(ask)
    ]
    assert len(asks) - len(same) == (name == "people_check")
    _check_same_without_hidden(
        owner, [ask for ask, _ in same], [answer for _, answer in same], fixtures
    )


# `Chunk` is left out: its admin has no list and no page of a row, only the search, lookup
# and ask pages, which CUSTOM_PAGES has.
@pytest.mark.django_db
@pytest.mark.parametrize(
    "model", [m for m in MODELS if m is not Chunk], ids=lambda model: model._meta.label_lower
)
def test_the_pages_of_a_model_hide_nsfw_without_the_pin(
    model: type[Model], fixtures: Fixtures, owner: Client
) -> None:
    asks, secrets = _model_asks(model, fixtures, owner), _model_secrets(model, fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert answers[0][0] == 200  # the list opens after the login alone
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []
    for (path, _), (status, text) in zip(asks, answers, strict=True):
        if path.endswith(("/add/", "/change/")) and status == 200:
            # Once in admin's own form, and in the form a conflict has for a side per field.
            carriers = 1 + text.count('<form method="post" id="pick-fields"')
            assert PAGE_MODE.findall(text) == ["PUBLIC"] * carriers, path

    url, unknown = _list_url(model), str(fixtures.missing_id)
    for page in ROW_PAGES:
        status, expected = _send(owner, (f"{url}{unknown}/{page}/", None))
        owner.get("/admin/")  # shows and drops the message "no such row"
        for pk in _hidden_rows(model, fixtures):
            answer = _send(owner, (f"{url}{pk}/{page}/", None))
            assert (answer[0], answer[1].replace(str(pk), unknown)) == (status, expected)
            assert not _leaks(owner.get("/admin/").content.decode(), (str(pk), None), secrets)

    if model is SyncChange:
        return  # compared by record in the next test
    _check_same_without_hidden(owner, asks, answers, fixtures)


def test_chunk_has_no_page_of_its_own() -> None:
    of_chunks = {name for name in _all_page_names() if name.startswith("assistant_chunk_")}
    assert of_chunks <= set(CUSTOM_PAGES) | set(ELSEWHERE)


@pytest.mark.django_db
def test_a_waiting_import_hides_its_nsfw_files_without_the_pin(
    fixtures: Fixtures, owner: Client
) -> None:
    hidden_name = next(name for name in fixtures.private_names if CANARY not in name)
    files = {
        f"{CANARY} một.md": f"---\nNSFW: true\n---\n# {hidden_name} {CANARY}\n\n{CANARY}",
        f"{CANARY} hai.md": f"---\nNSFW: false\nNSFW: true\n---\n# {hidden_name}\n\n{CANARY}",
        "synthetic new story.md": "---\nNSFW: false\n---\n# Synthetic new story\n\nBody",
    }
    url = "/admin/import/fiction/"
    sent = [SimpleUploadedFile(name, text.encode()) for name, text in files.items()]
    uploaded = owner.post(url, {"action": "preview", "file": sent}).content.decode()
    # The page of the file that waits, and a click on "Nhập": neither request names it.
    asks: list[Ask] = [(url, None), (url, {"action": "import", "chosen": ["1"]})]
    answers = [_send(owner, ask) for ask in asks]
    for text in (uploaded, *(text for _, text in answers)):
        assert _leaks(text, (url, None), _secrets(fixtures)) == []
        assert "Synthetic new story" in text
        assert "File 1" in text
    _check_same_without_hidden(owner, asks, answers, fixtures)


def _posts_naming(owner: Client, fixtures: Fixtures, entry_id: UUID) -> list[Ask]:
    """Each form that links to an entry, sent with this one: holder, source, collection,
    chapter (GET pre-filled and POST with a chapter number the hidden story already has)."""
    account = f"{_list_url(Account)}{_normal_account().pk}/change/"
    live = Film.objects.filter(nsfw=False, deleted_at__isnull=True)
    films = live.exclude(adapted_from__nsfw=True)  # such a one keeps its link anyway
    film = f"{_list_url(Film)}{films.order_by('pk')[0].pk}/change/"
    shelf = f"/admin/collection/collection/{fixtures.public_collection}/change/"
    shelf_form = _form_of(owner, shelf)
    new_row = f"items-{shelf_form['items-INITIAL_FORMS']}-entry"
    chapter_add = f"{_list_url(Chapter)}add/"
    chapter_form = {
        **_form_of(owner, chapter_add),
        "story": str(entry_id),
        "kind": "chapter",
        "number": "2",
    }
    episode_add = f"{_list_url(Episode)}add/"
    episode_form = {
        **_form_of(owner, episode_add),
        "film": str(entry_id),
        "season": "1",
        "first": "1",
        "last": "2",
    }
    arc_add = f"{_list_url(WorkArc)}add/"
    arc_form = {
        **_form_of(owner, arc_add),
        "entry": str(entry_id),
        "name": "Giai đoạn thử",
        "first_text": "1",
        "last_text": "5",
    }
    return [
        (account, {**_form_of(owner, account), "holder": str(entry_id)}),
        (film, {**_form_of(owner, film), "adapted_from": str(entry_id)}),
        (shelf, {**shelf_form, new_row: str(entry_id)}),
        (f"{chapter_add}?story={entry_id}", None),
        (chapter_add, chapter_form),
        (f"{episode_add}?film={entry_id}", None),
        (episode_add, episode_form),
        (f"{arc_add}?entry={entry_id}", None),
        (f"{arc_add}?entry={entry_id}", None),
        (arc_add, arc_form),
    ]


@pytest.mark.django_db
def test_a_post_that_names_a_hidden_entry_is_answered_like_an_unknown_one(
    fixtures: Fixtures, owner: Client
) -> None:
    secrets = _secrets(fixtures)
    person = Person.objects.filter(nsfw=True, deleted_at__isnull=True).order_by("pk")[0]
    story = Fiction.objects.filter(nsfw=True, deleted_at__isnull=True).order_by("pk")[0]
    hidden_film = Film.objects.filter(nsfw=True, deleted_at__isnull=True).order_by("pk")[0]
    assert Chapter.objects.filter(
        story=story, volume=0, kind="chapter", number=Decimal("2")
    ).exists()
    assert Episode.objects.filter(film=hidden_film, season=1, number=1).exists()
    assert WorkArc.objects.filter(entry=story).exists()
    assert WorkArc.objects.filter(entry=hidden_film).exists()
    asks: list[Ask] = []
    answers = []
    for index, hidden in enumerate(
        (person, story, story, story, story, hidden_film, hidden_film, story, hidden_film, story)
    ):
        ask = _posts_naming(owner, fixtures, hidden.pk)[index]
        unknown = _posts_naming(owner, fixtures, fixtures.missing_id)[index]
        status, text = _send(owner, ask)
        assert status == 200  # a form error (or the add page with ?story=)
        text = text.replace(str(hidden.pk), str(fixtures.missing_id))
        assert _leaks(text, (ask[0], None), secrets) == []
        assert (status, text) == _send(owner, unknown)
        asks.append(unknown)
        answers.append((status, text))
    _check_same_without_hidden(owner, asks, answers, fixtures)


@pytest.mark.django_db
def test_a_post_that_clashes_with_a_hidden_record_gets_only_the_fixed_text(
    fixtures: Fixtures, owner: Client
) -> None:
    """These answers say that a hidden one exists, by design (docs/privacy.md → Dedup);
    another mistake on the same form changes nothing about it."""
    creators = Person.objects.filter(nsfw=False, role="creator", deleted_at__isnull=True)
    person = f"{_list_url(Person)}{creators.order_by('pk')[0].pk}/change/"
    account = f"{_list_url(Account)}{_normal_account().pk}/change/"
    hidden = Account.objects.get(external_id=PRIVATE_EXTERNAL_ID)
    me = {"role": "me", "birth_day": "31", "birth_month": "2"}
    clash = {
        "platform": str(hidden.platform_id), "external_id": PRIVATE_EXTERNAL_ID,
        "new_status": "followed", "new_decided_on": "2999-01-01",
    }  # fmt: skip
    for url, change in (
        (f"{_list_url(Person)}add/", {**me, "name": "Synthetic new person"}),
        (person, me),
        (f"{_list_url(Account)}add/", {**clash, "name": "Synthetic new account"}),
        (account, clash),
    ):
        status, text = _send(owner, (url, {**_form_of(owner, url), **change}))
        assert status == 200, url  # a form error
        assert text.count(NSFW_EXACT_MESSAGE) == 1, url
        for told in (ONLY_ONE_ME_MESSAGE, ACCOUNT_EXISTS_MESSAGE):
            assert told not in text, url
        shown = text.replace(PRIVATE_EXTERNAL_ID, "")  # the form shows what was typed
        assert _leaks(shown, (url, None), _secrets(fixtures)) == []


@pytest.mark.django_db
def test_the_outbox_differs_only_by_normal_records_linked_to_an_nsfw_entry(
    fixtures: Fixtures, owner: Client
) -> None:
    """Such a record is left out while the link is there, as a conflict on it is hidden."""
    url = f"{_list_url(SyncChange)}?all="

    def listed() -> set[UUID]:
        return {row.entity_id for row in owner.get(url).context["cl"].result_list}

    linked = {
        *Film.objects.filter(nsfw=False, adapted_from__nsfw=True).values_list("pk", flat=True),
        *Account.objects.filter(nsfw=False, holder__nsfw=True).values_list("pk", flat=True),
    }
    assert linked
    before = listed()
    _delete_private(fixtures)  # with the normal pictures and credit of a trashed entry
    assert listed() == (before - set(fixtures.private_ids)) | linked
    assert not linked & before


@pytest.mark.django_db
def test_with_the_pin_the_lists_show_the_canary(fixtures: Fixtures, owner: Client) -> None:
    """Positive control: a scan that finds nothing with the PIN either proves nothing."""
    unlock(owner)
    secrets = _secrets(fixtures)
    with_hidden = {m for m in MODELS if m is not Chunk and _hidden_rows(m, fixtures)}
    assert with_hidden >= {
        Fiction, Chapter, Film, Episode, Person, Account, Credit, FollowDecision, Media, Tag,
        TagGroup, WorkArc, Conflict, Collection,
    }  # fmt: skip
    for model in with_hidden:
        _, text = _send(owner, (_list_url(model), None))
        assert any(secret in text for secret in secrets), model
    outbox = _send(owner, (f"{_list_url(SyncChange)}?all=", None))[1]
    assert any(str(pk) in outbox for pk in fixtures.private_ids)
    [shelf] = Collection.objects.filter(nsfw=True, deleted_at__isnull=True, rule__isnull=True)
    page = owner.get(f"{_list_url(Collection)}{shelf.pk}/change/")
    [shown] = page.context["inline_admin_formsets"][0].formset.initial_forms
    assert CANARY in shown.initial["note"]
    # The mixed ones stay out of it, and out of the normal collection, with the PIN too.
    assert CollectionItem.objects.filter(collection=shelf).count() == 3
    normal = owner.get(f"{_list_url(Collection)}{fixtures.public_collection}/change/")
    assert f"synthetic item note {CANARY}" not in normal.content.decode()
    assert f"Chú thích {CANARY}" in _send(owner, (_list_url(Media), None))[1]
    [hidden_pic] = Media.objects.filter(
        entry__nsfw=True, deleted_at__isnull=True, entry__deleted_at__isnull=True
    )
    assert (
        f"Chú thích {CANARY}"
        in _send(owner, (f"{_list_url(Media)}{hidden_pic.pk}/change/", None))[1]
    )


@pytest.mark.django_db
def test_an_entry_page_names_an_nsfw_collection_only_on_an_nsfw_entry_with_the_pin(
    fixtures: Fixtures, owner: Client
) -> None:
    """Positive control of the box "Nằm trong bộ sưu tập" on the edit pages. The normal person
    is in the NSFW collection too, in a mixed item (`factory._collections`)."""
    [shelf] = Collection.objects.filter(nsfw=True, deleted_at__isnull=True, rule__isnull=True)
    [filled] = Collection.objects.filter(nsfw=True, rule__isnull=False)
    assert fixtures.public_filled is not None  # by a hidden tag: in no box without the PIN
    [normal_filled] = Collection.objects.filter(nsfw=False, rule__isnull=False).exclude(
        pk=fixtures.public_filled
    )
    story = Fiction.objects.filter(nsfw=True, deleted_at__isnull=True).earliest("id")
    add_item(shelf.pk, mode=PrivacyMode.PRIVATE, entry_id=story.pk)
    assert CollectionItem.objects.filter(collection=shelf, entry=fixtures.public_person).exists()
    nsfw_page = f"{_list_url(Fiction)}{story.pk}/change/"
    normal_page = f"{_list_url(Person)}{fixtures.public_person}/change/"
    nsfw_link, normal_link = (
        f"{_list_url(Collection)}{pk}/change/" for pk in (shelf.pk, fixtures.public_collection)
    )
    for with_pin in (False, True):
        if with_pin:
            unlock(owner)
        status, text = _send(owner, (normal_page, None))
        assert (status, normal_link in text, nsfw_link in text) == (200, True, False)
        status, text = _send(owner, (nsfw_page, None))
        named = f"Synthetic third winter collection {CANARY}" in text
        assert (status, named, nsfw_link in text) == (200 if with_pin else 302, with_pin, with_pin)
        # Both self-filling ones have conditions the story meets; only one has its mark.
        assert (f"{_list_url(Collection)}{filled.pk}/change/" in text) is with_pin
        assert f"{_list_url(Collection)}{normal_filled.pk}/change/" not in text
        status, text = _send(owner, (f"{_list_url(Fiction)}{fixtures.public_work}/change/", None))
        assert (status, str(filled.pk) in text, str(normal_filled.pk) in text) == (200, False, True)
        assert (str(fixtures.public_filled) in text) is with_pin


def _filled_collection_asks(
    fixtures: Fixtures, client: Client, *, tag_id: UUID, entry_id: UUID
) -> list[Ask]:
    """The add page and the edit pages of the normal self-filling collections, and their forms
    sent with a mistake, so that each answers with its page, or naming this tag or entry."""
    add, *pages = (
        f"{_list_url(Collection)}{page}"
        for page in (
            "add/",
            *(
                f"{pk}/change/"
                for pk in Collection.objects.filter(nsfw=False, rule__isnull=False)
                .order_by("pk")
                .values_list("pk", flat=True)
            ),
        )
    )
    assert len(pages) == 2
    new = {
        **_form_of(client, add),
        "name": "Synthetic new filled collection",
        "filling": "by_conditions",
        "items-INITIAL_FORMS": "0",  # `_form_of` drops a zero
    }
    wrong = {"rule_rating_from": "11"}
    asks: list[Ask] = [(add, None), (add, {**new, **wrong})]
    asks += [(add, {**new, box: [str(tag_id)]}) for box in ("rule_tags", "rule_without_tags")]
    picked = {"rule_kinds": ["fiction.fiction"], "items-0-entry": str(entry_id)}
    asks.append((add, {**new, **picked}))
    for page in pages:
        form = _form_of(client, page)
        asks += [(page, None), (page, {**form, **wrong})]
        asks.append((page, {**form, "rule_tags": [str(tag_id)]}))
    return asks


@pytest.mark.django_db
def test_the_pages_of_a_self_filling_collection_hide_nsfw_without_the_pin(
    fixtures: Fixtures, owner: Client
) -> None:
    [tag] = Tag.objects.filter(name=f"Secret {CANARY}")
    secrets = _secrets(fixtures)
    before = list(Collection.objects.order_by("pk").values_list("pk", "rev"))
    story = Fiction.objects.filter(nsfw=True, deleted_at__isnull=True).earliest("id")
    missing = fixtures.missing_id
    unknown = _filled_collection_asks(fixtures, owner, tag_id=missing, entry_id=missing)
    asks = _filled_collection_asks(fixtures, owner, tag_id=tag.pk, entry_id=story.pk)
    answers = []
    for ask, same in zip(asks, unknown, strict=True):
        status, text = _send(owner, ask)
        assert status == 200, ask[0]
        assert _leaks(text, (ask[0], None), secrets) == []
        assert (status, text) == _send(owner, same)
        answers.append((status, text))
    assert list(Collection.objects.order_by("pk").values_list("pk", "rev")) == before
    _check_same_without_hidden(owner, unknown, answers, fixtures)


@pytest.mark.django_db
def test_with_the_pin_a_self_filling_collection_shows_the_canary(
    fixtures: Fixtures, owner: Client
) -> None:
    """Positive control of the scan above; a normal one lists no NSFW entry with the PIN either."""
    assert fixtures.public_filled is not None
    [filled] = Collection.objects.filter(nsfw=True, rule__isnull=False)
    [normal] = Collection.objects.filter(nsfw=False, rule__isnull=False).exclude(
        pk=fixtures.public_filled
    )
    [story, *_] = Fiction.objects.filter(nsfw=True, deleted_at__isnull=True)
    link = f"{_list_url(Fiction)}{story.pk}/change/"
    unlock(owner)
    for page, lists_it in ((filled.pk, True), (normal.pk, False), (fixtures.public_filled, False)):
        status, text = _send(owner, (f"{_list_url(Collection)}{page}/change/", None))
        assert (status, link in text, f"Secret {CANARY}" in text) == (200, lists_it, True)


@pytest.mark.django_db
def test_a_note_shows_only_its_own_picture_with_and_without_the_pin(
    fixtures: Fixtures, owner: Client
) -> None:
    """Its text has the code of every hidden picture too (`factory._note_pictures`)."""
    note = Note.objects.get(body__contains="(anh:")
    [own] = Media.objects.filter(entry_id=note.pk)
    codes = note.body.count("(anh:")
    assert codes > Media.objects.filter(entry__nsfw=True).count() > 0
    for api in ("/api/media", "/api/nsfw/media"):
        _, text = _send(owner, (f"/admin/knowledge/note/read/{note.pk}", None))
        assert re.findall(r'<img src="([^"]+)"', text) == [f"{api}/{own.pk}/small"]
        assert text.count(">Ảnh này không còn.</span>") == codes - 1
        unlock(owner)


@pytest.mark.django_db
def test_the_picture_check_page_counts_and_names_nsfw_only_with_the_pin(
    fixtures: Fixtures, owner: Client
) -> None:
    hidden = Media.objects.filter(entry__nsfw=True)
    of_normal, every = Media.objects.filter(entry__nsfw=False).count(), Media.objects.count()
    assert hidden.count() == every - of_normal == 2
    without = _send(owner, (PICTURE_CHECK, None))[1]
    assert f"{of_normal} ảnh. 1 ảnh thiếu trên Google Drive" in without
    unlock(owner)
    text = _send(owner, (PICTURE_CHECK, None))[1]
    assert f"{every} ảnh. 3 ảnh thiếu trên Google Drive" in text
    assert CANARY in text
    owner.post("/privacy/lock/")
    hidden.delete()
    assert _comparable(_send(owner, (PICTURE_CHECK, None))[1]) == _comparable(without)


@pytest.mark.django_db
def test_with_the_pin_the_pages_of_a_backup_show_the_canary(
    fixtures: Fixtures, owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Positive control of the four pages, through the real child process."""
    monkeypatch.setattr(import_module(OPEN_BACKUP), "last_opened", LastOpened())
    story = Fiction.objects.filter(nsfw=True, deleted_at__isnull=True).order_by("pk")[0]
    unlock(owner)
    assert f"{OLD}{BACKUP}/" in _send(owner, (OLD, None))[1]
    assert CANARY in _send(owner, (f"{OLD}entry/{story.pk}/", None))[1]
    record_url = f"{OLD}{BACKUP}/{ENTRY_ENTITY}/{story.pk}/"
    assert CANARY in _send(owner, (record_url, None))[1]
    # Positive control of POST on sync_old_record with the PIN (refused on conflict, then taken).
    assert CANARY in _send(owner, (record_url, {"here_rev": str(story.rev)}))[1]
    Conflict.objects.filter(entity_id=story.pk).delete()
    old_review = story.review
    update_fiction(story.pk, mode=PrivacyMode.PRIVATE, now=NOW, changes={"review": "Mới"})
    story.refresh_from_db()
    take_form = {
        "here_rev": str(story.rev),
        "here_nsfw": "1",
        "pick-fiction.fiction.review": "there",
    }
    status, _ = _send(owner, (record_url, take_form))
    assert status == 302
    story.refresh_from_db()
    assert story.review == old_review
    _delete_private(fixtures)
    status, text = _send(owner, (f"{OLD}{BACKUP}/", {"q": CANARY}))
    assert status == 200
    # In the story's own row: the search field and the paging form hold the searched word anyway.
    rows = re.findall(r"<tr>.*?</tr>", text, re.DOTALL)
    [row] = [row for row in rows if f"/{ENTRY_ENTITY}/{story.pk}/" in row]
    assert CANARY in row


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["/admin/", "/admin/sync/machine/"])
def test_status_line_hides_nsfw_conflict_details_on_home_and_sync_page(
    url: str, fixtures: Fixtures, owner: Client
) -> None:
    def status_block(page: str) -> str:
        match = re.search(r'<ul class="messagelist" role="status">.*?</ul>', page, re.DOTALL)
        assert match is not None, page
        return match.group(0)

    # Remove normal conflicts so only the NSFW conflicts remain open (row 11 without the PIN).
    Conflict.objects.filter(pk__in=fixtures.public_ids).delete()
    secrets = _secrets(fixtures)

    status, text = _send(owner, (url, None))
    assert status == 200
    assert _leaks(text, (url, None), secrets) == []
    block = status_block(text)
    assert HIDDEN_NOTICE in block
    assert "Mở NSFW" in block
    assert "Có xung đột đang chờ bạn chọn." not in block

    # Deleting one of the two hidden conflicts leaves the public answer identical (no count leak).
    hidden_conflicts = list(Conflict.objects.filter(closed_at__isnull=True).order_by("pk"))
    assert len(hidden_conflicts) >= 2
    hidden_conflicts[0].delete()
    status_one, text_one = _send(owner, (url, None))
    assert status_one == 200
    assert _comparable(text_one) == _comparable(text)

    # Positive control with the PIN: row 10 shows instead of row 11 inside the status block.
    unlock(owner)
    status_pin, text_pin = _send(owner, (url, None))
    assert status_pin == 200
    block_pin = status_block(text_pin)
    assert "Có xung đột đang chờ bạn chọn." in block_pin
    assert "Xem xung đột" in block_pin
    assert HIDDEN_NOTICE not in block_pin


@pytest.mark.django_db
def test_ledger_duplicates_page_and_button_show_the_group(
    fixtures: Fixtures, owner: Client
) -> None:
    list_status, list_text = _send(owner, ("/admin/finance/ledgerentry/", None))
    assert list_status == 200
    assert "Có thể trùng (1)" in list_text

    page_status, page_text = _send(owner, ("/admin/finance/ledgerentry/duplicates/", None))
    assert page_status == 200
    assert page_text.count("</section>") == 1
    tbody = re.search(r"<tbody>(.*?)</tbody>", page_text, re.DOTALL)
    assert tbody is not None
    assert tbody.group(1).count("<tr>") == 2
    assert "<td>Synthetic expense</td>" in page_text
    assert "<td>Synthetic expense repeat</td>" in page_text
    assert "Không có giao dịch nào có thể trùng." not in page_text

    api_response = owner.get("/api/ledger/duplicates")
    assert api_response.status_code == 200
    groups = api_response.json()
    assert len(groups) == 1
    assert len(groups[0]["entries"]) == 2


def _public_wallet_check_id(fixtures: Fixtures) -> UUID:
    assert fixtures.public_wallet is not None
    check_id = (
        WalletCheck.objects.filter(wallet_id=fixtures.public_wallet)
        .values_list("pk", flat=True)
        .first()
    )
    assert check_id is not None
    return check_id


def _wallet_check_asks(fixtures: Fixtures) -> list[Ask]:
    check_id = _public_wallet_check_id(fixtures)
    return [
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/{check_id}/", None),
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/{fixtures.private_ids[0]}/", None),
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/{fixtures.missing_id}/", None),
        (f"/admin/finance/wallet/{fixtures.private_ids[0]}/checks/{check_id}/", None),
        (f"/admin/finance/wallet/{fixtures.missing_id}/checks/{check_id}/", None),
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/{fixtures.private_ids[0]}/", {}),
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/{fixtures.missing_id}/", {}),
    ]


@pytest.mark.django_db
def test_wallet_checks_pages_list_column_and_prefilled_form_hide_nsfw(
    fixtures: Fixtures, owner: Client
) -> None:
    check_id = _public_wallet_check_id(fixtures)
    asks: list[Ask] = [
        ("/admin/finance/wallet/", None),
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/", None),
        (f"/admin/finance/wallet/{fixtures.public_wallet}/checks/{check_id}/", None),
        (f"/admin/finance/ledgerentry/add/?check={check_id}", None),
        (f"/admin/finance/ledgerentry/add/?check={fixtures.private_ids[0]}", None),
        (f"/admin/finance/ledgerentry/add/?check={fixtures.missing_id}", None),
    ]
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []

    # Positive controls: wallet list column, both check pages, and prefilled add form.
    assert answers[0][0] == 200
    assert "Lệch 45 000 VND" in answers[0][1]
    for status, html in answers[1:3]:
        assert status == 200
        assert "Thực tế ít hơn app 45 000 VND" in html
        assert "Ghi khoản còn thiếu" in html
        assert "Đang ghi ở ví khác" in html
        assert "Có thể trùng" in html
    assert answers[3][0] == 200
    assert 'value="45000"' in answers[3][1]
    assert str(fixtures.public_wallet) in answers[3][1]

    # Private id on ?check= behaves identically to an unknown id.
    unknown = str(fixtures.missing_id)
    assert (answers[4][0], answers[4][1].replace(str(fixtures.private_ids[0]), unknown)) == (
        answers[5][0],
        answers[5][1],
    )
    _check_same_without_hidden(owner, asks, answers, fixtures)


def _ledger_report_asks(_: Fixtures) -> list[Ask]:
    today = timezone.localdate(SystemClock().now())
    prev_month = today.replace(day=1) - timedelta(days=1)
    return [
        ("/admin/finance/ledgerentry/report/", None),
        (f"/admin/finance/ledgerentry/report/?kind=week&date={today.isoformat()}", None),
        (f"/admin/finance/ledgerentry/report/?kind=month&month={prev_month:%Y-%m}", None),
        (
            f"/admin/finance/ledgerentry/report/?kind=months&from={prev_month:%Y-%m}"
            f"&to={today:%Y-%m}",
            None,
        ),
        (f"/admin/finance/ledgerentry/report/?kind=year&year={today:%Y}", None),
        ("/admin/finance/ledgerentry/report/?kind=week&date=bad", None),
    ]


@pytest.mark.django_db
def test_ledger_report_periods_hide_nsfw_and_show_each_kind(
    fixtures: Fixtures, owner: Client
) -> None:
    asks = _ledger_report_asks(fixtures)
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []
    # Default month, week, previous month (with data), several months, year, and refusal.
    assert all(status == 200 for status, _ in answers)
    assert "20 000 000 VND" in answers[0][1]
    assert "12 tuần gần đây" in answers[1][1]
    assert "20 000 000 VND" in answers[1][1]
    assert "50 000 VND" in answers[2][1]
    assert "Từng tháng" in answers[3][1]
    assert "50 000 VND" in answers[3][1]
    assert "Từng tháng" in answers[4][1]
    assert "20 000 000 VND" in answers[4][1]
    assert "Chọn một ngày từ 01/01/1900 đến hôm nay." in answers[5][1]
    prev_month = timezone.localdate(SystemClock().now()).replace(day=1) - timedelta(days=1)
    api_prev = owner.get(f"/api/ledger/report?kind=month&month={prev_month:%Y-%m}")
    assert api_prev.status_code == 200
    assert api_prev.json()["currencies"][0]["totals"]["expense"] == "50000"
    _check_same_without_hidden(owner, asks, answers, fixtures)


@pytest.mark.django_db
def test_ledger_period_filter_hides_nsfw_and_rejects_bad_ranges(
    fixtures: Fixtures, owner: Client
) -> None:
    today = timezone.localdate(SystemClock().now())
    prev_month = today.replace(day=1) - timedelta(days=1)
    asks: list[Ask] = [
        (f"/admin/finance/ledgerentry/?period={prev_month.isoformat()}..{today.isoformat()}", None),
        (
            f"/admin/finance/ledgerentry/?period={prev_month.isoformat()}..{prev_month.isoformat()}",
            None,
        ),
        ("/admin/finance/ledgerentry/?period=bad", None),
        (f"/admin/finance/ledgerentry/?period={today.isoformat()}..{prev_month.isoformat()}", None),
    ]
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []
    assert answers[0][0] == 200
    assert "Synthetic expense repeat" in answers[0][1]
    assert "Synthetic previous month expense" in answers[0][1]
    assert answers[1][0] == 200
    assert "Synthetic previous month expense" in answers[1][1]
    assert "Synthetic expense repeat" not in answers[1][1]
    for status, html in answers[2:]:
        assert status == 200
        assert "0 giao dịch" in html
        assert "không đọc được" in html
    _check_same_without_hidden(owner, asks, answers, fixtures)


@pytest.mark.django_db
def test_ledger_currency_filter_hides_nsfw_and_unknown_code_shows_nothing(
    fixtures: Fixtures, owner: Client
) -> None:
    asks: list[Ask] = [
        ("/admin/finance/ledgerentry/?currency=VND", None),
        ("/admin/finance/ledgerentry/?currency=USD", None),
        ("/admin/finance/ledgerentry/?currency=XXX", None),
    ]
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []
    assert answers[0][0] == 200
    assert "Synthetic expense repeat" in answers[0][1]
    assert answers[2][0] == 200
    assert "Synthetic expense repeat" not in answers[2][1]
    assert "0 giao dịch" in answers[2][1]
    _check_same_without_hidden(owner, asks, answers, fixtures)


def _ledger_budgets_asks(fixtures: Fixtures) -> list[Ask]:
    today = timezone.localdate(SystemClock().now())
    this_month = today.replace(day=1).isoformat()
    prev_month = today.replace(day=1) - timedelta(days=1)
    return [
        ("/admin/finance/ledgerentry/budgets/", None),
        (f"/admin/finance/ledgerentry/budgets/?month={prev_month:%Y-%m}", None),
        ("/admin/finance/ledgerentry/budgets/?month=bad", None),
        (f"/admin/finance/ledgerentry/budgets/?currency={fixtures.private_ids[0]}", None),
        (f"/admin/finance/ledgerentry/budgets/?currency={fixtures.missing_id}", None),
        (
            "/admin/finance/ledgerentry/budgets/",
            {"month": this_month, "currency": str(fixtures.private_ids[0]), "pv_state": "wrong"},
        ),
        ("/admin/finance/ledgerentry/budgets/", None),
        (
            "/admin/finance/ledgerentry/budgets/",
            {"month": this_month, "currency": str(fixtures.missing_id), "pv_state": "wrong"},
        ),
        ("/admin/finance/ledgerentry/budgets/", None),
    ]


@pytest.mark.django_db
def test_budgets_page_home_box_and_api_hide_nsfw(fixtures: Fixtures, owner: Client) -> None:
    asks: list[Ask] = [
        ("/admin/", None),
        ("/admin/finance/ledgerentry/", None),
        *_ledger_budgets_asks(fixtures),
    ]
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []

    # Positive controls: home box (with no amount), ledger button, budgets page, API GET & PUT.
    assert answers[0][0] == 200
    assert "Tài chính" in answers[0][1]
    assert "Vượt ngân sách tháng này: Synthetic expense \u203a Synthetic child." in answers[0][1]
    assert "135 000" not in answers[0][1]
    assert "100 000" not in answers[0][1]
    assert "35 000" not in answers[0][1]
    assert "Ngân sách" in answers[1][1]
    assert answers[2][0] == 200
    assert "Vượt 35 000" in answers[2][1]

    api_get = owner.get("/api/budgets")
    assert api_get.status_code == 200
    payload = api_get.json()
    child = next(row for row in payload["budgets"] if row["name"] == "Synthetic child")
    assert (child["amount"], child["spent"], child["state"]) == ("100000", "135000", "over")

    _check_same_without_hidden(owner, asks[:4], answers[:4], fixtures)

    # One real save with the page's own pv_state: its messages are scanned too.
    page_html = owner.get("/admin/finance/ledgerentry/budgets/").content.decode()
    post_match = re.search(
        r'<form[^>]+method="post"[^>]+action="/admin/finance/ledgerentry/budgets/"[^>]*>(.*?)</form>',
        page_html,
        re.DOTALL | re.IGNORECASE,
    )
    assert post_match is not None
    post_html = post_match.group(1)
    post_data: dict[str, str] = {"scope": "from_here"}
    for field in ("month", "currency", "pv_state"):
        found = re.search(
            rf'<input[^>]+type="hidden"[^>]+name="{field}"[^>]+value="([^"]*)"', post_html
        )
        assert found is not None
        post_data[field] = found.group(1)
    for match in re.finditer(r'<input[^>]+name="(amount_[^"]+)"[^>]+value="([^"]*)"', post_html):
        post_data[match.group(1)] = match.group(2)
    post_data[f"amount_{child['category_id']}"] = "110000"
    save_response = owner.post("/admin/finance/ledgerentry/budgets/", post_data, follow=True)
    assert save_response.status_code == 200
    save_html = save_response.content.decode()
    assert "Đã lưu ngân sách tháng " in save_html
    assert _leaks(save_html, ("/admin/finance/ledgerentry/budgets/", post_data), secrets) == []


def _ledger_review_asks(fixtures: Fixtures) -> list[Ask]:
    today = timezone.localdate(SystemClock().now()).isoformat()
    return [
        ("/admin/finance/ledgerentry/review/", None),
        (
            "/admin/finance/ledgerentry/review/",
            {
                "recurring_id": str(fixtures.private_ids[0]),
                "due_on": today,
                "pv_state": "wrong",
                "action": "skip",
            },
        ),
        ("/admin/finance/ledgerentry/review/", None),
        (
            "/admin/finance/ledgerentry/review/",
            {
                "recurring_id": str(fixtures.missing_id),
                "due_on": today,
                "pv_state": "wrong",
                "action": "skip",
            },
        ),
        ("/admin/finance/ledgerentry/review/", None),
        (
            f"/admin/finance/ledgerentry/add/?repeat={fixtures.private_ids[0]}&due={today}&state=x",
            None,
        ),
        ("/admin/finance/ledgerentry/review/", None),
        (
            f"/admin/finance/ledgerentry/add/?repeat={fixtures.missing_id}&due={today}&state=x",
            None,
        ),
        ("/admin/finance/ledgerentry/review/", None),
    ]


def _recurring_reopen_asks(fixtures: Fixtures) -> list[Ask]:
    today = timezone.localdate(SystemClock().now()).isoformat()
    return [
        (
            f"/admin/finance/recurring/{fixtures.private_ids[0]}/reopen/",
            {"due_on": today, "pv_state": "wrong"},
        ),
        (
            f"/admin/finance/recurring/{fixtures.missing_id}/reopen/",
            {"due_on": today, "pv_state": "wrong"},
        ),
        (
            f"/admin/finance/recurring/{fixtures.public_recurring}/reopen/",
            {"due_on": today, "pv_state": "wrong"},
        ),
    ]


@pytest.mark.django_db
def test_repeats_page_home_box_add_form_and_api_hide_nsfw(
    fixtures: Fixtures, owner: Client
) -> None:
    today = timezone.localdate(SystemClock().now()).isoformat()
    asks: list[Ask] = [
        ("/admin/", None),
        ("/admin/finance/ledgerentry/", None),
        ("/admin/finance/recurring/", None),
        (f"/admin/finance/recurring/{fixtures.public_recurring}/change/", None),
        *_ledger_review_asks(fixtures),
        *_recurring_reopen_asks(fixtures),
    ]
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []

    # Positive controls: home box, ledger button, recurring pages, and review look-alike.
    assert "2 khoản cần xem lại." in answers[0][1]
    assert "Cần xem lại (2)" in answers[1][1]
    assert "Synthetic repeat" in answers[2][1]
    assert "Bỏ qua" in answers[3][1]
    assert "Synthetic repeat" in answers[4][1]
    assert "Đã có giao dịch giống vậy:" in answers[4][1]

    # Differential check on add form with a hidden vs missing repeat id (same redirect & page).
    hidden_add = owner.get(
        f"/admin/finance/ledgerentry/add/?repeat={fixtures.private_ids[0]}&due={today}&state=x",
        follow=True,
    )
    missing_add = owner.get(
        f"/admin/finance/ledgerentry/add/?repeat={fixtures.missing_id}&due={today}&state=x",
        follow=True,
    )
    assert hidden_add.redirect_chain == missing_add.redirect_chain
    assert hidden_add.status_code == missing_add.status_code == 200

    _check_same_without_hidden(owner, asks[:5], answers[:5], fixtures)

    # Real POST on the review page reading hidden fields from the rendered page.
    review_html = owner.get("/admin/finance/ledgerentry/review/").content.decode()
    form_match = re.search(
        r'<form[^>]+method="post"[^>]+action="/admin/finance/ledgerentry/review/"[^>]*>(.*?)</form>',
        review_html,
        re.DOTALL | re.IGNORECASE,
    )
    assert form_match is not None
    form_html = form_match.group(1)
    post_data: dict[str, str] = {"action": "skip"}
    for field in ("recurring_id", "due_on", "pv_state"):
        found = re.search(
            rf'<input[^>]+type="hidden"[^>]+name="{field}"[^>]+value="([^"]*)"', form_html
        )
        assert found is not None
        post_data[field] = found.group(1)
    skip_response = owner.post("/admin/finance/ledgerentry/review/", post_data, follow=True)
    assert skip_response.status_code == 200
    skip_html = skip_response.content.decode()
    assert "Đã bỏ qua lần này." in skip_html
    assert _leaks(skip_html, ("/admin/finance/ledgerentry/review/", post_data), secrets) == []


def _ledger_review_mails_asks(fixtures: Fixtures) -> list[Ask]:
    return [
        ("/admin/finance/ledgerentry/review/mails/", {}),
        ("/admin/finance/ledgerentry/review/", None),
        (
            "/admin/finance/ledgerentry/review/mails/",
            {
                f"pick_{fixtures.private_ids[0]}": "1",
                f"state_{fixtures.private_ids[0]}": "wrong",
                f"amount_{fixtures.private_ids[0]}": "45000",
                f"target_{fixtures.private_ids[0]}": "",
            },
        ),
        ("/admin/finance/ledgerentry/review/", None),
        (
            "/admin/finance/ledgerentry/review/mails/",
            {
                f"pick_{fixtures.missing_id}": "1",
                f"state_{fixtures.missing_id}": "wrong",
                f"amount_{fixtures.missing_id}": "45000",
                f"target_{fixtures.missing_id}": "",
            },
        ),
        ("/admin/finance/ledgerentry/review/", None),
    ]


def _ledger_review_mail_skip_asks(fixtures: Fixtures) -> list[Ask]:
    return [
        (
            f"/admin/finance/ledgerentry/review/mails/{fixtures.private_ids[0]}/skip/",
            {f"state_{fixtures.private_ids[0]}": "wrong"},
        ),
        ("/admin/finance/ledgerentry/review/", None),
        (
            f"/admin/finance/ledgerentry/review/mails/{fixtures.missing_id}/skip/",
            {f"state_{fixtures.missing_id}": "wrong"},
        ),
        ("/admin/finance/ledgerentry/review/", None),
    ]


def _ledger_review_mail_tail_asks(fixtures: Fixtures) -> list[Ask]:
    return [
        (
            "/admin/finance/ledgerentry/review/mails/tail/",
            {"tail": "4321", "tail_wallet_4321": str(fixtures.private_ids[0])},
        ),
        ("/admin/finance/ledgerentry/review/", None),
        (
            "/admin/finance/ledgerentry/review/mails/tail/",
            {"tail": "4321", "tail_wallet_4321": str(fixtures.missing_id)},
        ),
        ("/admin/finance/ledgerentry/review/", None),
    ]


def _ledger_mail_asks(fixtures: Fixtures) -> list[Ask]:
    return [
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/?p=2", None),
        (f"/admin/finance/ledgerentry/add/?mail={fixtures.private_ids[0]}&state=x", None),
        ("/admin/finance/ledgerentry/review/", None),
        (f"/admin/finance/ledgerentry/add/?mail={fixtures.missing_id}&state=x", None),
        ("/admin/finance/ledgerentry/review/", None),
    ]


def _ledger_mail_reopen_asks(fixtures: Fixtures) -> list[Ask]:
    return [
        (
            f"/admin/finance/ledgerentry/mail/{fixtures.private_ids[0]}/reopen/",
            {"pv_state": "wrong"},
        ),
        ("/admin/finance/ledgerentry/mail/", None),
        (
            f"/admin/finance/ledgerentry/mail/{fixtures.missing_id}/reopen/",
            {"pv_state": "wrong"},
        ),
        ("/admin/finance/ledgerentry/mail/", None),
    ]


@pytest.mark.django_db
def test_bank_mails_pages_home_box_add_form_and_posts_hide_nsfw(
    fixtures: Fixtures, owner: Client
) -> None:
    asks: list[Ask] = [
        ("/admin/", None),
        ("/admin/finance/ledgerentry/", None),
        ("/admin/finance/ledgerentry/review/", None),
        *_ledger_mail_asks(fixtures),
        *_ledger_review_mails_asks(fixtures),
        *_ledger_review_mail_skip_asks(fixtures),
        *_ledger_review_mail_tail_asks(fixtures),
        *_ledger_mail_reopen_asks(fixtures),
        ("/", None),
        ("/?state=wrong&code=x", None),
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/connect/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/reconnect/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/preview/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/start/", {"read_from": ""}),
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/read/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
        ("/admin/finance/ledgerentry/mail/disconnect/", {}),
        ("/admin/finance/ledgerentry/mail/", None),
    ]
    secrets = _secrets(fixtures)
    answers = [_send(owner, ask) for ask in asks]
    assert [
        leak
        for ask, (_, text) in zip(asks, answers, strict=True)
        for leak in _leaks(text, ask, secrets)
    ] == []

    # Positive controls: home box, ledger buttons, review mail section, mail page (skipped & other).
    assert "2 khoản cần xem lại." in answers[0][1]
    assert "Cần xem lại (2)" in answers[1][1]
    assert "Thư ngân hàng" in answers[1][1]
    assert "Từ thư ngân hàng" in answers[2][1]
    assert "Số cuối 4321 (thẻ MB) là ví nào?" in answers[2][1]
    assert "Synthetic cafe" in answers[2][1]
    assert "Synthetic skipped shop" in answers[3][1]
    assert "Synthetic bank notice" in answers[3][1]

    # Differential check on add form with a hidden vs missing mail id (same redirect & page).
    hidden_add = owner.get(
        f"/admin/finance/ledgerentry/add/?mail={fixtures.private_ids[0]}&state=x",
        follow=True,
    )
    missing_add = owner.get(
        f"/admin/finance/ledgerentry/add/?mail={fixtures.missing_id}&state=x",
        follow=True,
    )
    assert hidden_add.redirect_chain == missing_add.redirect_chain
    assert hidden_add.status_code == missing_add.status_code == 200

    # Real POSTs while PRIVATE fixtures are live: reopen + skip, then tail 4321 -> tickable row!
    with transaction.atomic():
        mail_html = owner.get("/admin/finance/ledgerentry/mail/").content.decode()
        reopen_action = f"/admin/finance/ledgerentry/mail/{fixtures.public_skipped_mail}/reopen/"
        reopen_form = re.search(
            rf'<form[^>]+action="{re.escape(reopen_action)}"[^>]*>(.*?)</form>',
            mail_html,
            re.DOTALL | re.IGNORECASE,
        )
        assert reopen_form is not None
        reopen_tok = re.search(
            r'<input[^>]+type="hidden"[^>]+name="pv_state"[^>]+value="([^"]*)"',
            reopen_form.group(1),
        )
        assert reopen_tok is not None
        reopen_resp = owner.post(reopen_action, {"pv_state": reopen_tok.group(1)}, follow=True)
        assert reopen_resp.status_code == 200
        reopen_html = reopen_resp.content.decode()
        assert "Đã đưa thư về Cần xem lại." in reopen_html
        assert (
            _leaks(reopen_html, (reopen_action, {"pv_state": reopen_tok.group(1)}), secrets) == []
        )

        skip_action = (
            f"/admin/finance/ledgerentry/review/mails/{fixtures.public_skipped_mail}/skip/"
        )
        skip_tok = re.search(
            rf'<input[^>]+name="state_{fixtures.public_skipped_mail}"[^>]+value="([^"]*)"',
            reopen_html,
        )
        assert skip_tok is not None
        skip_post = {f"state_{fixtures.public_skipped_mail}": skip_tok.group(1)}
        skip_resp = owner.post(skip_action, skip_post, follow=True)
        assert skip_resp.status_code == 200
        assert "Đã bỏ qua thư này." in skip_resp.content.decode()
        assert _leaks(skip_resp.content.decode(), (skip_action, skip_post), secrets) == []

        # Save number 4321 with fixtures.public_wallet -> waiting mail becomes tickable!
        tail_post = {"tail": "4321", "tail_wallet_4321": str(fixtures.public_wallet)}
        tail_resp = owner.post(
            "/admin/finance/ledgerentry/review/mails/tail/", tail_post, follow=True
        )
        assert tail_resp.status_code == 200
        tail_html = tail_resp.content.decode()
        assert "Đã lưu số cuối 4321." in tail_html
        assert (
            _leaks(tail_html, ("/admin/finance/ledgerentry/review/mails/tail/", tail_post), secrets)
            == []
        )

        # Review page now has the wallet, "Ghi là", amount, and tick fields.
        tick_page = owner.get("/admin/finance/ledgerentry/review/")
        assert tick_page.status_code == 200
        tick_html = tick_page.content.decode()
        assert _leaks(tick_html, ("/admin/finance/ledgerentry/review/", None), secrets) == []
        mid = str(fixtures.public_waiting_mail)
        assert "Synthetic cash" in tick_html
        assert f'name="pick_{mid}"' in tick_html
        assert f'name="target_{mid}"' in tick_html
        assert f'name="amount_{mid}"' in tick_html

        # Wallet list and wallet checks page say "thư của ví này đang chờ xem lại."
        wallet_list_html = owner.get("/admin/finance/wallet/").content.decode()
        assert "thư của ví này đang chờ xem lại." in wallet_list_html
        assert _leaks(wallet_list_html, ("/admin/finance/wallet/", None), secrets) == []
        checks_url = f"/admin/finance/wallet/{fixtures.public_wallet}/checks/"
        checks_html = owner.get(checks_url).content.decode()
        assert "thư của ví này đang chờ xem lại." in checks_html
        assert _leaks(checks_html, (checks_url, None), secrets) == []

        # Row's own "Sửa rồi ghi" link gives 200 and "Synthetic cafe".
        edit_match = re.search(
            r'<a\b[^>]*href="([^"]*mail=' + re.escape(mid) + r'[^"]*)"[^>]*>Sửa rồi ghi</a>',
            tick_html,
            re.IGNORECASE,
        )
        assert edit_match is not None
        edit_url = edit_match.group(1).replace("&amp;", "&")
        edit_resp = owner.get(edit_url)
        assert edit_resp.status_code == 200
        edit_html = edit_resp.content.decode()
        assert "Synthetic cafe" in edit_html
        assert _leaks(edit_html, (edit_url, None), secrets) == []

        # Ticked row with target c:<private id> vs c:<missing id>: identical page & error.
        state_match = re.search(rf'<input[^>]+name="state_{mid}"[^>]+value="([^"]*)"', tick_html)
        assert state_match is not None
        row_tok = state_match.group(1)
        priv_post = {
            f"pick_{mid}": "1",
            f"state_{mid}": row_tok,
            f"amount_{mid}": "45000",
            f"target_{mid}": f"c:{fixtures.private_ids[0]}",
        }
        miss_post = {**priv_post, f"target_{mid}": f"c:{fixtures.missing_id}"}
        priv_status, priv_html = _send(
            owner, ("/admin/finance/ledgerentry/review/mails/", priv_post)
        )
        miss_status, miss_html = _send(
            owner, ("/admin/finance/ledgerentry/review/mails/", miss_post)
        )
        assert priv_status == miss_status == 200
        assert (
            _leaks(priv_html, ("/admin/finance/ledgerentry/review/mails/", priv_post), secrets)
            == []
        )
        assert (
            _leaks(miss_html, ("/admin/finance/ledgerentry/review/mails/", miss_post), secrets)
            == []
        )
        assert "errorlist" in priv_html
        assert _comparable(priv_html) == _comparable(miss_html)

        # Valid Chi category enters the mail: "Đã ghi 1 khoản."
        valid_post = {
            **priv_post,
            f"target_{mid}": "c:01a26cdb-d37f-7551-a269-f33a2b7be60b",
        }
        ok_resp = owner.post("/admin/finance/ledgerentry/review/mails/", valid_post, follow=True)
        assert ok_resp.status_code == 200
        ok_html = ok_resp.content.decode()
        assert "Đã ghi 1 khoản." in ok_html
        assert (
            _leaks(ok_html, ("/admin/finance/ledgerentry/review/mails/", valid_post), secrets) == []
        )
        transaction.set_rollback(True)

    _check_same_without_hidden(owner, asks[:4], answers[:4], fixtures)


@pytest.mark.django_db
def test_with_the_pin_summaries_show_the_canary(fixtures: Fixtures, owner: Client) -> None:
    """Positive control: with the PIN, GET and POST summary addresses show NSFW work text."""
    unlock(owner)
    story = Fiction.objects.filter(nsfw=True, deleted_at__isnull=True).order_by("pk")[0]
    film = Film.objects.filter(nsfw=True, deleted_at__isnull=True).order_by("pk")[0]
    for work in (story, film):
        page = f"/admin/summaries/{work.pk}/"
        asks: list[Ask] = [
            (page, None),
            (f"{page}text/", None),
            (f"{page}export/", None),
            (page, {"action": "prompt", "pv_mode": "PRIVATE", "scope": "whole"}),
            (
                page,
                {"action": "preview", "pv_mode": "PRIVATE", "pasted": "## Tóm tắt toàn bộ\nThử"},
            ),
            (
                page,
                {
                    "action": "import",
                    "pv_mode": "PRIVATE",
                    "fingerprint": "stale",
                    "chosen": ["summary"],
                },
            ),
            (page, {"action": "cancel", "pv_mode": "PRIVATE"}),
            (f"{page}text/", {"pv_mode": "PRIVATE", "scope": "whole"}),
        ]
        for ask in asks:
            status, text = _send(owner, ask)
            assert status == 200, (work.pk, ask)
            assert CANARY in text, (work.pk, ask)


@pytest.mark.django_db
def test_trash_page_questions_and_actions_hide_nsfw_and_show_canary_with_pin(
    fixtures: Fixtures, owner: Client
) -> None:
    secrets = _secrets(fixtures)
    public, hidden = _trash_entries(fixtures)
    hidden_ids = set(
        Entry.objects.filter(pk__in=fixtures.private_ids, deleted_at__isnull=False).values_list(
            "pk", flat=True
        )
    )
    hidden_media_ids = set(
        Media.objects.filter(
            pk__in=fixtures.private_ids, entry__deleted_at__isnull=True, deleted_at__isnull=False
        ).values_list("pk", flat=True)
    )
    assert hidden_ids
    assert hidden_media_ids
    public_count = (
        Entry.objects.filter(nsfw=False, deleted_at__isnull=False).count()
        + Media.objects.filter(
            entry__nsfw=False, entry__deleted_at__isnull=True, deleted_at__isnull=False
        ).count()
    )
    total_count = (
        Entry.objects.filter(deleted_at__isnull=False).count()
        + Media.objects.filter(entry__deleted_at__isnull=True, deleted_at__isnull=False).count()
    )
    assert total_count > public_count > 0

    # PUBLIC: hidden id in every row action answers identically to an unknown id.
    hidden_token = record_token((hidden,))
    hidden_media = Media.objects.get(pk=next(iter(hidden_media_ids)))
    hidden_media_token = state_token((("media.media", hidden_media.pk, hidden_media.rev, True),))
    for path in ("/admin/trash/restore/", "/admin/trash/delete/confirm/", "/admin/trash/delete/"):
        h_status, h_text = _send(owner, (path, _trash_item_post(hidden.pk, hidden_token)))
        h_follow = _send(owner, ("/admin/trash/", None))
        u_status, u_text = _send(owner, (path, _trash_item_post(fixtures.missing_id, hidden_token)))
        u_follow = _send(owner, ("/admin/trash/", None))
        assert (h_status, h_text) == (u_status, u_text), path
        assert h_follow == u_follow, path
        assert _leaks(h_follow[1], ("/admin/trash/", None), secrets) == []
        hm_post = {
            "pv_mode": "PUBLIC",
            "trash_kind": "media.media",
            "id": str(hidden_media.pk),
            "pv_state": hidden_media_token,
        }
        um_post = {**hm_post, "id": str(fixtures.missing_id)}
        hm_status, hm_text = _send(owner, (path, hm_post))
        hm_follow = _send(owner, ("/admin/trash/", None))
        um_status, um_text = _send(owner, (path, um_post))
        um_follow = _send(owner, ("/admin/trash/", None))
        assert (hm_status, hm_text) == (um_status, um_text), path
        assert hm_follow == um_follow, path
        assert _leaks(hm_follow[1], ("/admin/trash/", None), secrets) == []

    # PUBLIC: live write actions on public rows and emptying keep all NSFW trashed rows.
    with transaction.atomic():
        pub_token = record_token((public,))
        r_status, _ = _send(
            owner, ("/admin/trash/restore/", _trash_item_post(public.pk, pub_token))
        )
        assert r_status == 302
        _, restored_html = _send(owner, ("/admin/trash/", None))
        assert _leaks(restored_html, ("/admin/trash/", None), secrets) == []
        assert (
            set(
                Entry.objects.filter(pk__in=hidden_ids, deleted_at__isnull=False).values_list(
                    "pk", flat=True
                )
            )
            == hidden_ids
        )
        transaction.set_rollback(True)

    with transaction.atomic():
        pub_token = record_token((public,))
        q_status, q_html = _send(
            owner, ("/admin/trash/delete/confirm/", _trash_item_post(public.pk, pub_token))
        )
        assert q_status == 200
        assert _leaks(q_html, ("/admin/trash/delete/confirm/", None), secrets) == []
        match = re.search(r'name="pv_state" value="([^"]+)"', q_html)
        assert match is not None
        d_status, _ = _send(
            owner, ("/admin/trash/delete/", _trash_item_post(public.pk, match.group(1)))
        )
        assert d_status == 302
        _, deleted_html = _send(owner, ("/admin/trash/", None))
        assert "Đã xóa hẳn." in deleted_html
        assert _leaks(deleted_html, ("/admin/trash/", None), secrets) == []
        assert (
            set(
                Entry.objects.filter(pk__in=hidden_ids, deleted_at__isnull=False).values_list(
                    "pk", flat=True
                )
            )
            == hidden_ids
        )
        transaction.set_rollback(True)

    with transaction.atomic():
        status, text = _send(owner, ("/admin/trash/empty/confirm/", {"pv_mode": "PUBLIC"}))
        assert status == 200
        assert f"Xóa hẳn cả {public_count} mục đang hiện trong Thùng rác" in text
        assert _leaks(text, ("/admin/trash/empty/confirm/", None), secrets) == []
        match = re.search(r'name="pv_state" value="([^"]+)"', text)
        assert match is not None
        empty_status, _ = _send(
            owner, ("/admin/trash/empty/", {"pv_mode": "PUBLIC", "pv_state": match.group(1)})
        )
        assert empty_status == 302
        _, after_html = _send(owner, ("/admin/trash/", None))
        assert _leaks(after_html, ("/admin/trash/", None), secrets) == []
        remaining_hidden = set(
            Entry.objects.filter(pk__in=hidden_ids, deleted_at__isnull=False).values_list(
                "pk", flat=True
            )
        )
        remaining_media = set(
            Media.objects.filter(pk__in=hidden_media_ids, deleted_at__isnull=False).values_list(
                "pk", flat=True
            )
        )
        assert remaining_hidden == hidden_ids
        assert remaining_media == hidden_media_ids
        transaction.set_rollback(True)

    # Positive control with the PIN: list, delete question, and empty question see NSFW items.
    unlock(owner)
    _, list_html = _send(owner, ("/admin/trash/", None))
    assert CANARY in list_html
    assert str(hidden_media.pk) in list_html
    q_status, q_html = _send(
        owner,
        (
            "/admin/trash/delete/confirm/",
            {
                "pv_mode": "PRIVATE",
                "trash_kind": "entry",
                "id": str(hidden.pk),
                "pv_state": record_token((hidden,)),
            },
        ),
    )
    assert q_status == 200
    assert CANARY in q_html
    qm_status, qm_html = _send(
        owner,
        (
            "/admin/trash/delete/confirm/",
            {
                "pv_mode": "PRIVATE",
                "trash_kind": "media.media",
                "id": str(hidden_media.pk),
                "pv_state": hidden_media_token,
            },
        ),
    )
    assert qm_status == 200
    assert str(hidden_media.pk) in qm_html
    assert (
        "Xóa hẳn ảnh này? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in qm_html
    )
    eq_status, eq_html = _send(owner, ("/admin/trash/empty/confirm/", {"pv_mode": "PRIVATE"}))
    assert eq_status == 200
    assert f"Xóa hẳn cả {total_count} mục đang hiện trong Thùng rác" in eq_html
