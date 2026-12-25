"""Admin pages for `WorkRun`: edit, delete, redirect, stale token, privacy
(docs/modules/vault.md → Reading and watching runs)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from django.test import Client

from apps.fiction.tests.factories import T0, make_fiction
from apps.film.tests.factories import make_film
from apps.vault import services
from apps.vault.admin_kit import STALE_DELETE_MESSAGE, STALE_FORM_MESSAGE
from apps.vault.models import (
    OPEN_RUN_HAS_END_MESSAGE,
    SECOND_OPEN_RUN_MESSAGE,
    RunStatus,
    SyncChange,
    WorkRun,
)
from apps.vault.services import InvalidRun, InvalidRunDate, RunData, RunDatesReversed
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, change_token, delete_token, make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
pytestmark = pytest.mark.django_db


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _run_change_url(run: WorkRun) -> str:
    return f"/admin/vault/workrun/{run.pk}/change/"


def test_editing_only_note_on_run_with_month_date_saves(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="05/2019", note="Ghi chú cũ"),
    )
    url = _run_change_url(run)
    page = admin_client.get(url)
    assert page.status_code == 200
    assert page.context["adminform"].form["started_on"].value() == "05/2019"

    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.DONE,
            "started_on": "05/2019",
            "ended_on": "",
            "note": "Ghi chú mới",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == f"/admin/fiction/fiction/{story.pk}/change/"
    run.refresh_from_db()
    assert (run.started_on, run.ended_on, run.note) == ("2019-05", "", "Ghi chú mới")


def test_save_and_continue_stays_on_run_page(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    film = make_film("Phim B")
    run = services.add_run(
        film.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, ended_on="2024"),
    )
    url = _run_change_url(run)
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.DONE,
            "started_on": "",
            "ended_on": "2024",
            "note": "Xem cùng bạn",
            "_continue": "Lưu và tiếp tục sửa",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == url
    run.refresh_from_db()
    assert run.note == "Xem cùng bạn"


def test_fix_and_delete_redirect_back_to_work_change_page(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(services, "clock", FakeClock(dec))
    film = make_film("Phim B")
    run = services.add_run(
        film.pk,
        mode=PRIVATE,
        now=dec,
        run=RunData(RunStatus.IN_PROGRESS, started_on="12/12/2026"),
    )
    url = _run_change_url(run)
    saved = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.DONE,
            "started_on": "12/12/2026",
            "ended_on": "20/12/2026",
            "note": "",
        },
    )
    assert saved.status_code == 302
    assert saved["Location"] == f"/admin/film/film/{film.pk}/change/"

    deleted = admin_client.post(
        f"/admin/vault/workrun/{run.pk}/delete/",
        {**delete_token(admin_client, f"/admin/vault/workrun/{run.pk}/delete/"), "post": "yes"},
    )
    assert deleted.status_code == 302
    assert deleted["Location"] == f"/admin/film/film/{film.pk}/change/"
    assert not WorkRun.objects.filter(pk=run.pk).exists()


def test_save_and_delete_with_changelist_filters_still_return_to_work_page(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(services, "clock", FakeClock(dec))
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk, mode=PRIVATE, now=dec, run=RunData(RunStatus.DONE, ended_on="2024")
    )
    filters = "_changelist_filters=status__exact%3Ddone"
    change_url = f"/admin/vault/workrun/{run.pk}/change/?{filters}"
    saved = admin_client.post(
        change_url,
        {
            **change_token(admin_client, change_url),
            "status": RunStatus.DONE,
            "started_on": "",
            "ended_on": "2024",
            "note": "Đã sửa từ danh sách lọc",
        },
    )
    assert saved.status_code == 302
    assert saved["Location"] == f"/admin/fiction/fiction/{story.pk}/change/"

    delete_url = f"/admin/vault/workrun/{run.pk}/delete/?{filters}"
    deleted = admin_client.post(
        delete_url, {**delete_token(admin_client, delete_url), "post": "yes"}
    )
    assert deleted.status_code == 302
    assert deleted["Location"] == f"/admin/fiction/fiction/{story.pk}/change/"
    assert not WorkRun.objects.filter(pk=run.pk).exists()


def test_empty_status_on_run_page_uses_spec_message(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2024")
    )
    url = _run_change_url(run)
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": "",
            "started_on": "",
            "ended_on": "2024",
            "note": "",
        },
    )
    assert response.status_code == 200
    assert response.context["adminform"].form.errors["status"] == [InvalidRun.public_message]
    run.refresh_from_db()
    assert run.status == RunStatus.DONE


def test_run_page_shows_escaped_work_link_and_module_status_labels(admin_client: Client) -> None:
    story = make_fiction("<b>Truyện</b> & A")
    film = make_film("Phim B")
    story_run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2024")
    )
    film_run = services.add_run(
        film.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2024")
    )

    story_page = admin_client.get(_run_change_url(story_run))
    story_html = story_page.content.decode()
    assert "<title>Personal Vault</title>" in story_html
    assert "<b>Truyện</b> & A" not in story_html
    assert (
        f'<a href="/admin/fiction/fiction/{story.pk}/change/">&lt;b&gt;Truyện&lt;/b&gt; &amp; A</a>'
        in story_html
    )
    story_choices = list(story_page.context["adminform"].form.fields["status"].choices)
    assert story_choices == [
        ("", "---------"),
        (RunStatus.IN_PROGRESS, "Đang đọc"),
        (RunStatus.DONE, "Đã đọc"),
        (RunStatus.DROPPED, "Bỏ dở"),
    ]

    film_page = admin_client.get(_run_change_url(film_run))
    film_html = film_page.content.decode()
    assert "<title>Personal Vault</title>" in film_html
    assert f'<a href="/admin/film/film/{film.pk}/change/">Phim B</a>' in film_html
    film_choices = list(film_page.context["adminform"].form.fields["status"].choices)
    assert film_choices == [
        ("", "---------"),
        (RunStatus.IN_PROGRESS, "Đang xem"),
        (RunStatus.DONE, "Đã xem"),
        (RunStatus.DROPPED, "Bỏ dở"),
    ]

    # The list of all runs keeps the generic labels.
    listing = admin_client.get("/admin/vault/workrun/").content.decode()
    assert "Đã đọc/xem" in listing


def test_open_run_with_end_still_filled_is_refused_never_emptied(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="05/2019", ended_on="05/2020"),
    )
    url = _run_change_url(run)
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.IN_PROGRESS,
            "started_on": "05/2019",
            "ended_on": "05/2020",
            "note": "Thử đổi",
        },
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert OPEN_RUN_HAS_END_MESSAGE in form.errors["ended_on"]
    assert "started_on" not in form.errors  # owner-formatted 05/2019 is not flagged
    assert form["ended_on"].value() == "05/2020"
    assert form["note"].value() == "Thử đổi"
    run.refresh_from_db()
    assert (run.status, run.ended_on, run.note) == (RunStatus.DONE, "2020-05", "")


def test_second_open_run_is_refused_including_for_nsfw_work(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.IN_PROGRESS, started_on="2026")
    )
    finished = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, started_on="2020")
    )
    url = _run_change_url(finished)
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.IN_PROGRESS,
            "started_on": "2020",
            "ended_on": "",
            "note": "",
        },
    )
    assert response.status_code == 200
    assert SECOND_OPEN_RUN_MESSAGE in response.context["adminform"].form.errors["status"]
    finished.refresh_from_db()
    assert finished.status == RunStatus.DONE


def test_bad_and_reversed_dates_are_refused_on_run_page(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, started_on="05/2019")
    )
    url = _run_change_url(run)

    bad_date = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.DONE,
            "started_on": "05/2019",
            "ended_on": "2027",
            "note": "",
        },
    )
    assert bad_date.status_code == 200
    assert InvalidRunDate.public_message in bad_date.context["adminform"].form.errors["ended_on"]
    assert "started_on" not in bad_date.context["adminform"].form.errors

    reversed_dates = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "status": RunStatus.DONE,
            "started_on": "2021",
            "ended_on": "2020",
            "note": "",
        },
    )
    assert reversed_dates.status_code == 200
    assert (
        RunDatesReversed.public_message
        in reversed_dates.context["adminform"].form.errors["ended_on"]
    )


def test_stale_run_page_is_refused(admin_client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "clock", FakeClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020")
    )
    url = _run_change_url(run)
    token = change_token(admin_client, url)
    # Another tab changes the work (or run), bumping the entry's rev.
    services.update_run(run.pk, mode=PRIVATE, now=T0, changes={"note": "Từ tab khác"})
    before = SyncChange.objects.count()

    response = admin_client.post(
        url,
        {
            **token,
            "status": RunStatus.DONE,
            "started_on": "",
            "ended_on": "2020",
            "note": "Ghi chú tab cũ",
        },
    )
    assert response.status_code == 200
    assert STALE_FORM_MESSAGE in response.context["adminform"].form.non_field_errors()
    assert "Ghi chú tab cũ" in response.content.decode()
    assert SyncChange.objects.count() == before
    run.refresh_from_db()
    assert run.note == "Từ tab khác"


def test_run_list_offers_no_bulk_delete(admin_client: Client) -> None:
    story = make_fiction("Truyện A")
    run = services.add_run(
        story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020")
    )
    listing = admin_client.get("/admin/vault/workrun/").content.decode()
    assert "delete_selected" not in listing

    response = admin_client.post(
        "/admin/vault/workrun/",
        {"action": "delete_selected", "_selected_action": [str(run.pk)], "post": "yes"},
    )
    assert response.status_code in (200, 302)
    assert WorkRun.objects.filter(pk=run.pk).exists()


def test_run_delete_confirmation_shows_escaped_line_and_refuses_stale_or_missing_token(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(services, "clock", FakeClock(dec))
    long_note = "<script>x</script> " + ("a" * 110)
    story = make_fiction("<b>Truyện A</b>")
    run = services.add_run(
        story.pk,
        mode=PRIVATE,
        now=dec,
        run=RunData(RunStatus.DONE, started_on="2019", ended_on="05/2020", note=long_note),
    )
    delete_url = f"/admin/vault/workrun/{run.pk}/delete/"
    change_url = _run_change_url(run)

    confirm_page = admin_client.get(delete_url)
    assert confirm_page.status_code == 200
    html = confirm_page.content.decode()
    assert "Xóa hẳn lần đọc/xem này? Mục này không vào Thùng rác." in html
    assert "<b>Truyện A</b>" not in html
    assert "<script>x</script>" not in html
    assert "&lt;b&gt;Truyện A&lt;/b&gt;" in html
    assert f"2019 → 05/2020 · Đã đọc · &lt;script&gt;x&lt;/script&gt; {'a' * 110}" in html
    assert "Lần 1:" not in html
    old_token = delete_token(admin_client, delete_url)

    # POST without token deletes nothing and redirects to the run's change page.
    before = SyncChange.objects.count()
    missing_tok = admin_client.post(delete_url, {"post": "yes"})
    assert missing_tok.status_code == 302
    assert missing_tok["Location"] == change_url
    assert WorkRun.objects.filter(pk=run.pk).exists()
    assert SyncChange.objects.count() == before
    assert STALE_DELETE_MESSAGE in admin_client.get(change_url).content.decode()

    # Sync / another tab changes the run after the delete page was opened.
    services.update_run(run.pk, mode=PRIVATE, now=dec, changes={"note": "Ghi chú mới từ đồng bộ"})
    before_stale = SyncChange.objects.count()
    stale_res = admin_client.post(delete_url, {**old_token, "post": "yes"})
    assert stale_res.status_code == 302
    assert stale_res["Location"] == change_url
    assert WorkRun.objects.filter(pk=run.pk).exists()
    assert SyncChange.objects.count() == before_stale
    reopened = admin_client.get(change_url).content.decode()
    assert STALE_DELETE_MESSAGE in reopened
    assert "Ghi chú mới từ đồng bộ" in reopened

    # Deleting again from a fresh confirmation page succeeds.
    fresh_res = admin_client.post(
        delete_url, {**delete_token(admin_client, delete_url), "post": "yes"}
    )
    assert fresh_res.status_code == 302
    assert fresh_res["Location"] == f"/admin/fiction/fiction/{story.pk}/change/"
    assert not WorkRun.objects.filter(pk=run.pk).exists()


def test_run_admin_has_no_add_page_and_lists_readable_dates_with_filter(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện A")
    services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, started_on="05/2019", ended_on="12/05/2020"),
    )
    services.add_run(
        story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.IN_PROGRESS, started_on="2026"),
    )
    assert admin_client.get("/admin/vault/workrun/add/").status_code == 403
    page = admin_client.get("/admin/vault/workrun/").content.decode()
    assert "Truyện A" in page
    assert "05/2019" in page
    assert "12/05/2020" in page
    assert "2019-05" not in page
    filtered = admin_client.get("/admin/vault/workrun/?status__exact=in_progress").content.decode()
    assert "2026" in filtered
    assert "12/05/2020" not in filtered


def test_without_pin_nsfw_work_run_is_hidden_and_answers_like_missing() -> None:
    public_story = make_fiction("Truyện thường")
    nsfw_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    services.add_run(
        public_story.pk, mode=PRIVATE, now=T0, run=RunData(RunStatus.DONE, ended_on="2020")
    )
    hidden_run = services.add_run(
        nsfw_story.pk,
        mode=PRIVATE,
        now=T0,
        run=RunData(RunStatus.DONE, ended_on="2021", note="Ghi chú CANARY-PRIVATE"),
    )

    client = make_owner_client()  # without PIN
    listing = client.get("/admin/vault/workrun/").content.decode()
    assert "Truyện thường" in listing
    assert "CANARY-PRIVATE" not in listing
    assert str(hidden_run.pk) not in listing

    def strip_csrf(html: str) -> str:
        return re.sub(r'(name="csrfmiddlewaretoken" value=)"\w+"', r"\1", html)

    missing = uuid4()
    for suffix in ("change", "delete", "history"):
        expected = client.get(f"/admin/vault/workrun/{missing}/{suffix}/")
        expected_after = strip_csrf(client.get("/admin/").content.decode())
        actual = client.get(f"/admin/vault/workrun/{hidden_run.pk}/{suffix}/")
        actual_after = strip_csrf(client.get("/admin/").content.decode())
        assert actual.status_code == expected.status_code
        assert actual.headers.get("Location") == expected.headers.get("Location")
        assert actual_after.replace(str(hidden_run.pk), str(missing)) == expected_after
        assert "CANARY-PRIVATE" not in actual_after

    for suffix, payload in (
        ("delete", {"post": "yes"}),
        (
            "change",
            {"status": RunStatus.DROPPED, "started_on": "", "ended_on": "2020", "note": "Thử sửa"},
        ),
    ):
        expected_post = client.post(f"/admin/vault/workrun/{missing}/{suffix}/", payload)
        client.get("/admin/")
        actual_post = client.post(f"/admin/vault/workrun/{hidden_run.pk}/{suffix}/", payload)
        client.get("/admin/")
        assert actual_post.status_code == expected_post.status_code
        assert actual_post.headers.get("Location") == expected_post.headers.get("Location")

    hidden_run.refresh_from_db()
    assert (hidden_run.status, hidden_run.ended_on, hidden_run.note) == (
        RunStatus.DONE,
        "2021",
        "Ghi chú CANARY-PRIVATE",
    )
