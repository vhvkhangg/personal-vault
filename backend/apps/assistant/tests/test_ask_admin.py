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
