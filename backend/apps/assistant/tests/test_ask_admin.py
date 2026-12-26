import re
from datetime import datetime, timedelta
from pathlib import Path
from socket import socket

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.assistant.tests.entries import STORY, entry
from apps.assistant.tests.ollama import ollama_stub
from apps.assistant.tests.test_retrieval import chapter, scan
from apps.users import selectors as user_selectors
from apps.users import services as user_services
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

ASK = "/admin/assistant/chunk/ask/"
READ = "/admin/reader/page/read/"
SEARCH = "/admin/assistant/chunk/search/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _form_action(html: str) -> str:
    form = re.search(
        r'<form method="post" action="([^"]+)">\s*<input[^>]+>\s*<p>\s*'
        r'<label for="answer-question">',
        html,
    )
    assert form is not None
    return form[1]


def test_admin_page_form_links_citations_and_related_first_appearance(
    owner: Client,
    tmp_path: Path,
    inline_answers: None,
    settings: Settings,
) -> None:
    pages = scan(
        tmp_path,
        {
            "CORE/Jade.md": "# Nhân vật\nJade lives nearby.",
            "CORE/Cốt Truyện/Two.md": chapter(2, "# Gặp gỡ\nJade appears here."),
        },
    )
    page_id, chapter_id = pages["Jade"].pk, pages["Two"].pk
    ask_url = f"{ASK}?page={page_id}"
    for url in (f"{READ}{page_id}", f"/admin/assistant/chunk/lookup/{page_id}/"):
        html = owner.get(url).content.decode()
        assert f'href="{ask_url}">Hỏi về trang này</a>' in html
    assert f'href="{ASK}">Hỏi trợ lý</a>' in owner.get(SEARCH).content.decode()
    form = owner.get(ask_url).content.decode()
    assert "Hỏi về trang:" in form
    assert f'href="{READ}{page_id}">Jade</a>' in form
    assert 'id="answer-scope"' not in form
    assert f'href="{ASK}">Hỏi chung</a>' in form
    assert 'maxlength="500"' in form
    assert 'rows="3"' in form
    assert 'autocomplete="off"' in form
    assert "Ví dụ: Lam Phong học linh văn từ ai?" in form
    assert _form_action(form) == ask_url

    with ollama_stub() as (url, requests):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        response = owner.post(ask_url, {"question": "Ai xuất hiện lần đầu?"}, follow=True)
    html = response.content.decode()
    assert "Xong sau 0 giây." in html
    assert "Hỏi về trang:" in html
    assert "<title>Đọc vault</title>" in html
    assert "&lt;b&gt;Answer&lt;/b&gt;" in html
    assert "<think>" not in html
    assert "[99]" not in html
    assert f'href="{READ}{chapter_id}#h-1">[1]</a>' in html
    assert "(không trích)" in html
    assert "Gặp gỡ" in html
    assert f'href="{ask_url}" data-next-question>Hỏi câu khác</a>' in html
    assert "Câu hỏi gần đây" in owner.get(ASK).content.decode()
    chat = next(body for path, body in requests if path == "/api/chat")
    assert "Jade xuất hiện lần đầu trong Cốt Truyện ở Chương 2, mục “Gặp gỡ” [1]." in str(chat)


def test_admin_tags_answer_and_words_only_error_keep_sources(
    owner: Client,
    inline_answers: None,
    tmp_path: Path,
    settings: Settings,
) -> None:
    from apps.assistant.tests.entries import NOW, PRIVATE
    from apps.vault.models import Tag
    from apps.vault.services import tag_entry

    story = entry(STORY, "Jade", review="Jade review")
    for name in ("1v1", "Cổ Trang"):
        tag_entry(story.pk, Tag.objects.get(name=name).pk, mode=PRIVATE, now=NOW)
    scan(tmp_path, {"IDEAS/Jade Draft.md": "Jade, a draft."})
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        html = owner.post(
            ASK, {"question": "Jade cổ trang 1v1", "scope": STORY}, follow=True
        ).content.decode()
        assert "Chỉ dùng truyện, phim, địa điểm có đủ tag: Cổ Trang, 1v1." in html
        assert f'href="/admin/fiction/fiction/{story.pk}/change/"' in html
        draft = owner.post(
            ASK, {"question": "Jade Draft", "scope": "pages"}, follow=True
        ).content.decode()
        assert "chưa canon" in draft
    with socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        settings.OLLAMA_URL = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
        html = owner.post(ASK, {"question": "Jade"}, follow=True).content.decode()
        assert f"Không kết nối được Ollama ở {settings.OLLAMA_URL}. Mở Ollama rồi hỏi lại." in html
        assert "Chỉ tìm theo từ: chưa có vector. Bấm “Tính vector”." in html
        assert "Nguồn" in html
        assert "Jade Draft" in html
    html = owner.post(ASK, {"question": "Ainz Ooal Gown?"}, follow=True).content.decode()
    assert "Không tìm thấy nguồn nào cho câu hỏi này. Thử hỏi cách khác." in html


def test_admin_validation_retains_question(owner: Client) -> None:
    assert "Gõ câu hỏi." in owner.post(ASK, {"question": "?!?"}).content.decode()
    long = "a" * 501
    html = owner.post(ASK, {"question": long}).content.decode()
    assert "Gõ ngắn hơn (tối đa 500 ký tự)." in html
    assert long in html


def test_admin_unknown_page_form_submits_a_general_question(
    owner: Client, inline_answers: None
) -> None:
    html = owner.get(f"{ASK}?page={new_id()}").content.decode()
    assert 'id="answer-scope"' in html
    assert "Hỏi về trang:" not in html

    action = _form_action(html)
    assert action == ASK
    response = owner.post(action, {"question": "Quartz?"})

    assert response.status_code == 302
    job_id = response.headers["Location"].rstrip("/").rsplit("/", 1)[1]
    assert owner.get(f"/api/assistant/answers/{job_id}").json()["page_id"] is None


def test_admin_missing_page_post_keeps_question_and_returns_to_general_form(owner: Client) -> None:
    html = owner.post(f"{ASK}?page={new_id()}", {"question": "Keep me"}).content.decode()
    assert "Không có trang này nữa. Hỏi chung hoặc chọn trang khác." in html
    assert "Keep me" in html
    assert _form_action(html) == ASK


def test_admin_running_part_passive_stop_busy_gone_and_without_the_pin(
    owner: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    response = owner.post(ASK, {"question": "A" * 101})
    assert response.status_code == 302
    url = response.headers["Location"]
    html = owner.get(url).content.decode()
    assert 'data-running="true"' in html
    assert "answer.js" in html
    assert "Đang tìm nguồn… Đã chạy 0 giây." in html
    assert "Tải lại trang để xem tiến độ." in html
    assert ">Dừng</button>" in html
    busy = owner.post(ASK, {"question": "Next question"}).content.decode()
    assert (
        "Trợ lý đang trả lời một câu hỏi khác. Chờ xong hoặc bấm “Dừng” ở câu đó rồi hỏi lại."
        in busy
    )
    assert "Next question" in busy
    assert ("A" * 100) + "…" in busy

    before_poll = owner.session[user_selectors.LAST_ACTION_KEY]
    now = user_services.clock.now() + timedelta(seconds=10)

    class Clock:
        def now(self) -> datetime:
            return now

    monkeypatch.setattr(user_services, "clock", Clock())
    part = owner.get(f"{url}part/", headers={"X-PV-Passive": "1"})
    assert "<title>" not in part.content.decode()
    assert 'data-running="true"' in part.content.decode()
    assert owner.session[user_selectors.LAST_ACTION_KEY] == before_poll
    assert owner.get(f"{url}stop/").status_code == 405
    stopped = owner.post(f"{url}stop/", follow=True).content.decode()
    assert "Đã dừng theo yêu cầu." in stopped
    assert 'data-running="false"' in stopped
    missing = owner.get(f"/admin/assistant/chunk/answer/{new_id()}/")
    assert missing.status_code == 404
    assert (
        "Không còn câu trả lời này. Câu trả lời chỉ được giữ đến khi tắt app, "
        "và ẩn đi khi một nguồn của nó thay đổi." in missing.content.decode()
    )
    owner.post("/privacy/lock/")
    for page in (ASK, url, f"{url}part/"):  # the PIN changes nothing here
        assert owner.get(page).status_code == 200
        assert Client().get(page).headers["Location"].startswith("/admin/login/")
    assert owner.post(f"{url}stop/").headers["Location"] == url
    assert Client().post(f"{url}stop/").headers["Location"].startswith("/admin/login/")


def test_admin_form_limits_labels_help_and_answer_sentence(
    owner: Client,
    tmp_path: Path,
    inline_answers: None,
    settings: Settings,
) -> None:
    pages = scan(
        tmp_path,
        {
            "CORE/Jade.md": "Jade linh văn Bạch Lão.",
            "IDEAS/Draft.md": "Jade draft.",
        },
    )
    from apps.assistant.adapters import pack
    from apps.assistant.models import Chunk

    Chunk.objects.filter(page_id=pages["Jade"].pk).update(
        vector=pack([1.0, 0.0]), vector_model=settings.EMBED_MODEL
    )
    general = owner.get(ASK).content.decode()
    assert 'for="answer-only-canon">Chỉ canon</label>' in general
    assert 'aria-describedby="answer-only-canon-help"' in general
    assert (
        'id="answer-only-canon-help">Bỏ qua trang trong IDEAS và SANDBOX. '
        "Truyện, phim, địa điểm vẫn được đọc.<" in general
    )
    assert 'for="answer-must-have">Phải có từ</label>' in general
    assert 'name="must_have"' in general
    assert 'placeholder="Ví dụ: linh văn, Bạch Lão"' in general
    assert 'aria-describedby="answer-must-have-help"' in general
    assert (
        'id="answer-must-have-help">Chỉ đọc trang, truyện, phim, địa điểm có đủ các từ này. '
        "Ngăn cách bằng dấu phẩy, gõ đúng dấu.<" in general
    )
    assert 'for="answer-must-not-have">Không được có từ</label>' in general
    assert 'name="must_not_have"' in general
    assert 'placeholder="Ví dụ: ngược"' in general
    assert 'aria-describedby="answer-must-not-have-help"' in general
    assert (
        'id="answer-must-not-have-help">Bỏ qua cả trang, truyện, phim, địa điểm '
        "có một trong các từ này.<" in general
    )
    assert re.search(r'<input[^>]+id="answer-must-have"[^>]+maxlength="200"', general)
    assert re.search(r'<input[^>]+id="answer-must-have"[^>]+autocomplete="off"', general)
    assert re.search(r'<input[^>]+id="answer-must-not-have"[^>]+maxlength="200"', general)
    assert re.search(r'<input[^>]+id="answer-must-not-have"[^>]+autocomplete="off"', general)

    page_form = owner.get(f"{ASK}?page={pages['Jade'].pk}").content.decode()
    assert 'for="answer-only-canon">Chỉ canon</label>' in page_form
    assert (
        'id="answer-only-canon-help">Bỏ qua trang liên quan nằm trong IDEAS và SANDBOX.<'
        in page_form
    )
    assert 'name="must_have"' not in page_form
    assert 'name="must_not_have"' not in page_form
    assert 'id="answer-scope"' not in page_form

    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        with_limits = owner.post(
            ASK,
            {
                "question": "Jade",
                "scope": "all",
                "only_canon": "1",
                "must_have": "linh văn, Bạch Lão",
                "must_not_have": "ngược",
            },
            follow=True,
        ).content.decode()
        without_limits = owner.post(ASK, {"question": "Jade"}, follow=True).content.decode()
        empty_from_limits = owner.post(
            ASK, {"question": "Jade", "must_have": "chữkhôngtồntại"}, follow=True
        ).content.decode()

    assert (
        "<p>Giới hạn: chỉ canon; phải có “linh văn”, “Bạch Lão”; không có “ngược”.</p>"
        in with_limits
    )
    assert with_limits.index("Giới hạn:") < with_limits.index("Xong sau")
    assert "Giới hạn:" not in without_limits
    assert "chưa có vector" not in empty_from_limits
    assert "Chỉ tìm theo từ" not in empty_from_limits


def test_admin_refusals_keep_question_scope_and_limits_as_typed(
    owner: Client,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    pages = scan(tmp_path, {"IDEAS/Draft.md": "Draft text."})

    # Invalid question, bad must_have, >200 must_not_have, missing page, busy.
    cases: list[tuple[str, dict[str, str], str]] = [
        (
            ASK,
            {
                "question": "???",
                "scope": STORY,
                "only_canon": "1",
                "must_have": "linh văn",
                "must_not_have": "ngược",
            },
            "Gõ câu hỏi.",
        ),
        (
            ASK,
            {
                "question": "Giữ câu hỏi",
                "scope": STORY,
                "only_canon": "1",
                "must_have": "linh văn, !!",
                "must_not_have": "ngược",
            },
            "Phải có từ: gõ từ có chữ hoặc số, ngăn cách bằng dấu phẩy.",
        ),
        (
            ASK,
            {
                "question": "Giữ câu hỏi",
                "scope": STORY,
                "only_canon": "1",
                "must_have": "linh văn",
                "must_not_have": "x" * 201,
            },
            "Không được có từ: gõ ngắn hơn (tối đa 200 ký tự).",
        ),
        (
            f"{ASK}?page={new_id()}",
            {
                "question": "Giữ câu hỏi",
                "scope": STORY,
                "only_canon": "1",
                "must_have": "linh văn",
                "must_not_have": "ngược",
            },
            "Không có trang này nữa. Hỏi chung hoặc chọn trang khác.",
        ),
    ]
    for url, data, error in cases:
        html = owner.post(url, data).content.decode()
        assert error in html
        assert data["question"] in html
        assert f'value="{STORY}" selected' in html
        assert re.search(r'id="answer-only-canon"[^>]*checked', html)
        assert f'value="{data["must_have"]}"' in html
        assert f'value="{data["must_not_have"]}"' in html

    # Non-canon page with only_canon keeps question and checkbox on the page form.
    non_canon_html = owner.post(
        f"{ASK}?page={pages['Draft'].pk}",
        {"question": "Về trang draft", "only_canon": "1"},
    ).content.decode()
    assert "Trang này chưa canon. Bỏ chọn “Chỉ canon” rồi hỏi lại." in non_canon_html
    assert "Về trang draft" in non_canon_html
    assert re.search(r'id="answer-only-canon"[^>]*checked', non_canon_html)
    assert _form_action(non_canon_html) == f"{ASK}?page={pages['Draft'].pk}"

    # Busy refusal keeps everything as typed.
    assert owner.post(ASK, {"question": "Đang chạy"}).status_code == 302
    busy_html = owner.post(
        ASK,
        {
            "question": "Câu hỏi chờ",
            "scope": STORY,
            "only_canon": "1",
            "must_have": "linh văn",
            "must_not_have": "ngược",
        },
    ).content.decode()
    assert answers.BUSY in busy_html
    assert "Câu hỏi chờ" in busy_html
    assert f'value="{STORY}" selected' in busy_html
    assert re.search(r'id="answer-only-canon"[^>]*checked', busy_html)
    assert 'value="linh văn"' in busy_html
    assert 'value="ngược"' in busy_html


def test_admin_edit_question_link_states_prefill_escaping_and_hidden_fallback(
    owner: Client,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    from apps.assistant import adapters, answers
    from apps.assistant.tests.entries import NOW, PRIVATE
    from apps.vault.services import set_nsfw

    pages = scan(tmp_path, {"CORE/Jade.md": "Jade canon page."})
    story = entry(
        STORY,
        'Quartz "quoted" <tag>',
        review='Quartz "quoted" <tag> ẩn phải có CANARY-PRIVATE review',
    )

    # While running: "Sửa câu hỏi này" is absent; after stop: present.
    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    started = owner.post(
        ASK,
        {
            "question": 'Ai nói "a" & <b?>',
            "scope": STORY,
            "only_canon": "1",
            "must_have": 'Quartz, "quoted", <tag>',
            "must_not_have": "x & y",
        },
    )
    assert started.status_code == 302
    answer_url = started.headers["Location"]
    job_id = answer_url.rstrip("/").rsplit("/", 1)[1]
    assert "quoted" not in answer_url
    running_html = owner.get(answer_url).content.decode()
    assert "Sửa câu hỏi này" not in running_html

    stopped_html = owner.post(f"{answer_url}stop/", follow=True).content.decode()
    edit_url = f"{ASK}?from={job_id}"
    assert f'href="{edit_url}">Sửa câu hỏi này</a>' in stopped_html
    assert f'href="{ASK}" data-next-question>Hỏi câu khác</a>' in stopped_html

    # Prefilled form has everything HTML-escaped, posts to ask/ (never ?from=), no word in URLs.
    prefilled = owner.get(edit_url).content.decode()
    assert "Ai nói &quot;a&quot; &amp; &lt;b?&gt;" in prefilled
    assert f'value="{STORY}" selected' in prefilled
    assert re.search(r'id="answer-only-canon"[^>]*checked', prefilled)
    assert 'value="Quartz, &quot;quoted&quot;, &lt;tag&gt;"' in prefilled
    assert 'value="x &amp; y"' in prefilled
    assert _form_action(prefilled) == ASK
    assert "from=" not in _form_action(prefilled)
    for url in re.findall(r'(?:href|action)="([^"]+)"', prefilled):
        assert "quoted" not in url
        assert "Quartz" not in url

    # Also verify done, no_sources, failed, and page-scoped edit prefill.
    monkeypatch.setattr(
        answers,
        "_spawn",
        lambda job: answers.run_answer(
            job, embedder=adapters.query_embedder(), writer=adapters.default_writer()
        ),
    )
    # no_sources
    no_src_resp = owner.post(ASK, {"question": "Quartz", "must_have": "khôngtồntại"}, follow=True)
    no_src_id = no_src_resp.redirect_chain[-1][0].rstrip("/").rsplit("/", 1)[1]
    assert f'href="{ASK}?from={no_src_id}">Sửa câu hỏi này</a>' in no_src_resp.content.decode()

    # failed (Ollama not configured)
    settings.OLLAMA_URL = None
    failed_resp = owner.post(ASK, {"question": "Quartz"}, follow=True)
    failed_id = failed_resp.redirect_chain[-1][0].rstrip("/").rsplit("/", 1)[1]
    assert f'href="{ASK}?from={failed_id}">Sửa câu hỏi này</a>' in failed_resp.content.decode()

    # done (general with limits + page-scoped)
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        done_resp = owner.post(
            ASK,
            {
                "question": "Câu hỏi riêng Quartz sắp ẩn?",
                "scope": STORY,
                "only_canon": "1",
                "must_have": "ẩn phải có",
                "must_not_have": "ẩn không có",
            },
            follow=True,
        )
        done_id = done_resp.redirect_chain[-1][0].rstrip("/").rsplit("/", 1)[1]
        done_html = done_resp.content.decode()
        assert "Xong sau" in done_html
        assert f'href="{ASK}?from={done_id}">Sửa câu hỏi này</a>' in done_html

        page_resp = owner.post(
            f"{ASK}?page={pages['Jade'].pk}",
            {"question": "Về Jade?", "only_canon": "1"},
            follow=True,
        )
        page_job_id = page_resp.redirect_chain[-1][0].rstrip("/").rsplit("/", 1)[1]
        page_answer_html = page_resp.content.decode()
        assert f'href="{ASK}?from={page_job_id}">Sửa câu hỏi này</a>' in page_answer_html
        assert (
            f'href="{ASK}?page={pages["Jade"].pk}" data-next-question>Hỏi câu khác</a>'
            in page_answer_html
        )

    page_prefilled = owner.get(f"{ASK}?from={page_job_id}").content.decode()
    assert "Về Jade?" in page_prefilled
    assert f'href="{READ}{pages["Jade"].pk}">Jade</a>' in page_prefilled
    assert re.search(r'id="answer-only-canon"[^>]*checked', page_prefilled)
    assert _form_action(page_prefilled) == f"{ASK}?page={pages['Jade'].pk}"
    assert "from=" not in _form_action(page_prefilled)

    # Unknown id, non-UUID, and an answer hidden since all show the empty form.
    set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW + timedelta(seconds=1))
    hidden_detail = owner.get(f"/api/assistant/answers/{done_id}")
    recent_list = owner.get("/api/assistant/answers")
    assert hidden_detail.status_code == 404
    assert "CANARY-PRIVATE" not in hidden_detail.content.decode()
    assert "CANARY-PRIVATE" not in recent_list.content.decode()
    for bad_from in (str(new_id()), "not-a-uuid", done_id):
        empty = owner.get(f"{ASK}?from={bad_from}").content.decode()
        assert re.search(r'<textarea[^>]+id="answer-question"[^>]*></textarea>', empty)
        assert re.search(r'<input[^>]+id="answer-must-have"[^>]+value=""', empty)
        assert re.search(r'<input[^>]+id="answer-must-not-have"[^>]+value=""', empty)
        assert not re.search(r'id="answer-only-canon"[^>]*checked', empty)
        assert _form_action(empty) == ASK
        for hidden_text in (
            "Câu hỏi riêng Quartz sắp ẩn?",
            "ẩn phải có",
            "ẩn không có",
            "CANARY-PRIVATE",
        ):
            assert hidden_text not in empty


def test_admin_edit_prefill_stays_within_200_chars_for_long_word_lists(
    owner: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    long_a, long_b = "a" * 100, "b" * 99
    created = owner.post(
        "/api/assistant/answers",
        {
            "question": "Kiểm tra độ dài",
            "must_have": [long_a, long_b],
            "must_not_have": ["linh văn", "Bạch Lão"],
        },
        content_type="application/json",
    )
    assert created.status_code == 202
    job_id = created.json()["id"]

    prefilled = owner.get(f"{ASK}?from={job_id}").content.decode()
    assert f'value="{long_a},{long_b}"' in prefilled
    assert 'value="linh văn, Bạch Lão"' in prefilled
