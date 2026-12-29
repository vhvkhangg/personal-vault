"""Admin pages, walk-through 6, file downloads, session binding and privacy for AI summaries
(docs/modules/work-parts.md → Summaries with an AI)."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode
from uuid import UUID

import pytest
from django.contrib.staticfiles import finders
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.fiction import services as fiction_services
from apps.fiction.models import Chapter
from apps.fiction.tests.factories import make_fiction
from apps.film import services as film_services
from apps.film.tests.factories import make_film
from apps.people.models import CreditRole
from apps.people.services import add_credit
from apps.people.tests.factories import make_person
from apps.portability.selectors import CrossSiteExportRefused
from apps.vault import services as vault_services
from apps.vault.admin_kit import PAGE_CLOSED_MESSAGE
from apps.vault.models import WorkArc
from apps.vault.services import clock
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE
SESSION_KEY = "portability_summaries"
IMPORT_SESSION_KEY = "portability_import"
GONE = "Hết thời gian chờ (30 phút) hoặc file đã được nhập. Tải file lên lại."


def _url(entry_id: UUID, suffix: str = "") -> str:
    return f"/admin/summaries/{entry_id}/{suffix}"


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def test_change_pages_show_link_after_arcs_and_add_pages_hide_it(owner: Client) -> None:
    story = make_fiction("Truyện có link")
    film = make_film("Phim có link")

    story_html = owner.get(f"/admin/fiction/fiction/{story.pk}/change/").content.decode()
    assert f'href="{_url(story.pk)}">Tóm tắt bằng AI</a>' in story_html
    assert story_html.index("field-arcs") < story_html.index("field-ai_summaries")
    assert story_html.index("field-ai_summaries") < story_html.index("field-chapters")

    film_html = owner.get(f"/admin/film/film/{film.pk}/change/").content.decode()
    assert f'href="{_url(film.pk)}">Tóm tắt bằng AI</a>' in film_html
    assert film_html.index("field-arcs") < film_html.index("field-ai_summaries")
    assert film_html.index("field-ai_summaries") < film_html.index("field-episodes")

    for add_url in ("/admin/fiction/fiction/add/", "/admin/film/film/add/"):
        assert "Tóm tắt bằng AI" not in owner.get(add_url).content.decode()


def test_copy_button_carries_copied_and_failed_labels(owner: Client) -> None:
    story = make_fiction("Truyện chép", chapter_count=5)

    html = owner.get(_url(story.pk)).content.decode()

    assert (
        '<button type="button" data-copy-target="id_prompt_text" '
        'data-copied-label="Đã chép" '
        'data-copy-failed-label="Bấm Ctrl+C để chép">Chép</button>'
    ) in html


def test_walkthrough_6_end_to_end(owner: Client, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    story = make_fiction("Kiếm Mộng Giang Hồ", chapter_count=40)
    fiction_services.add_chapter(
        story.pk, mode=PRIVATE, number=Decimal("2"), summary="Tóm tắt cũ chương 2."
    )

    # First open: "Từng chương", chapters 1 to 20
    page = owner.get(_url(story.pk))
    assert page.status_code == 200
    assert "no-store" in page["Cache-Control"]
    html = page.content.decode()
    assert "<title>Tóm tắt bằng AI" in html
    assert "Kiếm Mộng Giang Hồ" not in html.split("</title>")[0]
    assert 'value="Chương 1"' in html
    assert 'value="Chương 20"' in html
    assert "### Chương 1\n" in html
    assert "### Chương 20" in html
    assert "Chép" in html
    assert "vault/copy.js" in html
    assert finders.find("vault/copy.js") is not None

    # Paste answer for 1..20 + 1 stage -> preview shows Mới and Thay
    first_answer = "\n".join(
        [
            "# Kiếm Mộng Giang Hồ",
            "## Giai đoạn",
            "### Đại hội tông môn (chương 1 - 20)",
            "Thi đấu lớn.",
            "## Từng chương",
            *[f"### Chương {n}\nTóm tắt mới {n}." for n in range(1, 21)],
        ]
    )
    preview_res = owner.post(
        _url(story.pk),
        {"action": "preview", "pv_mode": "PRIVATE", "pasted": first_answer},
    )
    phtml = preview_res.content.decode()
    assert "20 mới · 1 thay · 0 giống." in phtml
    assert "Giai đoạn “Đại hội tông môn”" in phtml
    assert "Tóm tắt cũ chương 2." in phtml
    assert "Tóm tắt mới 2." in phtml

    preview = preview_res.context["preview"]
    confirm_res = owner.post(
        _url(story.pk),
        {
            "action": "import",
            "pv_mode": "PRIVATE",
            "fingerprint": preview.fingerprint,
            "chosen": [r.key for r in preview.rows],
        },
    )
    chtml = confirm_res.content.decode()
    assert "Đã nhập 21 mục." in chtml
    # Page immediately advances to chapters 21 to 40!
    assert 'value="Chương 21"' in chtml
    assert 'value="Chương 40"' in chtml
    assert "### Chương 21\n" in chtml
    assert "### Chương 40" in chtml

    # Second go: chapters 21..40
    second_answer = "\n".join(
        ["# Kiếm Mộng Giang Hồ", "## Từng chương"]
        + [f"### Chương {n}\nTóm tắt mới {n}." for n in range(21, 41)]
    )
    p2 = owner.post(
        _url(story.pk),
        {"action": "preview", "pv_mode": "PRIVATE", "pasted": second_answer},
    )
    c2 = owner.post(
        _url(story.pk),
        {
            "action": "import",
            "pv_mode": "PRIVATE",
            "fingerprint": p2.context["preview"].fingerprint,
            "chosen": [r.key for r in p2.context["preview"].rows],
        },
    )
    c2_html = c2.content.decode()
    assert "Đã nhập 20 mục." in c2_html
    # All 40 chapters done -> "Cả truyện" chosen first with all 40 chapter summaries above #!
    assert "Chương 1: Tóm tắt mới 1." in c2_html
    assert "Chương 40: Tóm tắt mới 40." in c2_html
    assert "## Tóm tắt toàn bộ" in c2_html
    assert "## Từng chương" not in c2_html

    # Final whole import
    whole_answer = (
        "# Kiếm Mộng Giang Hồ\n"
        "## Tóm tắt toàn bộ\n"
        "Cả bộ truyện.\n"
        "## Ý tưởng để học\n"
        "### Thế giới\n"
        "Giang hồ rộng lớn.\n"
    )
    p3 = owner.post(
        _url(story.pk),
        {"action": "preview", "pv_mode": "PRIVATE", "pasted": whole_answer},
    )
    c3 = owner.post(
        _url(story.pk),
        {
            "action": "import",
            "pv_mode": "PRIVATE",
            "fingerprint": p3.context["preview"].fingerprint,
            "chosen": [r.key for r in p3.context["preview"].rows],
        },
    )
    assert "Đã nhập 2 mục." in c3.content.decode()
    story.refresh_from_db()
    assert story.summary == "Cả bộ truyện."
    assert story.ideas == "### Thế giới\nGiang hồ rộng lớn."
    assert WorkArc.objects.filter(entry=story, name="Đại hội tông môn").exists()
    assert Chapter.objects.filter(story=story).count() == 40
    assert "Kiếm Mộng Giang Hồ" not in caplog.text
    assert "Tóm tắt mới" not in caplog.text


def test_update_prompt_post_keeps_typed_values_and_downloads_work(owner: Client) -> None:
    story = make_fiction("Truyện tải", chapter_count=30)

    # Update range to 5..10
    updated = owner.post(
        _url(story.pk),
        {
            "action": "prompt",
            "pv_mode": "PRIVATE",
            "scope": "parts",
            "from_place": "5",
            "to_place": "10",
        },
    )
    html = updated.content.decode()
    assert 'value="5"' in html
    assert 'value="10"' in html
    assert "### Chương 5\n" in html
    assert "### Chương 10" in html
    assert "### Chương 11" not in html

    # Invalid range keeps what was typed
    bad = owner.post(
        _url(story.pk),
        {
            "action": "prompt",
            "pv_mode": "PRIVATE",
            "scope": "parts",
            "from_place": "20",
            "to_place": "5",
        },
    )
    bhtml = bad.content.decode()
    assert 'value="20"' in bhtml
    assert 'value="5"' in bhtml
    assert "chỗ đầu không sau chỗ cuối" in bhtml

    # Download tom-tat.md via POST and GET, and export via GET
    # First seed a waiting preview, then POST an invalid range to /text/:
    # all three forms must explicitly post to the page address (not /text/).
    owner.post(
        _url(story.pk),
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "pasted": "# Truyện tải\n## Tóm tắt toàn bộ\nOk",
        },
    )
    bad_dl = owner.post(
        _url(story.pk, "text/"),
        {"pv_mode": "PRIVATE", "scope": "parts", "from_place": "20", "to_place": "5"},
    )
    assert bad_dl.status_code == 200
    bad_dl_html = bad_dl.content.decode()
    assert bad_dl_html.count(f'<form method="post" action="{_url(story.pk)}"') == 3
    assert f'formaction="{_url(story.pk, "text/")}"' in bad_dl_html

    dl_post = owner.post(
        _url(story.pk, "text/"),
        {"pv_mode": "PRIVATE", "scope": "parts", "from_place": "5", "to_place": "7"},
    )
    assert dl_post.status_code == 200
    assert dl_post["Content-Type"] == "text/markdown; charset=utf-8"
    assert dl_post["Content-Disposition"] == 'attachment; filename="tom-tat.md"'
    assert "no-store" in dl_post["Cache-Control"]
    assert "### Chương 5\n### Chương 6\n### Chương 7" in dl_post.content.decode()

    dl_get = owner.get(_url(story.pk, "text/"))
    assert dl_get.status_code == 200
    assert dl_get["Content-Disposition"] == 'attachment; filename="tom-tat.md"'

    exp = owner.get(_url(story.pk, "export/"))
    assert exp.status_code == 200
    assert exp["Content-Type"] == "text/markdown; charset=utf-8"
    assert "Truyện tải" not in exp["Content-Disposition"]
    assert "no-store" in exp["Cache-Control"]
    assert "# Truyện tải" in exp.content.decode()

    # Cross-site requests refused on both file endpoints
    for suffix in ("text/", "export/"):
        for site in ("cross-site", "same-site"):
            refused = owner.get(_url(story.pk, suffix), headers={"Sec-Fetch-Site": site})
            assert refused.status_code == 400
            assert CrossSiteExportRefused.public_message in refused.content.decode()


def test_paste_file_errors_keep_pasted_text_and_escape_html(owner: Client) -> None:
    story = make_fiction("Truyện nhập")
    url = _url(story.pk)

    # Neither paste nor file
    res = owner.post(url, {"action": "preview", "pv_mode": "PRIVATE", "pasted": "   "})
    assert "Dán câu trả lời của AI hoặc chọn một file .md." in res.content.decode()

    # Both paste and file -> keeps pasted text
    res = owner.post(
        url,
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "pasted": "chữ đã dán",
            "file": SimpleUploadedFile(
                "a.md", b"## T\xc3\xb3m t\xe1\xba\xaft to\xc3\xa0n b\xe1\xbb\x99\nOk"
            ),
        },
    )
    html = res.content.decode()
    assert "Chỉ dán chữ hoặc chọn file, không làm cả hai." in html
    assert "chữ đã dán" in html

    # Wrong extension & multiple files
    res = owner.post(
        url,
        {"action": "preview", "pv_mode": "PRIVATE", "file": SimpleUploadedFile("a.txt", b"x")},
    )
    assert "Chỉ nhận một file .md." in res.content.decode()
    res = owner.post(
        url,
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "file": [SimpleUploadedFile("a.md", b"x"), SimpleUploadedFile("b.md", b"y")],
        },
    )
    assert "Chỉ nhận một file .md." in res.content.decode()

    # Too large (> 2 MB) file and 3 MB paste (beyond Django's default 2.5 MB limit)
    big = b"a" * (2 * 1024 * 1024 + 1)
    res = owner.post(
        url,
        {"action": "preview", "pv_mode": "PRIVATE", "file": SimpleUploadedFile("big.md", big)},
    )
    assert "Bài quá lớn. Tối đa 2 MB mỗi lần." in res.content.decode()
    res = owner.post(
        url,
        urlencode({"action": "preview", "pv_mode": "PRIVATE", "pasted": "a" * (3 * 1024 * 1024)}),
        content_type="application/x-www-form-urlencoded",
    )
    assert res.status_code == 200
    assert "Bài quá lớn. Tối đa 2 MB mỗi lần." in res.content.decode()

    # Not UTF-8
    res = owner.post(
        url,
        {"action": "preview", "pv_mode": "PRIVATE", "file": SimpleUploadedFile("bad.md", b"\xff")},
    )
    assert "File không phải UTF-8. Lưu lại file bằng UTF-8 rồi tải lên lại." in res.content.decode()

    # Parse error keeps pasted text in its box
    bad_paste = "# Truyện nhập\n## Mục sai\nNội dung giữ lại."
    res = owner.post(url, {"action": "preview", "pv_mode": "PRIVATE", "pasted": bad_paste})
    html = res.content.decode()
    assert "Dòng 2: không có mục “Mục sai”." in html
    assert "Nội dung giữ lại." in html

    # Valid .md file upload with <script> is escaped in preview, then cancelled
    xss = "# Truyện nhập\n## Tóm tắt toàn bộ\n<script>alert(1)</script>".encode()
    res = owner.post(
        url,
        {"action": "preview", "pv_mode": "PRIVATE", "file": SimpleUploadedFile("ans.md", xss)},
    )
    html = res.content.decode()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

    cancelled = owner.post(url, {"action": "cancel", "pv_mode": "PRIVATE"})
    assert "Đã hủy, chưa ghi gì." in cancelled.content.decode()
    assert SESSION_KEY not in owner.session

    # Confirming when waiting text is gone or expired
    gone = owner.post(
        url, {"action": "import", "pv_mode": "PRIVATE", "fingerprint": "x", "chosen": ["summary"]}
    )
    assert GONE in gone.content.decode()

    owner.post(
        url,
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "pasted": "# Truyện nhập\n## Tóm tắt toàn bộ\nOk",
        },
    )
    session = owner.session
    session[SESSION_KEY]["at"] = (clock.now() - timedelta(minutes=31)).isoformat()
    session.save()
    expired = owner.post(
        url, {"action": "import", "pv_mode": "PRIVATE", "fingerprint": "x", "chosen": ["summary"]}
    )
    assert GONE in expired.content.decode()


def test_late_error_after_story_switches_to_volumes_keeps_waiting_text_in_paste_box(
    owner: Client,
) -> None:
    story = make_fiction("Truyện đổi quyển")
    other = make_fiction("Truyện khác")
    url = _url(story.pk)
    waiting_text = (
        "# Truyện đổi quyển\n## Tóm tắt toàn bộ\nOk CANARY-PRIVATE.\n"
        "## Từng chương\n### Chương 1\nHay."
    )
    shown = owner.post(url, {"action": "preview", "pv_mode": "PRIVATE", "pasted": waiting_text})
    fp = shown.context["preview"].fingerprint

    # Story switches to volumes while the text is waiting
    fiction_services.update_fiction(
        story.pk, mode=PRIVATE, now=clock.now(), changes={"volume_chapters": "10, 10"}
    )

    # Pressing Nhập shows the error AND puts the waiting text back in the paste box
    confirmed = owner.post(
        url,
        {
            "action": "import",
            "pv_mode": "PRIVATE",
            "fingerprint": fp,
            "chosen": ["part:0:chapter:1"],
        },
    )
    c_html = confirmed.content.decode()
    assert "truyện đang chia quyển" in c_html
    assert waiting_text in c_html

    # Reloading with GET also shows the error AND puts the waiting text in the paste box
    reloaded = owner.get(url)
    r_html = reloaded.content.decode()
    assert "truyện đang chia quyển" in r_html
    assert waiting_text in r_html

    # While that text waits with errors, it is absent from another story's page
    other_html = owner.get(_url(other.pk)).content.decode()
    assert "CANARY-PRIVATE" not in other_html
    assert waiting_text not in other_html

    # After lock, GET, POST prompt and POST /text/ (20 -> 5, pv_mode=PUBLIC) on story 1 hide it
    assert owner.post("/privacy/lock/").status_code == 302
    for res in (
        owner.get(url),
        owner.post(url, {"action": "prompt", "pv_mode": "PUBLIC", "scope": "whole"}),
        owner.post(
            _url(story.pk, "text/"),
            {"pv_mode": "PUBLIC", "scope": "parts", "from_place": "20", "to_place": "5"},
        ),
    ):
        assert res.status_code == 200
        body = res.content.decode()
        assert "CANARY-PRIVATE" not in body
        assert waiting_text not in body


def test_1000_ticks_post_fits_within_data_upload_max_number_fields(owner: Client) -> None:
    story = make_fiction("Truyện 1000 ô", chapter_count=1000)
    url = _url(story.pk)
    text = "\n".join(
        ["# Truyện 1000 ô", "## Từng chương"]
        + [f"### Chương {n}\nTóm tắt {n}." for n in range(1, 1001)]
    )
    shown = owner.post(url, {"action": "preview", "pv_mode": "PRIVATE", "pasted": text})
    assert shown.status_code == 200
    preview = shown.context["preview"]
    body = urlencode(
        [
            ("action", "import"),
            ("pv_mode", "PRIVATE"),
            ("fingerprint", preview.fingerprint),
            ("csrfmiddlewaretoken", "simulated-csrf-field"),
            *[("chosen", r.key) for r in preview.rows],
        ]
    )
    done = owner.post(url, body, content_type="application/x-www-form-urlencoded")
    assert done.status_code == 200
    assert "Đã nhập 1000 mục." in done.content.decode()
    assert Chapter.objects.filter(story=story).count() == 1000


# --- privacy & session isolation ----------------------------------------------------------


def test_page_opened_with_pin_and_posted_after_lock_leads_to_pin_page_for_any_id(
    owner: Client,
) -> None:
    normal = make_fiction("Truyện thường")
    hidden = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    trashed = make_fiction("Truyện rác")
    vault_services.trash_entry(trashed.pk, mode=PRIVATE, now=clock.now())
    missing = new_id()

    # Prepare a waiting text on the normal story while unlocked
    shown = owner.post(
        _url(normal.pk),
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "pasted": "# Truyện thường\n## Tóm tắt toàn bộ\nBản chờ CANARY-PRIVATE.",
        },
    )
    fp = shown.context["preview"].fingerprint

    # Lock PIN
    assert owner.post("/privacy/lock/").status_code == 302

    # GET on normal work without PIN shows nothing of the PRIVATE waiting text (and keeps it!)
    pub_get = owner.get(_url(normal.pk))
    assert pub_get.status_code == 200
    assert "CANARY-PRIVATE" not in pub_get.content.decode()

    # Every POST carrying pv_mode=PRIVATE redirects to the PIN page whatever the id!
    for entry_id in (normal.pk, hidden.pk, trashed.pk, missing):
        url = _url(entry_id)
        for post_url, payload in (
            (url, {"action": "prompt", "pv_mode": "PRIVATE", "scope": "whole"}),
            (url, {"action": "preview", "pv_mode": "PRIVATE", "pasted": "## Tóm tắt toàn bộ\nX"}),
            (
                url,
                {
                    "action": "import",
                    "pv_mode": "PRIVATE",
                    "fingerprint": fp,
                    "chosen": ["summary"],
                },
            ),
            (url, {"action": "cancel", "pv_mode": "PRIVATE"}),
            (_url(entry_id, "text/"), {"pv_mode": "PRIVATE", "scope": "whole"}),
        ):
            res = owner.post(post_url, payload)
            assert res.status_code == 302, (entry_id, post_url, payload)
            assert res["Location"] == f"/privacy/unlock/?{urlencode({'next': url})}"
    normal.refresh_from_db()
    assert normal.summary == ""
    assert PAGE_CLOSED_MESSAGE in owner.get("/privacy/unlock/").content.decode()

    # Re-entering PIN within 30 minutes restores the waiting preview on that work, not on another!
    other = make_fiction("Truyện khác")
    unlock(owner)
    assert "Bản chờ CANARY-PRIVATE." not in owner.get(_url(other.pk)).content.decode()
    back = owner.get(_url(normal.pk)).content.decode()
    assert "Bản chờ CANARY-PRIVATE." in back


def test_hidden_trashed_and_missing_answer_404_alike_without_pin() -> None:
    hidden_story = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    hidden_film = make_film("Phim ẩn CANARY-PRIVATE", nsfw=True)
    trashed = make_fiction("Truyện rác")
    vault_services.trash_entry(trashed.pk, mode=PRIVATE, now=clock.now())
    person = make_person("Người thường")
    missing = new_id()

    client = make_owner_client()  # PUBLIC mode
    for target in (hidden_story.pk, hidden_film.pk, trashed.pk, person.pk, missing):
        assert client.get(_url(target)).status_code == 404
        assert client.get(_url(target, "text/")).status_code == 404
        assert client.get(_url(target, "export/")).status_code == 404
        for payload in (
            {"action": "prompt", "pv_mode": "PUBLIC", "scope": "whole"},
            {"action": "preview", "pv_mode": "PUBLIC", "pasted": "x"},
            {"action": "import", "pv_mode": "PUBLIC", "fingerprint": "x", "chosen": ["summary"]},
            {"action": "cancel", "pv_mode": "PUBLIC"},
        ):
            assert client.post(_url(target), payload).status_code == 404
        assert (
            client.post(_url(target, "text/"), {"pv_mode": "PUBLIC", "scope": "whole"}).status_code
            == 404
        )

    # Unauthenticated redirects to login
    assert Client().get(_url(hidden_story.pk))["Location"].startswith("/admin/login/")


def test_waiting_text_is_separate_from_portability_import_session(owner: Client) -> None:
    story = make_fiction("Truyện riêng")
    owner.post(
        "/admin/import/fiction/",
        {
            "action": "preview",
            "file": SimpleUploadedFile("s.csv", b"T\xc3\xaan\nTruy\xe1\xbb\x87n m\xe1\xbb\x9bi"),
        },
    )
    assert IMPORT_SESSION_KEY in owner.session
    owner.post(
        _url(story.pk),
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "pasted": "# Truyện riêng\n## Tóm tắt toàn bộ\nHay.",
        },
    )
    assert IMPORT_SESSION_KEY in owner.session
    assert SESSION_KEY in owner.session
    owner.post(_url(story.pk), {"action": "cancel", "pv_mode": "PRIVATE"})
    assert IMPORT_SESSION_KEY in owner.session
    assert SESSION_KEY not in owner.session


def test_nsfw_director_never_shows_on_normal_film_and_shows_on_nsfw_film_with_pin() -> None:
    normal = make_film("Phim thường")
    hidden = make_film("Phim ẩn CANARY-PRIVATE", nsfw=True)
    for film in (normal, hidden):
        film_services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=2)
    pub_dir = make_person("Đạo diễn thường")
    nsfw_dir = make_person("Đạo diễn ẩn CANARY-PRIVATE", nsfw=True)
    for film in (normal, hidden):
        add_credit(film.pk, mode=PRIVATE, person_id=pub_dir.pk, role=CreditRole.DIRECTOR)
        add_credit(film.pk, mode=PRIVATE, person_id=nsfw_dir.pk, role=CreditRole.DIRECTOR)

    client = make_owner_client()
    for _ in range(2):  # PUBLIC, then PRIVATE: normal film NEVER shows the NSFW director
        for suffix in ("", "text/", "export/"):
            res = client.get(_url(normal.pk, suffix))
            body = res.content.decode()
            assert "Đạo diễn thường" in body
            assert "CANARY-PRIVATE" not in body
        assert client.get(_url(normal.pk, "text/"))["Content-Disposition"] == (
            'attachment; filename="tom-tat.md"'
        )
        assert client.get(_url(normal.pk, "export/"))["Content-Disposition"] == (
            'attachment; filename="tom-tat-da-co.md"'
        )
        unlock(client)

    # NSFW film WITH PIN shows its NSFW director and uses the -nsfw file names
    for suffix in ("", "text/", "export/"):
        body = client.get(_url(hidden.pk, suffix)).content.decode()
        assert "Đạo diễn ẩn CANARY-PRIVATE" in body
    assert client.get(_url(hidden.pk, "text/"))["Content-Disposition"] == (
        'attachment; filename="tom-tat-nsfw.md"'
    )
    assert client.get(_url(hidden.pk, "export/"))["Content-Disposition"] == (
        'attachment; filename="tom-tat-da-co-nsfw.md"'
    )

    # Page opened without PIN and posted after PIN entered is still handled as PUBLIC.
    as_public = client.post(
        _url(hidden.pk),
        {"action": "prompt", "pv_mode": "PUBLIC", "scope": "whole"},
    )
    assert as_public.status_code == 404

    # Wrong film name warns with "phim" and does not block.
    warned = client.post(
        _url(normal.pk),
        {
            "action": "preview",
            "pv_mode": "PRIVATE",
            "pasted": "# Phim Khác\n## Tóm tắt toàn bộ\nOk.",
        },
    )
    assert (
        "Bài này ghi tên “Phim Khác”. Kiểm tra lại có đúng phim không." in warned.content.decode()
    )
    assert 'name="action" value="import"' in warned.content.decode()
