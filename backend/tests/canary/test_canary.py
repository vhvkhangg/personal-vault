"""The canary scan over every endpoint (docs/privacy.md → How it is tested).

The scan builds the synthetic vault once per test process in a rolled-back outer
transaction, then runs each probe in its own savepoint and drive copy so pytest-xdist can
spread the probes over several processes."""

from __future__ import annotations

import copy
import json
import logging
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.apps import apps as django_apps
from django.conf import settings as django_settings
from django.db import connection, models, transaction
from django.http import HttpResponse
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.assistant import answers
from apps.assistant.adapters import Cancel, default_writer, query_embedder
from apps.assistant.models import Chunk
from apps.assistant.selectors import SearchScope
from apps.assistant.tests.ollama import ollama_stub
from apps.feed import adapters as feed_adapters
from apps.feed.adapters import FetchAnswer
from apps.feed.tests.factories import OfflineFetcher
from apps.finance import adapters as finance_adapters
from apps.finance.adapters import RawMail, StoredGmailKey
from apps.finance.models import MAIL_READING_ID, MailReading
from apps.finance.tests.gmail_fakes import FakeGmailKeys, FakeMailBox
from apps.finance.tests.mail_samples import mb_card_mail
from apps.media import adapters as media_adapters
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import (
    bind_drive,
    configure_drive,
    data_dir_beside,
    drop_copies,
    picture_bytes,
    upload,
)
from apps.portability.exporters import EXPORTERS
from apps.vault.kinds import can_be_nsfw
from apps.vault.models import Entry
from apps.vault.services import LinkedToNsfw, set_nsfw
from shared.clock import SystemClock
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.canary.factory import (
    CANARY,
    CANARY_GMAIL_ADDRESS,
    Fixtures,
    build_fixtures,
    delete_private,
)
from tests.canary.probes import (
    ALLOWLIST,
    ALLOWLIST_PREFIXES,
    ANSWER_PATH,
    ASSISTANT_ANSWER,
    ASSISTANT_ANSWER_LIST,
    ASSISTANT_ANSWER_PROBES,
    ASSISTANT_ENTRY_WORDS,
    ASSISTANT_MEANING,
    ASSISTANT_MUST_HAVE,
    ASSISTANT_MUST_NOT_HAVE,
    ASSISTANT_PAGE_ANSWER,
    BANK_MAIL_READ,
    CHECK_BY_DESIGN,
    ID,
    LEAKY_SESSION_NOTES,
    NAME,
    PRIVATE_IMAGE_DUPLICATE,
    PROBES,
    Probe,
)
from tests.canary.scan import (
    API_PATH,
    SECTION_PATH,
    SESSION_STATES,
    WRITE_LEAK,
    _secrets,
    all_requests,
    comparable,
    endpoints,
    in_section,
    marker_control,
    positive_control,
    requests,
    sample_ids,
    sampled_requests,
    scan_public,
    send,
    set_state,
    snapshot_public,
    url_patterns,
    warm_probe_ids,
)
from tests.helpers import make_owner_client, unlock

REAL_PROBES = [probe for probe in PROBES if not probe.leaky]
LEAKY_PROBES = [probe for probe in PROBES if probe.leaky]
# Data endpoints only in the differential check: pages embed a fresh CSRF token on every
# render.
DATA_PROBES = [probe for probe in REAL_PROBES if probe.returns_data or probe.differential]
WRITE_PROBES = [probe for probe in REAL_PROBES if probe.mutates]
CONTROL_PROBES = [probe for probe in REAL_PROBES if probe.returns_data]
# Reader and the assistant: no NSFW in either mode, the same answer in both.
MARKER_PROBES = [probe for probe in REAL_PROBES if probe.marker]
# The bytes of a picture, from the copy kept here or from the sync folder.
PICTURE_PROBES = [
    probe for probe in REAL_PROBES if probe.endpoint[1].startswith("/api/media/{media_id}/")
]
# Writes that really delete PRIVATE rows in PRIVATE mode (then rolled back).
PURGES = {
    ("DELETE", "/api/trash/{entry_id}"),
    ("POST", "/api/trash/empty"),
    ("DELETE", "/api/media/trash/{media_id}"),
}


def probe_name(probe: Probe) -> str:
    """The test id: method and path as requested (several probes share an endpoint)."""
    if probe in ASSISTANT_ENTRY_WORDS and probe.body:
        body = json.loads(probe.body)
        return f"{probe.endpoint[0]} {probe.path} {body['scope']} {body['text']}"
    if probe is ASSISTANT_MUST_HAVE:
        return f"{probe.endpoint[0]} {probe.path} must_have"
    if probe is ASSISTANT_MUST_NOT_HAVE:
        return f"{probe.endpoint[0]} {probe.path} must_not_have"
    if probe.headers:
        suffix = " ".join(f"{name}={value}" for name, value in probe.headers)
        return f"{probe.endpoint[0]} {probe.path} {suffix}"
    return f"{probe.endpoint[0]} {probe.path}"


def each(probes: list[Probe]) -> pytest.MarkDecorator:
    return pytest.mark.parametrize("probe", probes, ids=probe_name)


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


@dataclass(frozen=True)
class _Baseline:
    fixtures: Fixtures
    drive_dir: Path
    answer_jobs: dict[UUID, answers.AnswerJob]


@contextmanager
def _baseline_vault(
    drive_dir: Path, *, build: Callable[[], Fixtures] = build_fixtures
) -> Iterator[_Baseline]:
    """Build the synthetic vault once inside an outer transaction that always rolls back."""
    with transaction.atomic():
        try:
            with override_settings(SYNC_DIR=drive_dir), pytest.MonkeyPatch.context() as mp:
                mp.setattr(feed_adapters, "feed_fetcher", OfflineFetcher)
                mp.setattr(answers, "_jobs", {})
                configure_drive(django_settings, drive_dir, mp)
                built = build()
                warm_probe_ids(PROBES, built)
                answer_jobs = dict(answers._jobs)
            yield _Baseline(fixtures=built, drive_dir=drive_dir, answer_jobs=answer_jobs)
        finally:
            transaction.set_rollback(True)


@pytest.fixture(scope="module")
def baseline(
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[_Baseline]:
    with (
        django_db_blocker.unblock(),
        _baseline_vault(tmp_path_factory.mktemp("canary-drive")) as built,
        django_db_blocker.block(),
    ):
        yield built


@contextmanager
def _test_world(baseline: _Baseline, drive_dir: Path) -> Iterator[Fixtures]:
    """Copy the baseline's drive folder, the pictures kept beside it, caches and Fixtures
    object for one test."""
    shutil.copytree(baseline.drive_dir, drive_dir)
    shutil.copytree(data_dir_beside(baseline.drive_dir), data_dir_beside(drive_dir))
    with override_settings(SYNC_DIR=drive_dir), pytest.MonkeyPatch.context() as mp:
        bind_drive(django_settings, drive_dir, mp)
        mp.setattr(answers, "_jobs", dict(baseline.answer_jobs))
        built = copy.deepcopy(baseline.fixtures)
        mp.setattr(feed_adapters, "feed_fetcher", lambda: built.feed_fetcher)
        mp.setattr(feed_adapters, "picture_fetcher", lambda: built.picture_fetcher)
        yield built


def _connect_canary_gmail(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a connected Gmail fake with one readable mail and a chosen day for `/read`."""
    now = SystemClock().now()
    today = timezone.localdate(now)
    keys = FakeGmailKeys(
        StoredGmailKey(
            client_id="canary-cid",
            client_secret="canary-csec",
            refresh_token="canary-rt",
            address=CANARY_GMAIL_ADDRESS,
        )
    )
    box = FakeMailBox(
        email_address=CANARY_GMAIL_ADDRESS,
        mails={
            "canaryread1": RawMail(
                "canaryread1",
                now,
                mb_card_mail(
                    occurred=timezone.localtime(now).strftime("%Y-%m-%d %H:%M:%S"),
                    payee="Synthetic read shop",
                ),
            )
        },
    )
    monkeypatch.setattr(finance_adapters, "gmail_keys", lambda: keys)
    monkeypatch.setattr(
        finance_adapters,
        "mail_box",
        lambda client, refresh_token, *, access_token="", sign_in=None: box,
    )
    MailReading.objects.update_or_create(
        pk=MAIL_READING_ID,
        defaults={"read_from": today - timedelta(days=7), "connected_at": now},
    )


@pytest.fixture
def fixtures(
    baseline: _Baseline,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[Fixtures]:
    with _test_world(baseline, tmp_path / "drive") as built:
        callspec = getattr(request.node, "callspec", None)
        probe = callspec.params.get("probe") if callspec is not None else None
        if probe in ASSISTANT_ANSWER_PROBES:
            monkeypatch.setattr(
                answers,
                "_spawn",
                lambda job: answers.run_answer(
                    job,
                    embedder=query_embedder(),
                    writer=default_writer(),
                ),
            )
            with (
                ollama_stub() as (url, _),
                override_settings(OLLAMA_URL=url, ANSWER_MODEL="echo"),
            ):
                yield built
        elif probe is ASSISTANT_MEANING:
            with (
                ollama_stub(lambda texts: [[1.0, 0.0] for _ in texts]) as (url, _),
                override_settings(OLLAMA_URL=url),
            ):
                yield built
        elif probe is not None and probe.endpoint == BANK_MAIL_READ.endpoint:
            _connect_canary_gmail(monkeypatch)
            yield built
        else:
            yield built


_MUTATION_ID = UUID("00000000-0000-0000-0000-000000000001")
_MUTATION_KEY = ("canary-isolation-mess",)
_MUTATION_NAME = "CANARY-ISOLATION-MESS"
_MUTATION_URL = "https://canary-isolation-mess.test/rss"
_MUTATION_FILE = "isolation-mess.age"


@pytest.mark.django_db
def test_baseline_teardown_leaves_no_entries(tmp_path: Path) -> None:
    # Sits before any test that activates the module-scoped `baseline` fixture, so the
    # database starts empty and `_baseline_vault` must roll back its own rows on exit.
    assert not Entry.objects.exists()
    with _baseline_vault(tmp_path / "normal") as built:
        assert built.fixtures.private_ids
        assert Entry.objects.exists()
    assert not Entry.objects.exists()

    def fail_inside() -> None:
        with _baseline_vault(tmp_path / "failed"):
            assert Entry.objects.exists()
            raise RuntimeError("synthetic failure")

    with pytest.raises(RuntimeError, match="synthetic failure"):
        fail_inside()
    assert not Entry.objects.exists()


@pytest.mark.django_db
def test_baseline_build_disables_real_feeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate module-fixture timing, before conftest's function-scoped guard runs.
    monkeypatch.setattr(feed_adapters, "feed_fetcher", feed_adapters.UrlFeedFetcher)

    class _Checked(Exception):
        pass

    def check_fetcher() -> Fixtures:
        fetcher = feed_adapters.feed_fetcher()
        assert not isinstance(fetcher, feed_adapters.UrlFeedFetcher)
        with pytest.raises(AssertionError, match="fake fetcher"):
            fetcher.fetch("https://example.test/feed", etag="", last_modified="")
        raise _Checked

    def run_build() -> None:
        with _baseline_vault(tmp_path / "offline", build=check_fetcher):
            pass

    with pytest.raises(_Checked):
        run_build()


def test_requests_rejects_empty_ids_or_names() -> None:
    entry_id = UUID("00000000-0000-0000-0000-000000000002")
    path_id_probe = Probe(
        endpoint=("GET", "/api/entries/{entry_id}"),
        path=f"/api/entries/{ID}",
        returns_data=True,
    )
    body_id_probe = Probe(
        endpoint=("POST", "/api/search"),
        path="/api/search",
        body='{"tags": ["' + ID + '"]}',
        returns_data=True,
    )
    name_probe = Probe(
        endpoint=("POST", "/api/search"),
        path="/api/search",
        body='{"text": "' + NAME + '"}',
        returns_data=True,
    )
    with pytest.raises(ValueError, match="takes an id"):
        requests(path_id_probe, ids=(), names=["name"], public_entry=entry_id, public_person=None)
    with pytest.raises(ValueError, match="takes an id"):
        requests(body_id_probe, ids=(), names=["name"], public_entry=entry_id, public_person=None)
    with pytest.raises(ValueError, match="takes a name"):
        requests(name_probe, ids=[entry_id], names=(), public_entry=entry_id, public_person=None)


def _assert_baseline_clean_then_mutate(world: Fixtures) -> None:
    extra_image = picture_bytes(color="green")
    extra_digest = sha256(extra_image).hexdigest()
    assert django_settings.SYNC_DIR is not None
    media_dir = Path(django_settings.SYNC_DIR) / "PV-Media"

    assert Entry.objects.filter(pk__in=world.private_ids).exists()
    assert not Media.objects.filter(sha256=extra_digest).exists()
    assert not (media_dir / _MUTATION_FILE).exists()
    assert _MUTATION_ID not in world.private_ids
    assert _MUTATION_NAME not in world.private_names
    assert _MUTATION_KEY not in world.probe_ids
    assert _MUTATION_URL not in world.feed_fetcher.answers
    assert (_MUTATION_URL, "", "") not in world.feed_fetcher.calls
    assert answers._jobs == {}

    delete_private(world)
    assert not Entry.objects.filter(pk__in=world.private_ids).exists()
    media_services.add_media(
        world.public_ids[0], mode=PrivacyMode.PRIVATE, files=[upload(data=extra_image)]
    )
    (media_dir / _MUTATION_FILE).write_bytes(b"synthetic mess")
    world.private_ids.append(_MUTATION_ID)
    world.private_names.append(_MUTATION_NAME)
    world.probe_ids[_MUTATION_KEY] = [_MUTATION_ID]
    world.feed_fetcher.answers[_MUTATION_URL] = FetchAnswer(200, b"")
    world.feed_fetcher.calls.append((_MUTATION_URL, "", ""))
    answers._jobs[_MUTATION_ID] = answers.AnswerJob(
        id=_MUTATION_ID,
        question="synthetic mess",
        scope=SearchScope.ALL,
        page_id=None,
        page_title=None,
        created=SystemClock().now(),
        cancel=Cancel(1),
    )


@pytest.mark.django_db
def test_baseline_isolation_across_per_test_worlds(baseline: _Baseline, tmp_path: Path) -> None:
    for run in ("first", "second"):
        with transaction.atomic():
            try:
                with _test_world(baseline, tmp_path / run) as world:
                    _assert_baseline_clean_then_mutate(world)
            finally:
                transaction.set_rollback(True)


@pytest.mark.django_db
@each([ASSISTANT_ANSWER])
def test_an_answer_is_not_found_in_either_mode_once_its_entry_is_nsfw(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    [request] = all_requests(probe, fixtures)
    started = send(owner, probe, request)
    assert started.status_code == 202
    url = f"{ANSWER_PATH}/{started.json()['id']}"
    kept = owner.get(url).json()
    assert kept["state"] == "done"
    assert str(fixtures.public_work) in {source["id"] for source in kept["citations"]}
    unlock(owner)
    assert owner.get(url).status_code == 200

    assert fixtures.public_work is not None
    set_nsfw(fixtures.public_work, mode=PrivacyMode.PRIVATE, nsfw=True, now=SystemClock().now())
    for _ in ("with the PIN", "without"):
        assert owner.get(url).status_code == 404
        assert owner.get(ANSWER_PATH).json() == []
        owner.post("/privacy/lock/")


@pytest.mark.django_db
@each(ASSISTANT_ENTRY_WORDS)
def test_entry_word_probe_finds_only_the_normal_entry_without_ollama(
    probe: Probe,
    owner: Client,
    fixtures: Fixtures,
) -> None:
    [request] = all_requests(probe, fixtures)
    for private in (False, True):
        if private:
            unlock(owner)
        data = send(owner, probe, in_section(request) if private else request).json()
        assert data["results"]
        assert {hit["id"] for hit in data["results"]} <= {str(i) for i in fixtures.public_ids}
        assert data["words_only"] == "not_configured"


def test_reader_and_assistant_probes_have_a_normal_marker_instead_of_the_canary() -> None:
    never = [
        p for p in REAL_PROBES if p.endpoint[1].startswith(("/api/reader/", "/api/assistant/"))
    ]
    assert never == MARKER_PROBES
    assert not [probe for probe in never if probe.returns_data or not probe.differential]


@pytest.mark.django_db
@each(MARKER_PROBES)
def test_reader_and_assistant_answer_the_same_with_the_pin(
    probe: Probe, owner: Client, fixtures: Fixtures, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    public, problems = marker_control(probe, fixtures, owner)
    assert problems == []
    unlock(owner)
    assert owner.get("/api/privacy/status").json()["mode"] == PrivacyMode.PRIVATE
    for section in (False, True):
        assert marker_control(probe, fixtures, owner, section=section) == (public, [])
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text


@pytest.mark.django_db
@each([ASSISTANT_ANSWER_LIST])
def test_the_listed_answer_of_the_probe_has_sources(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    # Its marker is the question itself; without sources the state would be `no_sources`.
    [request] = all_requests(probe, fixtures)
    [job] = send(owner, probe, request).json()
    assert job["state"] == "done"


@pytest.mark.django_db
def test_the_wallet_check_probe_returns_a_hint(owner: Client, fixtures: Fixtures) -> None:
    probe = next(
        p for p in PROBES if p.endpoint == ("GET", "/api/wallets/{entry_id}/checks/{check_id}")
    )
    answers = []
    for req in all_requests(probe, fixtures):
        response = send(owner, probe, req)
        if response.status_code == 200:
            answers.append(response.json())
    assert len(answers) == 1
    assert any(hint["reason"] == "other_wallet" for hint in answers[0]["hints"])


@pytest.mark.django_db
def test_the_put_budgets_probe_updates_at_least_one_category(
    owner: Client, fixtures: Fixtures
) -> None:
    from apps.finance.models import Category

    probe = next(
        p for p in PROBES if p.endpoint == ("PUT", "/api/budgets") and p.targets == (Category,)
    )
    ok_answers = []
    for req in all_requests(probe, fixtures):
        response = send(owner, probe, req)
        if response.status_code == 200:
            ok_answers.append(response.json())
    assert ok_answers
    assert any(row["amount"] == "200000" for answer in ok_answers for row in answer["budgets"])


@pytest.mark.django_db
def test_the_recurring_write_probes_succeed_at_least_once(
    owner: Client, fixtures: Fixtures
) -> None:
    recurring_writes = [
        probe
        for probe in PROBES
        if probe.mutates and probe.endpoint[1].startswith("/api/recurring")
    ]
    assert len(recurring_writes) == 8
    for probe in recurring_writes:
        expected = (
            204
            if probe.endpoint[0] == "DELETE"
            else (201 if probe.endpoint == ("POST", "/api/recurring") else 200)
        )
        statuses = [send(owner, probe, req).status_code for req in all_requests(probe, fixtures)]
        assert expected in statuses, (
            f"{probe.endpoint} {probe.body} never returned {expected}: {set(statuses)}"
        )


@pytest.mark.django_db
def test_the_bank_mail_write_probes_succeed_at_least_once(
    owner: Client, fixtures: Fixtures, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connect_canary_gmail(monkeypatch)
    mail_writes = [
        probe
        for probe in PROBES
        if probe.mutates and probe.endpoint[1].startswith("/api/bank-mail")
    ]
    assert len(mail_writes) == 7
    for probe in mail_writes:
        responses = [send(owner, probe, req) for req in all_requests(probe, fixtures)]
        statuses = [resp.status_code for resp in responses]
        assert 200 in statuses, f"{probe.endpoint} {probe.body} never returned 200: {set(statuses)}"
        if probe.endpoint == BANK_MAIL_READ.endpoint:
            assert responses[0].json() == {"entered": 0, "waiting": 1, "more": False}
    # Same read probe succeeds identically with the PIN open (PRIVATE / NSFW section).
    unlock(owner)
    [read_req] = all_requests(BANK_MAIL_READ, fixtures)
    for req in (read_req, in_section(read_req)):
        resp = send(owner, BANK_MAIL_READ, req)
        assert resp.status_code == 200
        assert resp.json() == {"entered": 0, "waiting": 1, "more": False}


def test_every_endpoint_is_probed_or_allowlisted() -> None:
    known = endpoints()
    probed = {probe.endpoint for probe in PROBES}
    unaccounted = {
        endpoint
        for endpoint in known
        if endpoint not in probed
        and endpoint not in ALLOWLIST
        and not endpoint[1].startswith(tuple(ALLOWLIST_PREFIXES))
    }
    assert unaccounted == set(), "add a probe or an allow-list reason in canary/probes.py"
    stale = (probed | set(ALLOWLIST)) - known
    assert stale == set(), "these probes or allow-list entries no longer match an endpoint"


def test_the_nsfw_section_has_the_same_addresses_as_the_api() -> None:
    # `endpoints()` lists the normal ones only, so nothing may exist in the section alone.
    api = {f"/{pattern}" for pattern in url_patterns() if f"/{pattern}".startswith(API_PATH)}
    section = {path for path in api if path.startswith(SECTION_PATH)}
    assert section
    assert {API_PATH + path.removeprefix(SECTION_PATH) for path in section} == api - section


@pytest.mark.django_db
@pytest.mark.parametrize("state", SESSION_STATES)
def test_the_closed_section_answers_every_probe_the_same(
    state: str, owner: Client, fixtures: Fixtures
) -> None:
    # Before any view: with an id that exists, hidden or not, or none, known path or not.
    answers_seen, asked = set(), 0
    for probe in REAL_PROBES:
        for request in sampled_requests(probe, fixtures):
            path = in_section(request).path
            if not path.startswith(SECTION_PATH):
                continue
            client = set_state(state, owner)
            response = client.generic(
                probe.endpoint[0], path, request.body or "", content_type="application/json"
            )
            answers_seen.add((response.status_code, response.content.decode()))
            asked += 1
    assert asked > len(REAL_PROBES)
    [(status, body)] = answers_seen
    assert (status, json.loads(body)) == (
        (401, {"detail": "Unauthorized"})
        if state == "anonymous"
        else (403, {"detail": "Nhập PIN để mở phần NSFW."})
    )


# Reads that list entries (a page, a search), with every filter the probes know.
LIST_ENDPOINTS = {("POST", "/api/search"), ("POST", "/api/search/module")}
LIST_PROBES = [
    probe
    for probe in CONTROL_PROBES
    if probe.endpoint in LIST_ENDPOINTS
    or (
        probe.endpoint[0] == "GET"
        and probe.endpoint[1].startswith(API_PATH)
        and "{" not in probe.endpoint[1]
        and probe.endpoint[1] != "/api/media"  # the pictures of one entry, 404 without it
    )
]
# These list every kind; the list of a kind that cannot be NSFW is the same in the section.
LISTS_OF_ALL_KINDS = LIST_ENDPOINTS | {
    ("GET", "/api/entries"),
    ("GET", "/api/trash"),
    ("GET", "/api/media/trash"),
    ("GET", "/api/media/check"),
}
# These list pictures: the entry of each stands beside its id.
PICTURE_LISTS = {("GET", "/api/media/trash"), ("GET", "/api/media/check")}


def _listed_ids(data: Any, *, key: str = "id") -> set[str]:
    """The ids of a list answer: its `items` or `lines`, the `items` of its `groups`, or its
    rows."""
    if isinstance(data, list):
        return {str(row[key]) for row in data if key in row}
    found = _listed_ids(data.get("items", data.get("lines", [])), key=key)
    for group in data.get("groups", []):
        found |= _listed_ids(group, key=key)
    return found


@pytest.mark.django_db
@each(LIST_PROBES)
def test_no_list_of_the_section_holds_a_normal_entry(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    unlock(owner)
    shown: set[str] = set()
    key = "entry_id" if probe.endpoint in PICTURE_LISTS else "id"
    for request in all_requests(probe, fixtures):
        response = send(owner, probe, in_section(request))
        assert response.status_code == 200
        shown |= _listed_ids(response.json(), key=key)
    if probe.endpoint in PICTURE_LISTS:
        assert shown  # the ids stand where this test looks for them
    normal = Entry.objects.filter(pk__in=shown, nsfw=False)
    kinds = set(normal.values_list("kind", flat=True))
    if probe.endpoint not in LISTS_OF_ALL_KINDS:
        kinds = {kind for kind in kinds if can_be_nsfw(kind)}
    assert kinds == set()


def test_the_section_lists_of_every_kind_are_probed() -> None:
    probed = {probe.endpoint for probe in LIST_PROBES}
    kinds = {f"/api/{name}" for name in ("fiction", "film", "people", "accounts", "collections")}
    assert probed >= LISTS_OF_ALL_KINDS | {("GET", path) for path in kinds}


DOWNLOADS = [probe for probe in REAL_PROBES if probe.endpoint == ("GET", "/api/export/{module}")]


def test_every_export_has_a_differential_probe() -> None:
    modules = {exporter.module for exporter in EXPORTERS.all()}
    assert {probe.path for probe in DOWNLOADS if probe.differential} == {
        f"/api/export/{module}" for module in modules | {"nothing"}
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("module", "query", "extension"),
    [
        ("fiction", "synthetic story", "json"),
        ("film", "synthetic film", "json"),
        ("fiction", "synthetic story", "md"),
        ("film", "synthetic film", "md"),
        ("notes", "Synthetic kitchen note plain", "md"),
        ("notes", "Synthetic kitchen note aliased", "csv"),
        ("places", "synthetic story", "csv"),  # the name of hidden stories, not of a place
    ],
)
def test_import_preview_and_template_hide_nsfw_without_the_pin(
    owner: Client,
    fixtures: Fixtures,
    module: str,
    query: str,
    extension: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    path = f"/admin/import/{module}/"
    page = Probe(endpoint=("GET", path), path=path, returns_data=False)
    template = Probe(
        endpoint=("GET", f"{path}template.csv"),
        path=f"{path}template.csv",
        returns_data=False,
    )
    # The files have no canary. Any canary in the PRIVATE response comes from dedup.
    data = {
        "csv": f"Tên\n{query}",
        "json": json.dumps([{"Tên": query}]),
        "md": f"# {query}\nSynthetic import content.",
    }[extension]
    files: tuple[tuple[str, str, bytes], ...] = (("file", f"probe.{extension}", data.encode()),)
    if extension == "md":
        files += (("file", "other.md", b"# Synthetic import companion\nAnother body."),)
    preview = Probe(
        endpoint=("POST", path),
        path=path,
        # A note and a place are never NSFW: nothing hidden to show.
        returns_data=module not in {"notes", "places"},
        body='{"action":"preview"}',
        multipart_files=files,
    )
    confirm = Probe(
        endpoint=("POST", path),
        path=path,
        returns_data=False,
        body='{"action":"import","fingerprint":"stale","chosen":["1"]}',
    )
    cancel = Probe(
        endpoint=("POST", path), path=path, returns_data=False, body='{"action":"cancel"}'
    )
    token = (r'name="csrfmiddlewaretoken" value="\w+"',)  # new at each render
    probes = [
        replace(probe, differential_masks=token)
        for probe in (page, template, preview, confirm, cancel)
    ]
    assert scan_public(probes, fixtures, owner) == []
    assert positive_control(probes, fixtures, owner) == []
    snapshot_public(probes[-1:], fixtures, owner)  # no file waits, as after a snapshot
    with_private = snapshot_public(probes, fixtures, owner)
    delete_private(fixtures)
    assert snapshot_public(probes, fixtures, owner) == with_private
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text


@pytest.mark.django_db
def test_summaries_pages_and_downloads_hide_nsfw_without_the_pin(
    owner: Client,
    fixtures: Fixtures,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from apps.fiction.models import Fiction
    from apps.film.models import Film
    from tests.canary.probes import ID
    from tests.canary.scan import SESSION_STATES

    caplog.set_level(logging.DEBUG)
    token = (r'name="csrfmiddlewaretoken" value="\w+"',)
    probes: list[Probe] = [
        Probe(
            endpoint=("GET", f"/admin/summaries/{{id}}/{suffix}"),
            path=f"/admin/summaries/{ID}/{suffix}",
            returns_data=True,
            targets=(Fiction, Film),
            differential_masks=token,
        )
        for suffix in ("", "text/", "export/")
    ]
    # Anonymous redirects to /admin/login/?next=<path> (echoing the requested URL).
    logged_in_public = [state for state in SESSION_STATES if state != "anonymous"]
    assert scan_public(probes, fixtures, owner, states=logged_in_public) == []
    assert positive_control(probes, fixtures, owner) == []
    with_private = snapshot_public(probes, fixtures, owner)
    delete_private(fixtures)
    assert snapshot_public(probes, fixtures, owner) == with_private
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text

    anon = Client()
    for suffix in ("", "text/", "export/"):
        res = anon.get(f"/admin/summaries/{fixtures.missing_id}/{suffix}")
        assert res.status_code == 302
        assert res["Location"].startswith("/admin/login/?next=")
        assert CANARY not in res.content.decode()


@pytest.mark.django_db
@each(REAL_PROBES)
def test_public_mode_never_shows_private_data(
    probe: Probe, owner: Client, fixtures: Fixtures, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    leaks = scan_public([probe], fixtures, owner)
    assert [str(leak) for leak in leaks] == []
    # Logs may carry ids (hard rule 2; Django echoes request paths), never content.
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text


@pytest.mark.django_db
@each(DATA_PROBES)
def test_public_responses_ignore_private_data(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    # Differential check: counts, totals and pages must not change with PRIVATE rows.
    linked = _normal_records_linked_to_nsfw(probe)
    with_private = snapshot_public([probe], fixtures, owner)
    delete_private(fixtures)
    without_private = snapshot_public([probe], fixtures, owner)
    changed = [path for path in with_private if with_private[path] != without_private[path]]
    # By design (plan N3a) such a record refuses another link, with the fixed text alone.
    assert changed == [path for path in with_private if any(f"/{pk} " in path for pk in linked)]
    for path in changed:
        status, body = with_private[path]
        assert (status, json.loads(body)) == (400, {"detail": LinkedToNsfw.public_message})


def _answers_by_pin(
    probe: Probe, fixtures: Fixtures, owner: Client
) -> list[dict[str, tuple[int, bytes]]]:
    """The answers of the normal path with the PIN closed and open. What dedup and the quick
    check say of hidden matches is compared too; only the ids and times that are new on every
    request are left out."""
    whole = probe.returns_data or probe.differential
    if by_design := set(probe.differential_ignore) & set(CHECK_BY_DESIGN):
        kept = tuple(key for key in probe.differential_ignore if key not in by_design)
        probe = replace(probe, differential_ignore=kept)
    return [
        {
            # Of another write: its status and any refusal. The new record has its own ids.
            request: (status, body if whole or status >= 400 else b"")
            for request, (status, body) in snapshot_public(
                [probe], fixtures, owner, state=state
            ).items()
        }
        for state in ("public", "open")
    ]


@pytest.mark.django_db
@each([p for p in REAL_PROBES if p.path.startswith(API_PATH) and (p in DATA_PROBES or p.mutates)])
def test_the_pin_changes_nothing_on_the_normal_path(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    closed, opened = _answers_by_pin(probe, fixtures, owner)
    assert closed
    assert opened == closed


def _normal_records_linked_to_nsfw(probe: Probe) -> set[UUID]:
    if probe.changes_link is None:
        return set()
    model, field = probe.changes_link
    normal = model._default_manager.filter(nsfw=False, deleted_at__isnull=True)
    linked = set(normal.filter(**{f"{field}__nsfw": True}).values_list("pk", flat=True))
    assert linked  # or the refusal is not exercised
    return linked


@pytest.mark.django_db
@each([ASSISTANT_MEANING])
def test_assistant_probe_exercises_meaning_and_leftover_words(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    [request] = all_requests(probe, fixtures)

    with CaptureQueriesContext(connection) as queries:
        response = send(owner, probe, request)
    assert response.status_code == 200
    data = response.json()
    assert data["words_only"] is None
    [hit] = data["results"]
    assert hit["path"] == "Slate"
    assert any("CREATE VIRTUAL TABLE temp.assistant_words_visible" in q["sql"] for q in queries)


@pytest.mark.django_db
@each([ASSISTANT_MEANING])
def test_assistant_probe_ignores_private_vectors_when_public_has_none(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    Chunk.objects.filter(source="ideaverse").update(vector=None)

    before = snapshot_public([probe], fixtures, owner)
    [(status, body)] = before.values()
    assert status == 200
    assert json.loads(body)["words_only"] == "no_vectors"
    delete_private(fixtures)
    assert snapshot_public([probe], fixtures, owner) == before


@pytest.mark.django_db
def test_public_upload_of_a_hidden_entrys_picture_says_nothing_about_it(
    owner: Client, fixtures: Fixtures
) -> None:
    probe = PRIVATE_IMAGE_DUPLICATE
    [request] = all_requests(probe, fixtures)
    [data] = [content for _, _, content in probe.multipart_files]
    hidden = Media.objects.filter(pk__in=fixtures.private_ids, sha256=sha256(data).hexdigest())
    assert hidden.filter(entry__nsfw=True).exists()

    def answer() -> tuple[int, list[dict[str, Any]]]:
        response = send(owner, probe, request)
        rows = response.json()
        for row in rows:
            del row["id"], row["created_at"]  # new on every upload
        return response.status_code, rows

    with_private = answer()
    assert with_private[0] == 201
    delete_private(fixtures)
    assert answer() == with_private


@pytest.mark.django_db
@each(PICTURE_PROBES)
def test_public_picture_answers_are_the_same_with_and_without_copies_here(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    kept = media_adapters.local_pictures().names()
    images = Media.objects.filter(pk__in=[*fixtures.public_ids, *fixtures.private_ids])
    assert len(kept) == 2 * images.count() > 0  # the hidden and trashed ones too
    with_copies = snapshot_public([probe], fixtures, owner)
    drop_copies()
    assert snapshot_public([probe], fixtures, owner) == with_copies
    assert {status for status, _ in with_copies.values()} == {200, 404}


@pytest.mark.django_db
def test_the_picture_check_counts_only_normal_pictures(owner: Client, fixtures: Fixtures) -> None:
    """The one number the differential check of this probe leaves out."""
    of_normal = Media.objects.filter(entry__nsfw=False)
    assert of_normal.filter(pk__in=fixtures.private_ids).exists()  # of an entry in the trash
    before = owner.get("/api/media/check").content
    assert json.loads(before)["counts"]["pictures"] == of_normal.count()
    Media.objects.filter(entry__nsfw=True).delete()
    assert owner.get("/api/media/check").content == before


def test_the_purges_are_write_probes() -> None:
    assert {probe.endpoint for probe in WRITE_PROBES} >= PURGES


@pytest.mark.django_db
@each(WRITE_PROBES)
def test_write_probes_leave_the_fixtures_as_they_were(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    def state() -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
        return (
            list(Entry.objects.order_by("pk").values_list("pk", "deleted_at", "rev")),
            list(Media.objects.order_by("pk").values_list("pk", "deleted_at", "is_primary", "rev")),
        )

    before = state()
    scan_public([probe], fixtures, owner, states=("public",))  # the main scan does all states
    unlock(owner)  # the NSFW section: purge and empty really delete PRIVATE rows here
    statuses = {
        send(owner, probe, in_section(request)).status_code
        for request in all_requests(probe, fixtures)
    }
    if probe.endpoint in PURGES:
        # Purge and empty really ran (and were rolled back), not only answered "not found".
        assert 204 in statuses
    assert state() == before


def test_every_write_probe_is_marked_as_one() -> None:
    # An unmarked write would keep its changes for the probe's later requests and skip the
    # PRIVATE-row check. Dedup, search and the quick check are POST only to keep words out
    # of URLs: they read.
    reads_by_post = {
        ("POST", "/api/dedup"),
        ("POST", "/api/search"),
        ("POST", "/api/search/module"),
        ("POST", "/api/assistant/search"),
        ("POST", "/api/accounts/check"),  # the quick check reads too
    }
    unmarked = [
        probe.endpoint
        for probe in PROBES
        if probe.endpoint[0] != "GET" and probe.endpoint not in reads_by_post and not probe.mutates
    ]
    assert unmarked == []


@pytest.mark.django_db
@each(CONTROL_PROBES)
def test_private_mode_shows_private_data(
    probe: Probe, owner: Client, fixtures: Fixtures, caplog: pytest.LogCaptureFixture
) -> None:
    # Positive control: proves the scan looks where PRIVATE data would appear.
    caplog.set_level(logging.DEBUG)
    assert positive_control([probe], fixtures, owner) == []
    # Logs carry ids only, in PRIVATE mode too (hard rule 2).
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text


@pytest.mark.django_db
def test_scan_catches_a_leaky_endpoint(owner: Client, fixtures: Fixtures) -> None:
    assert LEAKY_PROBES, "the self-test needs the deliberately leaky endpoint"
    leaks = scan_public(LEAKY_PROBES, fixtures, owner, states=("public",))
    reasons = {leak.reason for leak in leaks}
    assert any(CANARY in reason for reason in reasons)
    # The route hidden from the schema was really requested, not only listed.
    assert any(leak.request.startswith("GET /api/canary-leaky/hidden/") for leak in leaks)
    assert "PRIVATE id answers differently from an unknown id" in reasons
    # A write that damages PRIVATE rows is caught although its answer is a bare 204.
    assert any(leak.reason == WRITE_LEAK and "empty-trash" in leak.request for leak in leaks)
    # A sync change naming a PRIVATE record, with no row changed (docs/modules/sync.md).
    assert any(leak.reason == WRITE_LEAK and "record-change" in leak.request for leak in leaks)


@pytest.mark.django_db
def test_the_open_state_catches_a_handler_that_reads_the_session(
    owner: Client, fixtures: Fixtures
) -> None:
    probe = LEAKY_SESSION_NOTES
    assert scan_public([probe], fixtures, owner, states=("public",)) == []
    leaks = scan_public([probe], fixtures, owner, states=("open",))
    assert any(CANARY in leak.reason for leak in leaks)
    closed, opened = _answers_by_pin(probe, fixtures, owner)
    assert opened != closed


def test_routes_hidden_from_the_schema_are_still_listed() -> None:
    assert ("GET", "/api/canary-leaky/hidden/{note_id}") in endpoints()


@pytest.mark.django_db
def test_differential_check_catches_a_leaky_count(owner: Client, fixtures: Fixtures) -> None:
    with_private = snapshot_public(LEAKY_PROBES, fixtures, owner)
    delete_private(fixtures)
    without_private = snapshot_public(LEAKY_PROBES, fixtures, owner)
    count_request = "GET /api/canary-leaky/count None"
    assert with_private[count_request] != without_private[count_request]


def test_differential_check_ignores_how_long_an_answer_took() -> None:
    quick, slow = (
        comparable(
            json.dumps({"id": seconds, "state_text": f"Xong sau {seconds} giây."}).encode(),
            ignore=ASSISTANT_PAGE_ANSWER.differential_ignore,
            masks=ASSISTANT_PAGE_ANSWER.differential_masks,
        )
        for seconds in (0, 1)
    )
    assert quick == slow


@pytest.mark.django_db
def test_scan_finds_private_text_in_every_form(owner: Client, fixtures: Fixtures) -> None:
    # The normalised canary (how names and search documents store it) and a PRIVATE alias
    # without the canary, escaped as \\uXXXX in JSON, both count as leaks.
    from tests.canary.scan import _text

    secrets = _secrets(fixtures)
    assert "canary private" in secrets
    alias = next(name for name in fixtures.private_names if CANARY not in name)
    escaped = HttpResponse(json.dumps({"name": alias}), content_type="application/json")
    assert alias in secrets
    assert alias.encode() in _text(escaped)


@pytest.mark.django_db
def test_only_a_purge_cascade_may_touch_private_link_rows(fixtures: Fixtures) -> None:
    # The one allowed PUBLIC-mode change to PRIVATE rows (docs/privacy.md → Writes in
    # PUBLIC mode): links deleted because their PUBLIC end was purged. Nothing else.
    from apps.people.models import Credit
    from apps.vault.services import purge_entry
    from tests.canary.scan import _damaged, _private_rows, _purgeable

    trashed = Entry.objects.filter(pk__in=fixtures.public_ids, deleted_at__isnull=False)
    person = next(e for e in trashed if e.kind == "people.person")
    before, purgeable = _private_rows(fixtures), _purgeable()
    purge_entry(person.pk, mode=PrivacyMode.PUBLIC)
    assert _damaged(before, _private_rows(fixtures), purgeable=purgeable) is False
    # Not in the trash before the write: a hard delete of a live entry is caught.
    assert _damaged(before, _private_rows(fixtures), purgeable=set()) is True
    before, purgeable = _private_rows(fixtures), _purgeable()
    hidden_credit = Credit.objects.filter(pk__in=fixtures.private_ids).first()
    assert hidden_credit is not None
    hidden_credit.delete()
    assert _damaged(before, _private_rows(fixtures), purgeable=purgeable) is True


@pytest.mark.django_db
def test_the_trash_shows_a_trashed_nsfw_collection_only_with_the_pin(
    owner: Client, fixtures: Fixtures
) -> None:
    trashed = Entry.objects.get(
        kind="collection.collection", pk__in=fixtures.private_ids, deleted_at__isnull=False
    )
    assert str(trashed.pk) not in owner.get("/api/trash").content.decode()
    unlock(owner)
    assert str(trashed.pk) not in owner.get("/api/trash").content.decode()
    assert str(trashed.pk) in owner.get("/api/nsfw/trash").content.decode()


@pytest.mark.django_db
def test_public_trash_hides_its_images_and_purge_can_remove_them(
    owner: Client, fixtures: Fixtures
) -> None:
    from tests.canary.scan import _damaged, _private_rows, _purgeable

    images = list(
        Media.objects.filter(entry_id__in=fixtures.public_ids, entry__deleted_at__isnull=False)
    )
    assert len(images) == 2
    entry_id = images[0].entry_id
    assert all(image.entry_id == entry_id for image in images)
    for suffix in ("file", "small"):
        missing = owner.get(f"/api/media/{fixtures.missing_id}/{suffix}")
        for image in images:
            response = owner.get(f"/api/media/{image.pk}/{suffix}")
            assert (response.status_code, response.content) == (404, missing.content)

    before, purgeable = _private_rows(fixtures), _purgeable()
    assert owner.delete(f"/api/trash/{entry_id}").status_code == 204
    assert not Media.objects.filter(entry_id=entry_id).exists()
    assert _damaged(before, _private_rows(fixtures), purgeable=purgeable) is False


@pytest.mark.django_db
def test_delete_private_removes_every_private_row_and_canary_text(fixtures: Fixtures) -> None:
    delete_private(fixtures)
    forbidden_ids = set(fixtures.private_ids) | set(fixtures.secret_ids)
    normalised_canary = normalize_name(CANARY)
    leftover_pks: list[str] = []
    leftover_text: list[str] = []
    for model in django_apps.get_models():
        leftover_pks.extend(
            f"{model._meta.label}:{pk}"
            for pk in model._default_manager.values_list("pk", flat=True)
            if pk in forbidden_ids
        )
        text_fields = [
            field
            for field in model._meta.concrete_fields
            if isinstance(field, (models.CharField, models.TextField, models.JSONField))
        ]
        if not text_fields:
            continue
        for row in model._default_manager.values("pk", *(field.name for field in text_fields)):
            for field in text_fields:
                value = row[field.name]
                if value is None:
                    continue
                text = (
                    json.dumps(value, ensure_ascii=False)
                    if isinstance(field, models.JSONField)
                    else str(value)
                )
                if (
                    CANARY in text
                    or CANARY.casefold() in text.casefold()
                    or normalised_canary in text
                    or normalised_canary in normalize_name(text)
                ):
                    leftover_text.append(f"{model._meta.label}.{field.name}:{row['pk']}")
    assert (leftover_pks, leftover_text) == ([], [])


@pytest.mark.django_db
def test_sampled_ids_include_a_private_row_for_every_targeted_probe(fixtures: Fixtures) -> None:
    targeted = [probe for probe in PROBES if probe.targets]
    missing: list[str] = []
    for probe in targeted:
        ids = set(sample_ids(fixtures, targets=probe.targets))
        for model in probe.targets:
            private_pks = set(
                model._default_manager.filter(pk__in=fixtures.private_ids).values_list(
                    "pk", flat=True
                )
            )
            if private_pks and not (ids & private_pks):
                missing.append(f"{probe.endpoint[0]} {probe.path} -> {model._meta.label}")
    assert missing == []

    # Probes that take no id skip id-list queries even when they declare `targets`.
    no_id_probe = next(
        probe
        for probe in targeted
        if probe.endpoint == ("POST", "/api/feed/fetch") and probe.body == '{"source_ids": []}'
    )
    fixtures.probe_ids.clear()
    with CaptureQueriesContext(connection) as queries:
        assert len(all_requests(no_id_probe, fixtures)) == 1
        assert len(sampled_requests(no_id_probe, fixtures)) == 1
    assert len(queries) == 0
    assert fixtures.probe_ids == {}
