import json
from collections import defaultdict
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory
from ninja import Schema
from ninja.security import django_auth

from apps.vault import services
from apps.vault.selectors import EntryNotFound, NotFoundError, ReferenceNotFound, TagNotFound
from config.api import ANONYMOUS_OPERATIONS, api


def test_health_endpoint_answers_ok_without_login(client: Client) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_every_operation_requires_login_unless_allowlisted() -> None:
    # The OpenAPI schema marks every operation that needs auth with `security`.
    schema = api.get_openapi_schema()
    operations = [op for path_item in schema["paths"].values() for op in path_item.values()]
    open_operations = {op["operationId"] for op in operations if not op.get("security")}
    assert open_operations == ANONYMOUS_OPERATIONS
    assert api.auth == [django_auth]
    # Protected operations must use the session scheme, not a custom auth that lets anyone in.
    schemes = {str(op["security"]) for op in operations if op["operationId"] not in open_operations}
    assert schemes == {str([{"SessionAuth": []}])}


def test_openapi_component_names_identify_one_json_schema() -> None:
    components = api.get_openapi_schema()["components"]["schemas"]
    by_name: dict[str, list[type[Schema]]] = defaultdict(list)
    seen: set[type[Schema]] = set()
    pending = Schema.__subclasses__()
    while pending:
        schema = pending.pop()
        if schema in seen:
            continue
        seen.add(schema)
        pending.extend(schema.__subclasses__())
        if schema.__module__.startswith("apps.") and schema.__name__ in components:
            by_name[schema.__name__].append(schema)

    # Ninja uses the class name as the key. Equal definitions (e.g. ErrorOut) can share it.
    collisions = {
        name: sorted(schema.__module__ for schema in schemas)
        for name, schemas in by_name.items()
        if len(schemas) > 1
        and len({json.dumps(schema.model_json_schema(), sort_keys=True) for schema in schemas}) > 1
    }
    assert collisions == {}


def test_openapi_keeps_reader_film_and_feed_source_shapes_separate() -> None:
    schemas = api.get_openapi_schema()["components"]["schemas"]
    assert schemas["TreeOut"]["properties"]["sources"]["items"] == {
        "$ref": "#/components/schemas/ReaderSourceOut"
    }
    assert schemas["FilmOut"]["properties"]["adapted_from"]["anyOf"][0] == {
        "$ref": "#/components/schemas/AdaptedFromOut"
    }
    assert set(schemas["AdaptedFromOut"]["properties"]) == {"id", "name"}
    assert "url" in schemas["SourceOut"]["properties"]


@pytest.mark.django_db
def test_api_docs_need_a_staff_login(client: Client) -> None:
    assert client.get("/api/openapi.json").status_code == 302
    assert client.get("/api/docs").status_code == 302


@pytest.mark.django_db
def test_openapi_schema_lists_every_endpoint(client: Client) -> None:
    staff = get_user_model().objects.create_user(
        username="staff", password="x-test-pw-1", is_staff=True
    )
    client.force_login(staff)
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/health" in paths
    assert set(paths["/api/assistant/search"]) == {"post"}
    assert set(paths["/api/notes"]) == {"get", "post"}
    assert set(paths["/api/notes/{entry_id}"]) == {"get", "patch"}
    assert set(paths["/api/collections"]) == {"get", "post"}
    assert set(paths["/api/places"]) == {"get", "post"}
    assert set(paths["/api/places/{entry_id}"]) == {"get", "patch"}
    for endpoint, methods in {
        "/api/feed/sources": {"get", "post"},
        "/api/feed/sources/{entry_id}": {"get", "patch"},
        "/api/feed/fetch": {"post"},
        "/api/feed/items": {"get"},
        "/api/feed/items/read": {"post"},
        "/api/feed/items/save": {"post"},
        "/api/feed/articles": {"get", "post"},
        "/api/feed/articles/{entry_id}": {"get", "patch"},
    }.items():
        assert set(paths[endpoint]) == methods
    assert {item["name"] for item in paths["/api/feed/items"]["get"]["parameters"]} == {
        "source",
        "since",
        "read",
        "limit",
        "offset",
    }
    for endpoint in ("/api/feed/sources", "/api/feed/articles"):
        assert {item["name"] for item in paths[endpoint]["get"]["parameters"]} == {
            "tags",
            "favorite",
            "limit",
            "offset",
        }
    assert set(paths["/api/provinces"]) == {"get"}
    assert set(paths["/api/provinces/{province_id}/wards"]) == {"get"}
    assert {item["name"] for item in paths["/api/places"]["get"]["parameters"]} == {
        "type",
        "status",
        "province",
        "country",
        "tags",
        "favorite",
        "limit",
        "offset",
    }
    assert set(paths["/api/collections/{entry_id}"]) == {"get", "patch"}
    assert set(paths["/api/collections/{entry_id}/items"]) == {"get", "post"}
    assert set(paths["/api/collection-items/{item_id}"]) == {"patch", "delete"}
    assert set(paths["/api/entries/{entry_id}/collections"]) == {"get"}
    assert set(paths["/api/media"]) == {"get", "post"}
    assert set(paths["/api/media/trash"]) == {"get"}
    assert set(paths["/api/media/trash/{media_id}/restore"]) == {"post"}
    assert set(paths["/api/media/trash/{media_id}"]) == {"delete"}
    assert set(paths["/api/media/check"]) == {"get", "post"}
    assert set(paths["/api/media/repair"]) == {"post"}
    assert set(paths["/api/media/{media_id}"]) == {"patch", "delete"}
    assert set(paths["/api/media/{media_id}/file"]) == {"get"}
    assert set(paths["/api/media/{media_id}/small"]) == {"get"}
    original = paths["/api/media/{media_id}/file"]["get"]["responses"]["200"]["content"]
    assert set(original) == {"image/jpeg", "image/png", "image/webp", "image/gif"}
    thumbnail = paths["/api/media/{media_id}/small"]["get"]["responses"]["200"]["content"]
    assert thumbnail == {"image/webp": {"schema": {"type": "string", "format": "binary"}}}
    multipart = paths["/api/media"]["post"]["requestBody"]["content"]
    assert set(multipart["multipart/form-data"]["schema"]["properties"]) == {
        "entry",
        "files",
        "caption",
    }
    assert {item["name"] for item in paths["/api/collections"]["get"]["parameters"]} == {
        "tags",
        "favorite",
        "limit",
        "offset",
    }
    assert {item["name"] for item in paths["/api/notes"]["get"]["parameters"]} == {
        "tags",
        "favorite",
        "limit",
        "offset",
    }
    assert set(paths["/api/wallets/{entry_id}/checks"]) == {"get", "post"}
    assert set(paths["/api/wallets/{entry_id}/checks/{check_id}"]) == {"get", "delete"}
    assert set(paths["/api/ledger"]) == {"get", "post"}
    assert set(paths["/api/ledger/{entry_id}"]) == {"get", "patch", "delete"}
    assert set(paths["/api/ledger/report"]) == {"get"}
    assert set(paths["/api/ledger/review"]) == {"get"}
    assert set(paths["/api/recurring"]) == {"get", "post"}
    assert set(paths["/api/recurring/{recurring_id}"]) == {"get", "patch", "delete"}
    assert set(paths["/api/recurring/{recurring_id}/turns/{due_on}"]) == {"post"}
    assert set(paths["/api/bank-mail"]) == {"get"}
    assert {item["name"] for item in paths["/api/bank-mail"]["get"]["parameters"]} == {
        "skipped_page"
    }
    assert set(paths["/api/bank-mail/read"]) == {"post"}
    assert set(paths["/api/bank-mail/read"]["post"]["responses"]) == {"200", "400", "409"}
    assert set(paths["/api/bank-mail/{mail_id}"]) == {"post"}
    assert set(paths["/api/budgets"]) == {"get", "put"}
    assert {item["name"] for item in paths["/api/budgets"]["get"]["parameters"]} == {
        "month",
        "currency",
    }
    report = paths["/api/ledger/report"]["get"]
    assert set(report["responses"]) == {"200", "400"}
    assert {item["name"] for item in report["parameters"]} == {
        "kind",
        "date",
        "month",
        "from",
        "to",
        "year",
    }
    assert all(item["required"] is False for item in report["parameters"])
    assert {item["name"] for item in paths["/api/ledger"]["get"]["parameters"]} == {
        "wallet",
        "flow",
        "category",
        "from",
        "to",
        "limit",
        "offset",
    }


def test_domain_errors_map_to_fixed_answers() -> None:
    # One place (config/api.py): not-found errors are one 404, every other domain error a
    # 400 with the class's fixed text, never a value of the record.
    request = RequestFactory().get("/api/x")
    for error in (EntryNotFound(), TagNotFound(), ReferenceNotFound(), services.GroupNotFound()):
        response = api.on_exception(request, error)
        assert (response.status_code, json.loads(response.content)) == (
            404,
            {"detail": NotFoundError.public_message},
        )
    response = api.on_exception(request, services.InvalidName())
    assert response.status_code == 400
    assert json.loads(response.content) == {"detail": services.InvalidName.public_message}

    from apps.finance import services as finance_services

    busy = api.on_exception(request, finance_services.MailReadBusy())
    assert busy.status_code == 409
    assert json.loads(busy.content) == {"detail": finance_services.MailReadBusy.public_message}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "post_account_decision_decided_on",
        "post_decision_decided_on",
        "patch_decision_decided_on",
        "post_wallet_opened_on",
        "patch_wallet_opened_on",
        "post_wallet_check_checked_on",
        "get_ledger_from",
        "get_ledger_to",
        "post_ledger_occurred_on",
        "patch_ledger_occurred_on",
        "put_budgets_month",
        "post_recurring_first_on",
        "post_recurring_last_on",
        "patch_recurring_first_on",
        "patch_recurring_last_on",
        "post_recurring_turn_due_on",
        "post_bank_mail_occurred_on",
        "get_feed_items_since",
        "post_feed_article_published_at",
        "patch_feed_article_published_at",
    ],
)
def test_api_date_inputs_reject_numbers_with_422_and_accept_iso_text(case: str) -> None:
    from datetime import UTC, date, datetime

    from django.utils import timezone

    from apps.feed.models import Article
    from apps.feed.tests.factories import ARTICLE_URL
    from apps.feed.tests.factories import article as make_article
    from apps.finance import services as finance_services
    from apps.finance.adapters import RawMail
    from apps.finance.models import (
        BankMail,
        Budget,
        CategoryFlow,
        LedgerEntry,
        LedgerFlow,
        MailState,
        Recurring,
        RecurringTurn,
        RepeatUnit,
        Wallet,
        WalletCheck,
    )
    from apps.finance.tests.factories import NOW as FIN_NOW
    from apps.finance.tests.factories import (
        book,
        currency_id,
        make_category,
        make_wallet,
    )
    from apps.finance.tests.mail_samples import mb_card_mail
    from apps.people import services as people_services
    from apps.people.models import Account, FollowDecision, FollowStatus
    from apps.people.tests.factories import make_account, tiktok
    from apps.vault import services as vault_services
    from shared.api_date import DATE_MESSAGE, DATETIME_MESSAGE
    from shared.privacy import PrivacyMode
    from tests.helpers import make_owner_client

    client = make_owner_client()
    json_type = "application/json"
    today = timezone.localdate(vault_services.clock.now())
    earlier = date(2026, 12, 1)
    day_ok = "2026-12-10"
    day_next = "2026-12-11"

    def send(method: str, url: str, body: dict[str, object] | None = None) -> Any:
        if method == "get":
            return client.get(url)
        return getattr(client, method)(url, json.dumps(body), content_type=json_type)

    def assert_422(response: Any, expected_msg: str) -> None:
        assert response.status_code == 422, (response.status_code, response.content)
        errors = response.json()["detail"]
        assert any(err["msg"] == expected_msg for err in errors), errors

    if case == "post_account_decision_decided_on":
        platform = tiktok()
        base = {
            "names": [{"text": "Kênh thử ngày", "language": "vi"}],
            "platform": str(platform.pk),
            "handle": "kenh_ngay_1",
        }
        bad = send(
            "post", "/api/accounts", {**base, "decision": {"status": "followed", "decided_on": 0}}
        )
        assert_422(bad, DATE_MESSAGE)
        assert not Account.objects.exists()
        assert not FollowDecision.objects.exists()
        good = send(
            "post",
            "/api/accounts",
            {**base, "decision": {"status": "followed", "decided_on": day_ok}},
        )
        assert good.status_code == 201
        assert good.json()["decision"]["decided_on"] == day_ok

    elif case == "post_decision_decided_on":
        account = make_account("Kênh quyết định", handle="kenh_qd")
        bad = send(
            "post",
            f"/api/accounts/{account.pk}/decisions",
            {"status": "followed", "decided_on": 0},
        )
        assert_422(bad, DATE_MESSAGE)
        assert not FollowDecision.objects.exists()
        good = send(
            "post",
            f"/api/accounts/{account.pk}/decisions",
            {"status": "followed", "decided_on": day_ok},
        )
        assert good.status_code == 201
        assert good.json()["decided_on"] == day_ok

    elif case == "patch_decision_decided_on":
        account = make_account("Kênh sửa quyết định", handle="kenh_sqd")
        decision = people_services.add_decision(
            account.pk,
            mode=PrivacyMode.PUBLIC,
            now=FIN_NOW,
            status=FollowStatus.FOLLOWED,
            decided_on=earlier,
        )
        bad = send("patch", f"/api/decisions/{decision.pk}", {"decided_on": 0})
        assert_422(bad, DATE_MESSAGE)
        decision.refresh_from_db()
        assert decision.decided_on == earlier
        good = send("patch", f"/api/decisions/{decision.pk}", {"decided_on": day_next})
        assert good.status_code == 200
        assert good.json()["decided_on"] == day_next

    elif case == "post_wallet_opened_on":
        vnd = str(currency_id("VND"))
        base = {
            "names": [{"text": "Ví thử ngày", "language": "vi"}],
            "wallet_type": "cash",
            "currency": vnd,
            "opening_balance": "100000",
        }
        bad = send("post", "/api/wallets", {**base, "opened_on": 0})
        assert_422(bad, DATE_MESSAGE)
        assert not Wallet.objects.exists()
        good = send("post", "/api/wallets", {**base, "opened_on": day_ok})
        assert good.status_code == 201
        assert good.json()["opened_on"] == day_ok

    elif case == "patch_wallet_opened_on":
        wallet = make_wallet("Ví sửa ngày", opened_on=earlier)
        bad = send("patch", f"/api/wallets/{wallet.pk}", {"opened_on": 0})
        assert_422(bad, DATE_MESSAGE)
        wallet.refresh_from_db()
        assert wallet.opened_on == earlier
        good = send("patch", f"/api/wallets/{wallet.pk}", {"opened_on": day_ok})
        assert good.status_code == 200
        assert good.json()["opened_on"] == day_ok

    elif case == "post_wallet_check_checked_on":
        wallet = make_wallet("Ví kiểm tra ngày", opened_on=earlier)
        bad = send(
            "post",
            f"/api/wallets/{wallet.pk}/checks",
            {"balance": "1500000", "checked_on": 0},
        )
        assert_422(bad, DATE_MESSAGE)
        assert not WalletCheck.objects.exists()
        good = send(
            "post",
            f"/api/wallets/{wallet.pk}/checks",
            {"balance": "1500000", "checked_on": day_ok},
        )
        assert good.status_code == 201
        assert good.json()["checked_on"] == day_ok

    elif case == "get_ledger_from":
        bad = send("get", "/api/ledger?from=0")
        assert_422(bad, DATE_MESSAGE)
        good = send("get", f"/api/ledger?from={day_ok}")
        assert good.status_code == 200

    elif case == "get_ledger_to":
        bad = send("get", "/api/ledger?to=0")
        assert_422(bad, DATE_MESSAGE)
        good = send("get", f"/api/ledger?to={day_ok}")
        assert good.status_code == 200

    elif case == "post_ledger_occurred_on":
        wallet = make_wallet("Ví chi tiêu", opened_on=earlier)
        cat = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
        base = {
            "flow": "expense",
            "wallet": str(wallet.pk),
            "category": str(cat.pk),
            "amount": "50000",
        }
        bad = send("post", "/api/ledger", {**base, "occurred_on": 0})
        assert_422(bad, DATE_MESSAGE)
        assert not LedgerEntry.objects.exists()
        good = send("post", "/api/ledger", {**base, "occurred_on": day_ok})
        assert good.status_code == 201
        assert good.json()["occurred_on"] == day_ok

    elif case == "patch_ledger_occurred_on":
        wallet = make_wallet("Ví sửa chi tiêu", opened_on=earlier)
        cat = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
        entry = book(wallet, cat, "50000", occurred_on=earlier)
        bad = send("patch", f"/api/ledger/{entry.pk}", {"occurred_on": 0})
        assert_422(bad, DATE_MESSAGE)
        entry.refresh_from_db()
        assert entry.occurred_on == earlier
        good = send("patch", f"/api/ledger/{entry.pk}", {"occurred_on": day_next})
        assert good.status_code == 200
        assert good.json()["occurred_on"] == day_next

    elif case == "put_budgets_month":
        vnd = str(currency_id("VND"))
        cat = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
        this_month = today.replace(day=1).isoformat()
        base = {
            "currency": vnd,
            "budgets": [{"category": str(cat.pk), "amount": "500000"}],
        }
        bad = send("put", "/api/budgets", {**base, "month": 0})
        assert_422(bad, DATE_MESSAGE)
        assert not Budget.objects.exists()
        good = send("put", "/api/budgets", {**base, "month": this_month})
        assert good.status_code == 200
        assert good.json()["month"] == this_month

    elif case == "post_recurring_first_on":
        wallet = make_wallet("Ví lặp", opened_on=earlier)
        cat = make_category("Tiền nhà", flow=CategoryFlow.EXPENSE)
        base = {
            "name": "Thuê nhà",
            "flow": "expense",
            "wallet": str(wallet.pk),
            "category": str(cat.pk),
            "amount": "100000",
        }
        bad = send("post", "/api/recurring", {**base, "first_on": 0})
        assert_422(bad, DATE_MESSAGE)
        assert not Recurring.objects.exists()
        good = send("post", "/api/recurring", {**base, "first_on": day_ok})
        assert good.status_code == 201
        assert good.json()["first_on"] == day_ok

    elif case == "post_recurring_last_on":
        wallet = make_wallet("Ví lặp kết thúc", opened_on=earlier)
        cat = make_category("Tiền nhà", flow=CategoryFlow.EXPENSE)
        base = {
            "name": "Thuê nhà",
            "flow": "expense",
            "wallet": str(wallet.pk),
            "category": str(cat.pk),
            "amount": "100000",
            "first_on": day_ok,
        }
        bad = send("post", "/api/recurring", {**base, "last_on": 0})
        assert_422(bad, DATE_MESSAGE)
        assert not Recurring.objects.exists()
        good = send("post", "/api/recurring", {**base, "last_on": "2027-06-10"})
        assert good.status_code == 201
        assert good.json()["last_on"] == "2027-06-10"

    elif case == "patch_recurring_first_on":
        wallet = make_wallet("Ví sửa lặp đầu", opened_on=earlier)
        cat = make_category("Tiền nhà", flow=CategoryFlow.EXPENSE)
        repeat = finance_services.create_recurring(
            mode=PrivacyMode.PUBLIC,
            now=FIN_NOW,
            name="Thuê nhà",
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="100000",
            unit=RepeatUnit.MONTH,
            every=1,
            first_on=earlier,
        )
        bad = send("patch", f"/api/recurring/{repeat.pk}", {"first_on": 0})
        assert_422(bad, DATE_MESSAGE)
        repeat.refresh_from_db()
        assert repeat.first_on == earlier
        good = send("patch", f"/api/recurring/{repeat.pk}", {"first_on": day_ok})
        assert good.status_code == 200
        assert good.json()["first_on"] == day_ok

    elif case == "patch_recurring_last_on":
        wallet = make_wallet("Ví sửa lặp cuối", opened_on=earlier)
        cat = make_category("Tiền nhà", flow=CategoryFlow.EXPENSE)
        repeat = finance_services.create_recurring(
            mode=PrivacyMode.PUBLIC,
            now=FIN_NOW,
            name="Thuê nhà",
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="100000",
            unit=RepeatUnit.MONTH,
            every=1,
            first_on=earlier,
        )
        bad = send("patch", f"/api/recurring/{repeat.pk}", {"last_on": 0})
        assert_422(bad, DATE_MESSAGE)
        repeat.refresh_from_db()
        assert repeat.last_on is None
        good = send("patch", f"/api/recurring/{repeat.pk}", {"last_on": "2027-06-10"})
        assert good.status_code == 200
        assert good.json()["last_on"] == "2027-06-10"

    elif case == "post_recurring_turn_due_on":
        wallet = make_wallet("Ví lần lặp", opened_on=earlier)
        cat = make_category("Tiền nhà", flow=CategoryFlow.EXPENSE)
        repeat = finance_services.create_recurring(
            mode=PrivacyMode.PUBLIC,
            now=vault_services.clock.now(),
            name="Thuê nhà",
            flow=LedgerFlow.EXPENSE,
            wallet_id=wallet.pk,
            category_id=cat.pk,
            amount="100000",
            unit=RepeatUnit.MONTH,
            every=1,
            first_on=today,
        )
        review = client.get("/api/ledger/review").json()
        turn_row = next(r for r in review["repeats"] if r["recurring_id"] == str(repeat.pk))
        state = turn_row["state"]
        bad = send(
            "post", f"/api/recurring/{repeat.pk}/turns/0", {"action": "skip", "state": state}
        )
        assert_422(bad, DATE_MESSAGE)
        assert not RecurringTurn.objects.exists()
        good = send(
            "post",
            f"/api/recurring/{repeat.pk}/turns/{today.isoformat()}",
            {"action": "skip", "state": state},
        )
        assert good.status_code == 200
        assert good.json()["due_on"] == today.isoformat()

    elif case == "post_bank_mail_occurred_on":
        bank = make_wallet("MB Bank", opened_on=earlier, mail_tails="4321")
        cat = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
        finance_services.take_mails(
            [
                RawMail(
                    "datetestmail1",
                    datetime(2026, 12, 10, 2, 0, tzinfo=UTC),
                    mb_card_mail(payee="SHOP DATE TEST", amount="-45,000 VND"),
                )
            ],
            mailbox="a" * 64,
            now=vault_services.clock.now(),
        )
        mail = BankMail.objects.get(message_id="datetestmail1")
        waiting = client.get("/api/bank-mail").json()["waiting"]
        state = next(r["state"] for r in waiting if r["id"] == str(mail.pk))
        base = {
            "action": "record",
            "state": state,
            "flow": "expense",
            "wallet": str(bank.pk),
            "category": str(cat.pk),
            "amount": "45000",
        }
        bad = send("post", f"/api/bank-mail/{mail.pk}", {**base, "occurred_on": 0})
        assert_422(bad, DATE_MESSAGE)
        mail.refresh_from_db()
        assert mail.state == MailState.WAITING
        assert not LedgerEntry.objects.exists()
        good = send("post", f"/api/bank-mail/{mail.pk}", {**base, "occurred_on": day_ok})
        assert good.status_code == 200
        assert good.json()["entry"]["occurred_on"] == day_ok

    elif case == "get_feed_items_since":
        bad = send("get", "/api/feed/items?since=0")
        assert_422(bad, DATE_MESSAGE)
        good = send("get", f"/api/feed/items?since={day_ok}")
        assert good.status_code == 200

    elif case == "post_feed_article_published_at":
        base = {
            "names": [{"text": "Bài thử ngày", "language": "vi"}],
            "url": ARTICLE_URL,
        }
        bad = send("post", "/api/feed/articles", {**base, "published_at": 0})
        assert_422(bad, DATETIME_MESSAGE)
        assert not Article.objects.exists()
        good = send("post", "/api/feed/articles", {**base, "published_at": "2026-12-15T08:30"})
        assert good.status_code == 201
        # Naive datetime is read as Vietnam time (+07:00), so 08:30 VN == 01:30 UTC.
        assert Article.objects.get().published_at == datetime(2026, 12, 15, 1, 30, tzinfo=UTC)

    elif case == "patch_feed_article_published_at":
        saved = make_article()
        bad = send("patch", f"/api/feed/articles/{saved.pk}", {"published_at": 0})
        assert_422(bad, DATETIME_MESSAGE)
        saved.refresh_from_db()
        assert saved.published_at is None
        good = send("patch", f"/api/feed/articles/{saved.pk}", {"published_at": "2026-12-15"})
        assert good.status_code == 200
        # Day alone is midnight Vietnam time (+07:00), i.e. 2026-12-14T17:00:00Z.
        saved.refresh_from_db()
        assert saved.published_at == datetime(2026, 12, 14, 17, 0, tzinfo=UTC)

    else:
        raise AssertionError(f"Unhandled case: {case}")
