from collections.abc import Callable
from pathlib import Path
from socket import socket
from threading import Event

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from pytest_django.fixtures import Settings

from apps.assistant import vectors
from apps.assistant.models import Chunk
from apps.assistant.tests.entries import FILM, NOW, PLACE, PRIVATE, STORY, entry, received
from apps.assistant.tests.ollama import ollama_stub
from apps.location.services import update_place
from apps.reader.models import Page
from apps.vault import replica, services
from apps.vault.models import Tag
from tests.helpers import make_owner_client, unlock

ADMIN = "/admin/assistant/chunk/"
SEARCH, VECTORS = f"{ADMIN}search/", f"{ADMIN}vectors/"
REINDEX = f"{ADMIN}reindex/"
READ = "/admin/reader/page/read/"
SCAN = "/admin/reader/page/scan/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(settings: Settings, tmp_path: Path) -> Client:
    settings.IDEAVERSE_DIR = tmp_path
    return make_owner_client()  # no PIN: the assistant reads no NSFW entry in any mode


def test_search_forms_and_empty_search(owner: Client, tmp_path: Path) -> None:
    html = owner.get(SEARCH).content.decode()
    assert "<title>Đọc vault</title>" in html
    assert "Chưa có chỉ mục. Bấm “Quét lại Ideaverse” hoặc “Cập nhật chỉ mục”." in html
    assert "Chỉ mục: 0 đoạn từ 0 trang vault và 0 truyện, phim, địa điểm." in html

    (tmp_path / "Map.md").touch()
    owner.post(SCAN)
    page = Page.objects.get()
    for url in (READ, f"{READ}{page.pk}"):
        form = owner.get(url).content.decode()
        assert f'<form method="post" action="{SEARCH}"' in form
        assert "Tìm trong vault" in form
        assert 'autocomplete="off"' in form
        assert 'maxlength="200"' in form

    visitor = Client()
    for response in (
        visitor.get(SEARCH), visitor.post(SEARCH, {"q": "secret"}), visitor.post(VECTORS),
    ):  # fmt: skip
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/admin/login/")
        assert "secret" not in response.headers["Location"]


def test_admin_word_search_title_anchor_location_and_escaping(
    owner: Client, tmp_path: Path
) -> None:
    folder = tmp_path / "CORE" / "Maps"
    folder.mkdir(parents=True)
    (folder / "Linh Văn.md").touch()
    (folder / "Stone & Wind.md").write_text(
        "# Năng lực\n## Linh văn\nLinh văn and `<caption>` are visible.", encoding="utf-8"
    )
    owner.post(SCAN)
    page = Page.objects.get(title="Stone & Wind")
    title_only = Page.objects.get(title="Linh Văn")

    html = owner.post(SEARCH, {"q": "Linh văn"}).content.decode()
    assert "Tìm thấy 2 kết quả cho “Linh văn”." in html
    assert html.rindex(">Linh Văn</a>") < html.rindex(">Stone &amp; Wind</a>")
    assert f'href="{READ}{page.pk}#h-2"' in html
    assert f'href="{READ}{title_only.pk}">Linh Văn</a>' in html
    assert "Ideaverse / CORE / Maps" in html
    assert "Năng lực \u203a Linh văn" in html
    assert "&lt;caption&gt;" in html


def test_admin_semantic_match_and_edit_rescan(owner: Client, tmp_path: Path) -> None:
    root = tmp_path / "Lantern.md"
    root.write_text("# First\nnew apprentice\n# Sư phụ\nmaster of the forge", encoding="utf-8")
    owner.post(SCAN)

    def meaning(texts: list[str]) -> list[list[float]]:
        return [
            [1.0, 0.0] if "forge" in text or "người dạy" in text else [0.0, 1.0] for text in texts
        ]

    class Meaning:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            return meaning(texts)

    assert vectors.embed_pending(embedder=Meaning()) == 2

    with ollama_stub(meaning) as (url, requests), override_settings(OLLAMA_URL=url):
        html = owner.post(SEARCH, {"q": "người dạy"}).content.decode()
    assert "#h-2" in html
    assert "master of the forge" in html
    assert requests == [
        (
            "/api/embed",
            {
                "model": "bge-m3:latest:local",
                "input": ["người dạy"],
                "truncate": True,
                "options": {"num_gpu": 0},
            },
        )
    ]

    root.write_text("# First\nnew apprentice\n# Sư phụ\nblacksmith", encoding="utf-8")
    owner.post(SCAN)
    html = owner.post(SEARCH, {"q": "blacksmith"}).content.decode()
    assert "blacksmith" in html
    assert "Vector: 1 / 2 đoạn." in html
    assert Chunk.objects.get(heading=2).vector is None


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("", "Gõ từ cần tìm."),
        ("?!?!", "Gõ từ cần tìm."),
        ("a" * 201, "Gõ ngắn hơn (tối đa 200 ký tự)."),
        ("Hắc Long", "Không tìm thấy kết quả nào. Thử từ khác."),
    ],
)
def test_search_admin_feedback(owner: Client, query: str, message: str) -> None:
    assert message in owner.post(SEARCH, {"q": query}).content.decode()


@pytest.mark.django_db(transaction=True)
def test_vector_status_and_buttons(
    owner: Client, tmp_path: Path, settings: Settings, vector_worker_db: Callable[[], None]
) -> None:
    (tmp_path / "Many.md").write_text("# Draft\nbody\n" * 1024, encoding="utf-8")
    owner.post(SCAN)
    html = owner.get(SEARCH).content.decode()
    assert "Chỉ mục: 1 024 đoạn từ 1 trang vault và 0 truyện, phim, địa điểm." in html
    assert owner.get(VECTORS).status_code == 405
    assert "Chưa đặt Ollama cho app này." in owner.post(VECTORS, follow=True).content.decode()

    entered, release = Event(), Event()

    def embed(texts: list[str]) -> list[list[float]]:
        entered.set()
        assert release.wait(15)
        return [[1.0] for _ in texts]

    with ollama_stub(embed) as (url, requests):
        settings.OLLAMA_URL = url
        try:
            html = owner.post(VECTORS, follow=True).content.decode()
            assert "Đang tính vector ở nền. Tải lại trang để xem tiến độ." in html
            assert entered.wait(15)
            assert "Vector: 0 / 1 024 đoạn, đang tính…" in html
        finally:
            release.set()
            vector_worker_db()
    first, *batches = requests
    assert first == (
        "/api/embed",
        {"model": "bge-m3:latest:local", "input": [], "keep_alive": 0},
    )
    assert batches
    assert all(
        path == "/api/embed"
        and isinstance(body, dict)
        and body.get("input")
        and "options" not in body
        and "keep_alive" not in body
        for path, body in batches
    )
    finished = owner.get(SEARCH).content.decode()
    assert "Vector: 1 024 / 1 024 đoạn." in finished
    assert ", đang tính…" not in finished


@pytest.mark.django_db(transaction=True)
def test_admin_ollama_off_retains_word_hits_and_displays_problem(
    owner: Client, tmp_path: Path, settings: Settings, vector_worker_db: Callable[[], None]
) -> None:
    (tmp_path / "Lantern.md").write_text("glow", encoding="utf-8")
    owner.post(SCAN)
    assert vectors.embed_pending(embedder=MeaningFixture()) == 1
    (tmp_path / "Pending.md").write_text("needs a vector", encoding="utf-8")
    owner.post(SCAN)

    with socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        settings.OLLAMA_URL = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
        problem = (
            f"Không kết nối được Ollama ở {settings.OLLAMA_URL}. Mở Ollama rồi bấm “Tính vector”."
        )
        response = owner.post(VECTORS)
        vector_worker_db()
        assert response.status_code == 302
        status = owner.get(SEARCH).content.decode()
        assert "Lần tính vector gần nhất lỗi: " + problem in status
        html = owner.post(SEARCH, {"q": "glow"}).content.decode()

    assert "Chỉ tìm theo từ: không kết nối được Ollama. Mở Ollama rồi tìm lại." in html
    assert ">Lantern</a>" in html


class MeaningFixture:
    def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
        return [[1.0]] * len(texts)


def test_search_story_by_meaning_links_to_entry(owner: Client) -> None:
    story = entry(STORY, "Kiếm Mây", review="Nhân vật chính trở về lúc mười tuổi.")

    def meaning(texts: list[str]) -> list[list[float]]:
        return [
            [1.0, 0.0] if "trọng sinh" in text or "mười tuổi" in text else [0.0, 1.0]
            for text in texts
        ]

    class Meaning:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            return meaning(texts)

    assert vectors.embed_pending(embedder=Meaning()) == 2
    with ollama_stub(meaning) as (url, _), override_settings(OLLAMA_URL=url):
        html = owner.post(SEARCH, {"q": "trọng sinh trả thù", "scope": STORY}).content.decode()
    assert f'href="/admin/fiction/fiction/{story.pk}/change/">Kiếm Mây</a>' in html
    assert "Nhận xét" in html
    assert "Nhân vật chính trở về lúc mười tuổi." in html
    assert "Chỉ mục: 2 đoạn từ 0 trang vault và 1 truyện, phim, địa điểm." in html


def test_scope_finds_tags_keeps_choice_and_defaults_unknown_to_all(
    owner: Client, tmp_path: Path
) -> None:
    story = entry(STORY, "Kiếm Mây")
    film = entry(FILM, "Phim Mây")
    tag = Tag.objects.get(name="Cổ Trang")
    for row in (story, film):
        services.tag_entry(row.pk, tag.pk, mode=PRIVATE, now=NOW)
    (tmp_path / "Trang Mây.md").write_text("Cổ Trang", encoding="utf-8")
    owner.post(SCAN)

    html = owner.post(SEARCH, {"q": "Cổ Trang", "scope": FILM}).content.decode()
    assert 'value="film.film" selected' in html
    assert ">Phim Mây</a>" in html
    assert ">Kiếm Mây</a>" not in html
    html = owner.post(SEARCH, {"q": "Cổ Trang", "scope": "unknown"}).content.decode()
    assert 'value="all" selected' in html
    assert "Tìm thấy 3 kết quả" in html
    html = owner.post(SEARCH, {"q": "Trăng", "scope": FILM}).content.decode()
    assert "Không tìm thấy kết quả nào trong Phim. Thử từ khác hoặc chọn “Tất cả”." in html


def test_place_search_trash_restore_sync_hide_and_reindex(owner: Client) -> None:
    unlock(owner)
    place = entry(PLACE, "Quán Mây")
    update_place(
        place.pk,
        mode=PRIVATE,
        now=NOW,
        changes={
            "place_type": "drink",
            "status": "visited",
            "street": "12 Trần Phú",
        },
    )
    form = {"q": "Trần Phú", "scope": PLACE}
    payload = {"text": "Trần Phú", "scope": PLACE}
    api = "/api/assistant/search"
    public_client = Client()
    public_client.force_login(get_user_model().objects.get())
    html = owner.post(SEARCH, form).content.decode()
    assert f'href="/admin/location/place/{place.pk}/change/">Quán Mây</a>' in html
    assert "Loại: Quán nước Trạng thái: Đã đến Địa chỉ: 12 Trần Phú" in html
    assert public_client.post(api, payload, content_type="application/json").json()["results"]

    services.trash_entry(place.pk, mode=PRIVATE, now=NOW)
    assert ">Quán Mây</a>" not in owner.post(SEARCH, form).content.decode()
    services.restore_entry(place.pk, mode=PRIVATE, now=NOW)
    assert ">Quán Mây</a>" in owner.post(SEARCH, form).content.decode()
    replica.write_received(received(place, nsfw=True))
    assert not public_client.post(api, payload, content_type="application/json").json()["results"]
    assert ">Quán Mây</a>" not in owner.post(SEARCH, form).content.decode()  # nor with the PIN
    replica.write_received(received(place, nsfw=False))
    assert ">Quán Mây</a>" in owner.post(SEARCH, form).content.decode()

    Chunk.objects.filter(page_id=place.pk).delete()
    assert ">Quán Mây</a>" not in owner.post(SEARCH, form).content.decode()
    assert owner.get(REINDEX).status_code == 405
    assert Client().post(REINDEX).headers["Location"].startswith("/admin/login/")
    html = public_client.post(REINDEX, follow=True).content.decode()
    assert "Đã cập nhật chỉ mục của truyện, phim và địa điểm. Vector được tính ở nền." in html
    assert ">Quán Mây</a>" in owner.post(SEARCH, form).content.decode()
