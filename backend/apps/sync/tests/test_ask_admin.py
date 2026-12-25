"""The lost bundle button is a confirmed admin action, the same with and without the PIN."""

from __future__ import annotations

import pytest
from django.test import Client

from apps.sync import services
from apps.sync.models import GiveUp, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db

PAGE = "/admin/sync/machine/"
ASK = f"{PAGE}ask-resend/"
BUTTON = "Gói 3 đã mất hẳn: nhờ máy kia gửi lại"
FORM = {"machine": "laptop", "sequence": "3"}


@pytest.fixture(params=["without the PIN", "with the PIN"])
def client_with_problem(request: pytest.FixtureRequest, keys: FakeKeys) -> Client:
    services.set_machine_name("desktop")
    SyncProblem.objects.create(machine="laptop", kind=ProblemKind.GAP, sequence=3, seen_at=NOW)
    client = make_owner_client()
    if request.param == "with the PIN":
        unlock(client)
    return client


@pytest.mark.parametrize("kind", list(ProblemKind))
def test_button_is_only_on_askable_peer_lines(
    client_with_problem: Client, kind: ProblemKind
) -> None:
    SyncProblem.objects.filter(machine="laptop").update(kind=kind)
    SyncProblem.objects.create(machine="desktop", kind=ProblemKind.GAP, sequence=3, seen_at=NOW)
    body = client_with_problem.get(PAGE).content.decode()
    expected = kind in {
        ProblemKind.GAP,
        ProblemKind.UNREADABLE,
        ProblemKind.UNKNOWN_FORMAT,
        ProblemKind.CANNOT_APPLY,
    }
    assert body.count(BUTTON) == int(expected)


def test_asking_requires_confirmation(client_with_problem: Client) -> None:
    client = client_with_problem
    assert client.get(ASK).status_code == 405
    response = client.post(ASK, FORM)
    assert response.status_code == 200
    assert "Bỏ qua các số gói" in response.content.decode()
    assert not GiveUp.objects.exists()
    assert client.post(ASK, {**FORM, "confirmed": "1"}).status_code == 302
    ask = GiveUp.objects.get()
    assert (ask.machine, ask.from_sequence, ask.asked_in) == ("laptop", 3, None)


def test_confirming_a_stale_number_shows_a_fixed_error(client_with_problem: Client) -> None:
    client = client_with_problem
    assert client.post(ASK, FORM).status_code == 200
    SyncProblem.objects.filter(machine="laptop").update(sequence=4)

    response = client.post(ASK, {**FORM, "confirmed": "1"}, follow=True)
    assert response.status_code == 200
    assert services.AskRefused.public_message in response.content.decode()
    assert not GiveUp.objects.exists()


def test_status_shows_the_pending_ask_declaration_and_given_up_count(
    client_with_problem: Client,
) -> None:
    client = client_with_problem
    services.ask_resend(machine="laptop", sequence=3, now=NOW)
    SyncProblem.objects.filter(machine="laptop").update(sequence=6)
    GiveUp.objects.create(machine="desktop", from_sequence=2, asked_at=NOW)
    ReceivedBundle.objects.create(
        machine="laptop", sequence=2, received_at=NOW, given_up_at=NOW, applied_at=NOW
    )
    ReceivedBundle.objects.create(machine="laptop", sequence=1, received_at=NOW, applied_at=NOW)
    page = client.get(PAGE).content.decode()
    assert "Gói 6 đã mất hẳn: nhờ máy kia gửi lại" in page
    assert "sẽ nhờ laptop gửi lại từ gói 3 ở lần đồng bộ tới" in page
    assert "đã nhờ laptop gửi lại từ gói 3" not in page
    assert "Máy kia nhờ gửi lại từ gói 2" in page
    assert "đã nhận 1 gói, 0 gói chờ áp dụng, 1 gói đã bỏ qua" in page

    # Once the request has left in a bundle, the line switches to "đã nhờ ...".
    GiveUp.objects.filter(machine="laptop", before_sequence__isnull=True).update(asked_in=1)
    sent_page = client.get(PAGE).content.decode()
    assert "đã nhờ laptop gửi lại từ gói 3; chờ laptop đồng bộ" in sent_page
    assert "sẽ nhờ laptop gửi lại" not in sent_page
