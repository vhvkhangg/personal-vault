from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unicodedata import normalize
from uuid import UUID

import pytest
from pytest_django.fixtures import Settings

from apps.assistant.lookups import Reason, chapter_number, lookup_page, mentioned_name, page_names
from apps.assistant.models import Chunk
from apps.reader import sources
from apps.reader.models import LinkStatus, Page, PageLink
from apps.reader.selectors import PageNotFound
from apps.reader.services import scan_source
from apps.reader.sources import Source
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

NOW = datetime(2026, 12, 16, tzinfo=UTC)
FOLDER = "CORE/Cốt Truyện"
READ = "/admin/reader/page/read/"
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def _scan(root: Path, files: dict[str, str], *, source: str = "ideaverse") -> dict[str, Page]:
    for path, text in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    scan_source(Source(source, "Fixture", root, Sensitivity.PUBLIC), now=NOW)
    return {page.title: page for page in Page.objects.filter(source=source)}


def _chapter(number: str, body: str) -> str:
    return f"---\nchapter: {number}\n---\n{body}"


def _api(page_id: UUID) -> str:
    return f"/api/assistant/pages/{page_id}/lookup"


def _admin(page_id: UUID) -> str:
    return f"/admin/assistant/chunk/lookup/{page_id}/"


@pytest.mark.parametrize(
    ("raw", "number"),
    [
        ("3", "3"),
        (" 03 ", "3"),
        ("15.5", "15.5"),
        ("Extra 2", None),
        ("", None),
        ("3.", None),
        ("-1", None),
        (None, None),
        (["3"], None),
        ({"x": "3"}, None),
        (3, None),
        ("\N{FULLWIDTH DIGIT THREE}", None),
    ],
)
def test_chapter_number_accepts_only_decimal_text(raw: object, number: str | None) -> None:
    assert chapter_number(raw) == (Decimal(number) if number is not None else None)


@pytest.mark.parametrize(
    ("title", "aliases", "expected"),
    [
        (
            "Lam  Phong",
            [1, " lam-phong ", "", "A!", " Tie\u0302̉u   Phong ", "Tiểu Phong"],
            ("Lam Phong", "Tiểu Phong"),
        ),
        ("A", "  North   Star ", ("North Star",)),
        ("!", {"name": "Ignored"}, ()),
    ],
)
def test_page_names_keep_first_written_forms(
    title: str, aliases: object, expected: tuple[str, ...]
) -> None:
    assert page_names(title, {"aliases": aliases}) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("lam phong,", "Lam Phong"),
        ("LAM—PHONG", "Lam Phong"),
        ("Lâm Phong", None),
        ("Lam Phongvân", None),
        ("Tiểu Phong rồi Lam Phong", "Lam Phong"),
    ],
)
def test_mentioned_name_has_word_boundaries_and_uses_names_order(
    text: str, expected: str | None
) -> None:
    assert mentioned_name(text, ("Lam Phong", "Tiểu Phong")) == expected


@pytest.mark.django_db
def test_chapters_are_visible_ideaverse_descendants_with_numeric_chapter_sorted_by_number(
    tmp_path: Path,
) -> None:
    nested = normalize("NFD", "core/CỐT TRUYỆN/Subfolder")
    pages = _scan(
        tmp_path / "public",
        {
            f"{FOLDER}/Star.md": _chapter("1", "Star"),
            f"{FOLDER}/A ten.md": _chapter("10", "Star"),
            f"{FOLDER}/B two.md": _chapter('" 02 "', "Star"),
            f"{nested}/Decimal.md": _chapter("2.5", "Star"),
            f"{nested}/Tie.md": _chapter("02.00", "Star"),
            f"{FOLDER}/Invalid.md": _chapter("[2]", "Star"),
            f"{FOLDER}/No key.md": "Star",
            f"{FOLDER} khác/Nearby.md": _chapter("0", "Star"),
            "SANDBOX/Draft.md": _chapter("0", "Star"),
        },
    )
    _scan(
        tmp_path / "hidden",
        {f"{FOLDER}/CANARY-PRIVATE.md": _chapter("0", "Star")},
        source="unknown-source",
    )

    for mode in (PUBLIC, PRIVATE):
        result = lookup_page(pages["Star"].pk, mode=mode)
        numeric_tie = sorted(("B two", "Tie"), key=lambda title: pages[title].position)
        assert [row.title for row in result.appearances] == [*numeric_tie, "Decimal", "A ten"]
        assert {row.title: row.chapter for row in result.appearances} == {
            "B two": "02",
            "Tie": "02.00",
            "Decimal": "2.5",
            "A ten": "10",
        }
        assert result.has_chapters
        assert result.first == result.appearances[0]
        assert [(row.id, row.title) for row in result.skipped] == [(pages["Invalid"].pk, "Invalid")]


@pytest.mark.django_db
def test_lookup_chooses_earliest_section_and_link_wins_tie(tmp_path: Path) -> None:
    prefix = _chapter("1\ncast: Tiểu Phong", "# Here\n[[Lam Phong|A figure]]")
    split = _chapter("2", "# Parent\n## Meeting\n" + "x" * 1496 + " Lam\nPhong walked in.")
    pages = _scan(
        tmp_path,
        {
            "Lam Phong.md": "---\naliases: [Tiểu Phong]\n---",
            f"{FOLDER}/Frontmatter.md": prefix,
            f"{FOLDER}/Split.md": split,
            f"{FOLDER}/Embed.md": _chapter("03", "![[Lam Phong|Pic]]\n# Heading\nTiểu Phong"),
            f"{FOLDER}/Tie.md": _chapter("4", "# Heading\nTiểu Phong came.\n[[Lam Phong#Gone|No]]"),
            f"{FOLDER}/Unresolved.md": _chapter("5", "[[Missing|Other]] [[map.png|Other]]"),
            "map.png": "",
        },
    )
    assert set(PageLink.objects.values_list("status", flat=True)) == {
        LinkStatus.OK,
        LinkStatus.MISSING_HEADING,
        LinkStatus.MISSING_PAGE,
        LinkStatus.OTHER_FILE,
    }
    chunks = Chunk.objects.filter(page_id=pages["Split"].pk, heading=2).order_by("order")
    assert [chunk.body[-3:] for chunk in chunks[:1]] == ["Lam"]
    assert chunks[1].body.startswith("Phong")
    embed_link = PageLink.objects.get(page=pages["Embed"])
    assert embed_link.status == LinkStatus.OK
    assert embed_link.embed

    result = lookup_page(pages["Lam Phong"].pk, mode=PUBLIC)

    frontmatter, split_result, embed, tie = result.appearances
    assert (frontmatter.title, frontmatter.heading, frontmatter.reason, frontmatter.name) == (
        "Frontmatter",
        None,
        Reason.NAME,
        "Tiểu Phong",
    )
    assert frontmatter.anchor is None
    assert frontmatter.path == ""
    assert "cast: Tiểu Phong" in frontmatter.excerpt
    assert (split_result.anchor, split_result.path, split_result.reason, split_result.name) == (
        "h-2",
        "Parent \u203a Meeting",
        Reason.NAME,
        "Lam Phong",
    )
    assert split_result.excerpt == "…Lam Phong walked in."
    assert (embed.chapter, embed.heading, embed.reason, embed.name) == (
        "03",
        None,
        Reason.LINK,
        None,
    )
    assert (tie.anchor, tie.reason, tie.name) == ("h-1", Reason.LINK, None)
    assert tie.path == "Heading"


@pytest.mark.django_db
def test_mention_excerpt_uses_the_cited_name_after_a_shared_word(tmp_path: Path) -> None:
    opening = "Phong cảnh núi rừng trải dài đến tận chân trời. " * 7
    pages = _scan(
        tmp_path,
        {
            "Lam Phong.md": "---\naliases: [Tiểu Phong]\n---",
            f"{FOLDER}/One.md": _chapter("1", f"# Here\n{opening}Cậu bé tên Tiểu Phong bước vào."),
        },
    )

    [appearance] = lookup_page(pages["Lam Phong"].pk, mode=PUBLIC).appearances

    assert appearance.reason == Reason.NAME
    assert appearance.name == "Tiểu Phong"
    assert "Tiểu Phong" in appearance.excerpt


@pytest.mark.django_db
def test_ambiguous_non_embed_is_possible_and_excerpt_falls_back_without_a_name(
    tmp_path: Path,
) -> None:
    opening = "A winding trail crosses the valley. " * 8
    pages = _scan(
        tmp_path,
        {
            "North/Star.md": "",
            "South/Star.md": "",
            f"{FOLDER}/One.md": _chapter("1", f"# Here\n{opening}[[Star|A figure]]"),
        },
    )
    link = PageLink.objects.get(page=pages["One"])
    assert link.status == LinkStatus.AMBIGUOUS
    assert not link.embed
    assert link.target_page_id is not None

    result = lookup_page(link.target_page_id, mode=PUBLIC)
    assert result.first is None
    assert result.appearances == []
    [appearance] = result.possible

    assert appearance.reason == Reason.LINK
    assert appearance.name is None
    assert appearance.excerpt == opening[:200] + "…"


@pytest.mark.django_db
def test_link_evidence_survives_when_its_heading_has_no_chunk(tmp_path: Path) -> None:
    pages = _scan(tmp_path, {"Star.md": "", f"{FOLDER}/One.md": _chapter("1", "# Here\n[[Star]]")})
    Chunk.objects.filter(page_id=pages["One"].pk, heading=1).delete()

    [appearance] = lookup_page(pages["Star"].pk, mode=PUBLIC).appearances

    assert (appearance.anchor, appearance.path, appearance.reason, appearance.excerpt) == (
        "h-1",
        "",
        Reason.LINK,
        "",
    )


@pytest.mark.django_db
def test_private_chunk_does_not_create_public_mention_or_excerpt(tmp_path: Path) -> None:
    pages = _scan(
        tmp_path,
        {"Star.md": "", f"{FOLDER}/One.md": _chapter("1", "# Here\nCANARY-PRIVATE mentions Star")},
    )
    Chunk.objects.filter(page_id=pages["One"].pk, heading=1).update(sensitivity=Sensitivity.PRIVATE)
    page_id = pages["Star"].pk

    public = lookup_page(page_id, mode=PUBLIC)
    assert public.has_chapters
    assert public.first is None
    [appearance] = lookup_page(page_id, mode=PRIVATE).appearances
    assert appearance.excerpt == "CANARY-PRIVATE mentions Star"


@pytest.mark.django_db
def test_hidden_chapters_do_not_affect_public_counts_or_skipped_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sources,
        "configured",
        lambda: (
            Source("public-test", "Fixture", None, Sensitivity.PUBLIC),
            Source("ideaverse", "Fixture", None, Sensitivity.PRIVATE),
        ),
    )
    public = _scan(tmp_path / "public", {"Star.md": ""}, source="public-test")["Star"]
    _scan(
        tmp_path / "hidden",
        {
            f"{FOLDER}/CANARY-PRIVATE chapter.md": _chapter("1", "Star"),
            f"{FOLDER}/CANARY-PRIVATE skipped.md": _chapter("Extra", "Star"),
        },
    )

    result = lookup_page(public.pk, mode=PUBLIC)
    assert not result.has_chapters
    assert result.appearances == []
    assert result.skipped == []

    unlocked = lookup_page(public.pk, mode=PRIVATE)
    assert unlocked.has_chapters
    assert [row.title for row in unlocked.appearances] == ["CANARY-PRIVATE chapter"]
    assert [row.title for row in unlocked.skipped] == ["CANARY-PRIVATE skipped"]


@pytest.fixture
def walk_through(tmp_path: Path, settings: Settings) -> dict[str, Page]:
    settings.IDEAVERSE_DIR = tmp_path
    return _scan(
        tmp_path,
        {
            "Lam Phong.md": "---\naliases: [Tiểu Phong]\n---\n[[Linh Văn]] [[Bạch Lão]]",
            "Bạch Lão.md": "[[Lam Phong]]",
            "Resources/Linh Văn.md": "",
            f"{FOLDER}/Chương 1.md": _chapter("1", "[[Bạch Lão|Người qua đường]]."),
            f"{FOLDER}/Chương 2.md": _chapter("2", "# Gặp gỡ\nCậu bé tên Tiểu Phong bước vào."),
            f"{FOLDER}/Chương 2.5.md": _chapter("2.5", "lam phong, ở đây."),
            f"{FOLDER}/Chương 3.md": _chapter("3", "[[Lam Phong]]"),
            f"{FOLDER}/Ngoại truyện.md": _chapter("Ngoại truyện", "Tiểu Phong"),
        },
    )


@pytest.mark.django_db
def test_lookup_api_returns_appearances_related_and_skipped(walk_through: dict[str, Page]) -> None:
    client = make_owner_client()
    pages = walk_through

    response = client.get(_api(pages["Lam Phong"].pk))

    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    data = response.json()
    assert set(data) == {
        "names",
        "first",
        "appearances",
        "possible",
        "has_chapters",
        "skipped",
        "related",
    }
    assert data["possible"] == []
    assert data["names"] == ["Lam Phong", "Tiểu Phong"]
    assert data["has_chapters"] is True
    assert (
        data["first"]
        == data["appearances"][0]
        == {
            "page_id": str(pages["Chương 2"].pk),
            "title": "Chương 2",
            "chapter": "2",
            "heading": 1,
            "anchor": "h-1",
            "path": "Gặp gỡ",
            "reason": "name",
            "name": "Tiểu Phong",
            "excerpt": "Cậu bé tên Tiểu Phong bước vào.",
        }
    )
    assert [row["chapter"] for row in data["appearances"]] == ["2", "2.5", "3"]
    assert data["appearances"][-1]["anchor"] is None
    assert data["skipped"] == [{"id": str(pages["Ngoại truyện"].pk), "title": "Ngoại truyện"}]
    assert [(row["title"], row["direction"], row["location"]) for row in data["related"]] == [
        ("Bạch Lão", "both", "Ideaverse"),
        ("Chương 3", "in", "Ideaverse / CORE / Cốt Truyện"),
        ("Linh Văn", "out", "Ideaverse / Resources"),
    ]


@pytest.mark.django_db
def test_lookup_api_hides_private_page_and_reuses_reader_error(tmp_path: Path) -> None:
    client = make_owner_client()
    [page] = _scan(tmp_path, {"CANARY-PRIVATE.md": ""}, source="unknown-source").values()
    with pytest.raises(PageNotFound):
        lookup_page(page.pk, mode=PUBLIC)
    for page_id in (page.pk, new_id()):
        response = client.get(_api(page_id))
        assert response.status_code == 404
        assert response.json() == {"detail": "Không tìm thấy."}
    unlock(client)
    assert client.get(_api(page.pk)).json()["names"] == ["CANARY-PRIVATE"]


@pytest.mark.django_db
def test_lookup_openapi_uses_unique_components_and_reader_error() -> None:
    schema = make_owner_client().get("/api/openapi.json").json()
    responses = schema["paths"]["/api/assistant/pages/{page_id}/lookup"]["get"]["responses"]
    assert responses["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/LookupOut",
    }
    assert responses["404"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorOut",
    }
    props = schema["components"]["schemas"]["LookupOut"]["properties"]
    for field, component in (
        ("skipped", "PageRefOut"),
        ("appearances", "AppearanceOut"),
        ("possible", "AppearanceOut"),
        ("related", "RelatedPageOut"),
    ):
        assert props[field]["items"] == {"$ref": f"#/components/schemas/{component}"}


@pytest.mark.django_db
def test_reader_and_lookup_admin_walk_through(walk_through: dict[str, Page]) -> None:
    client = make_owner_client()
    unlock(client)
    pages = walk_through
    page_id = pages["Lam Phong"].pk
    read = client.get(f"{READ}{page_id}").content.decode()
    assert f'href="{_admin(page_id)}">Tra cứu trang này</a>' in read
    assert 'class="reader-location">Ideaverse</p>' in read

    response = client.get(_admin(page_id))

    assert response.status_code == 200
    html = response.content.decode()
    assert "<title>Đọc vault</title>" in html
    assert f'Tra cứu: <a href="{READ}{page_id}">Lam Phong</a>' in html
    assert 'class="reader-location">Ideaverse</p>' in html
    assert 'aria-label="Cây thư mục"' in html
    assert "Tên dùng để tìm: Lam Phong, Tiểu Phong." in html
    assert "Xuất hiện lần đầu trong Cốt Truyện" in html
    assert "Gặp gỡ" in html
    assert "Nhắc tên “Tiểu Phong”" in html
    assert "Cậu bé tên Tiểu Phong bước vào." in html
    assert "Có trong 3 chương" in html
    chapter_positions = []
    for chapter, anchor in (("2", "#h-1"), ("2.5", ""), ("3", "")):
        title = f"Chương {chapter}"
        url = f"{READ}{pages[title].pk}{anchor}"
        chapter_positions.append(
            html.index(f'<li><a href="{url}">Chương {chapter} · {title}</a></li>')
        )
    first, decimal, last = chapter_positions
    assert first < decimal < last
    assert "Trang liên quan (một bước): 3 trang" in html
    for title, location, direction in (
        ("Bạch Lão", "Ideaverse", "hai chiều"),
        ("Chương 3", "Ideaverse / CORE / Cốt Truyện", "liên kết về trang này"),
        ("Linh Văn", "Ideaverse / Resources", "trang này liên kết tới"),
    ):
        link = f'href="{READ}{pages[title].pk}">{title}</a> · {location} · {direction}</li>'
        assert link in html
    assert "1 trang trong CORE/Cốt Truyện có chapter không phải số nên không được tính:" in html
    assert f'href="{READ}{pages["Ngoại truyện"].pk}">Ngoại truyện</a>' in html

    absent = client.get(_admin(pages["Linh Văn"].pk)).content.decode()
    assert (
        "Chưa thấy trang này trong chương nào. Một chương được tính khi có liên kết tới "
        "trang này, hoặc nhắc tên trang hay một tên trong aliases của nó."
    ) in absent
    linked = client.get(_admin(pages["Bạch Lão"].pk)).content.decode()
    assert "Có liên kết tới trang này" in linked


@pytest.mark.django_db
def test_lookup_of_only_chapter_counts_it_without_reporting_self_appearance(tmp_path: Path) -> None:
    pages = _scan(tmp_path, {f"{FOLDER}/One.md": _chapter("1", "One opens the story.")})
    page_id = pages["One"].pk
    client = make_owner_client()

    api = client.get(_api(page_id))
    unlock(client)
    admin = client.get(_admin(page_id))

    assert api.status_code == 200
    assert api.json()["has_chapters"] is True
    assert api.json()["appearances"] == []
    assert api.json()["skipped"] == []
    assert admin.status_code == 200
    assert "Chưa thấy trang này trong chương nào." in admin.content.decode()


@pytest.mark.django_db
def test_lookup_of_invalid_chapter_does_not_list_it_as_skipped(tmp_path: Path) -> None:
    pages = _scan(tmp_path, {f"{FOLDER}/Extra.md": _chapter("Extra", "An extra story.")})

    result = lookup_page(pages["Extra"].pk, mode=PUBLIC)

    assert not result.has_chapters
    assert result.skipped == []


@pytest.mark.django_db
def test_admin_no_chapters_no_names_and_escaped_written_forms(tmp_path: Path) -> None:
    client = make_owner_client()
    unlock(client)
    pages = _scan(tmp_path, {"X.md": "", "Stone & Wind.md": '---\naliases: ["<script>"]\n---'})

    empty = client.get(_admin(pages["X"].pk)).content.decode()
    assert "Tên dùng để tìm:" not in empty
    assert "Có trong " not in empty
    assert "Không có trang liên quan." in empty
    assert (
        "Chưa có chương nào. Tạo trang trong CORE/Cốt Truyện có thuộc tính chapter là số "
        "(ví dụ chapter: 3), rồi bấm “Quét lại Ideaverse”."
    ) in empty
    escaped = client.get(_admin(pages["Stone & Wind"].pk)).content.decode()
    assert "Tên dùng để tìm: Stone &amp; Wind, &lt;script&gt;." in escaped


@pytest.mark.django_db
def test_lookup_admin_get_only_requires_pin_and_shows_reader_text_for_gone_page() -> None:
    client = make_owner_client()
    url = _admin(new_id())

    locked = client.get(url)
    assert locked.status_code == 302
    assert locked.headers["Location"].startswith("/privacy/unlock/")
    unlock(client)
    assert client.post(url).status_code == 405
    gone = client.get(url)
    assert gone.status_code == 404
    assert (
        "Không có trang này nữa (có thể đã đổi tên hoặc xoá trong Obsidian). "
        "Chọn trang ở cây bên trái."
    ) in gone.content.decode()


@pytest.mark.django_db
def test_shared_title_separates_certain_and_possible_appearances_across_pages_api_and_admin(
    tmp_path: Path, settings: Settings
) -> None:
    settings.IDEAVERSE_DIR = tmp_path
    _scan(
        tmp_path,
        {
            "North/Star.md": "",
            "South/Star.md": "",
            f"{FOLDER}/Ch1.md": _chapter("1", "[[Star]] arrives."),
            f"{FOLDER}/Ch4.md": _chapter("4", "[[North/Star|Northern]] speaks."),
        },
    )
    north = Page.objects.get(path="North/Star.md")
    south = Page.objects.get(path="South/Star.md")
    ch1 = Page.objects.get(path=f"{FOLDER}/Ch1.md")
    ch4 = Page.objects.get(path=f"{FOLDER}/Ch4.md")

    north_lookup = lookup_page(north.pk, mode=PUBLIC)
    assert north_lookup.first is not None
    assert (north_lookup.first.page_id, north_lookup.first.chapter, north_lookup.first.reason) == (
        ch4.pk,
        "4",
        Reason.LINK,
    )
    assert [row.page_id for row in north_lookup.appearances] == [ch4.pk]
    assert [(row.page_id, row.reason) for row in north_lookup.possible] == [(ch1.pk, Reason.LINK)]

    south_lookup = lookup_page(south.pk, mode=PUBLIC)
    assert south_lookup.first is None
    assert south_lookup.appearances == []
    assert [(row.page_id, row.reason, row.name) for row in south_lookup.possible] == [
        (ch1.pk, Reason.NAME, "Star")
    ]

    client = make_owner_client()
    north_api = client.get(_api(north.pk)).json()
    assert north_api["first"]["chapter"] == "4"
    assert [row["chapter"] for row in north_api["appearances"]] == ["4"]
    assert [row["chapter"] for row in north_api["possible"]] == ["1"]

    south_api = client.get(_api(south.pk)).json()
    assert south_api["first"] is None
    assert south_api["appearances"] == []
    assert [row["chapter"] for row in south_api["possible"]] == ["1"]

    unlock(client)
    north_html = client.get(_admin(north.pk)).content.decode()
    assert "Chương 4 · Ch4" in north_html
    assert "Có trong 1 chương" in north_html
    assert "Có thể có trong 1 chương khác" in north_html
    assert "Có liên kết tới một tên mà nhiều trang cùng có" in north_html
    assert (
        "Tên này có ở nhiều trang nên chưa rõ chương nói tới trang nào. "
        "Để chắc chắn, ghi link kèm thư mục, ví dụ [[Nhân Vật/Lam Phong]]."
    ) in north_html

    south_html = client.get(_admin(south.pk)).content.decode()
    assert "Chưa chắc trang này có trong chương nào: xem các chương có thể ở dưới." in south_html
    assert "Chưa thấy trang này trong chương nào." not in south_html
    assert "Có trong " not in south_html
    assert "Có thể có trong 1 chương khác" in south_html
    assert "Nhắc tên “Star”, tên này nhiều trang cùng có" in south_html


@pytest.mark.django_db
def test_bare_folder_link_makes_target_certain_and_never_certain_for_namesake(
    tmp_path: Path,
) -> None:
    _scan(
        tmp_path,
        {
            "North/Star.md": "",
            "South/Star.md": "",
            f"{FOLDER}/Ch1.md": _chapter("1", "[[Star]] arrives."),
            f"{FOLDER}/Ch4.md": _chapter("4", "[[North/Star]] speaks."),
        },
    )
    north = Page.objects.get(path="North/Star.md")
    south = Page.objects.get(path="South/Star.md")
    ch1 = Page.objects.get(path=f"{FOLDER}/Ch1.md")
    ch4 = Page.objects.get(path=f"{FOLDER}/Ch4.md")

    north_lookup = lookup_page(north.pk, mode=PUBLIC)
    assert north_lookup.first is not None
    assert [row.page_id for row in north_lookup.appearances] == [ch4.pk]
    assert [row.page_id for row in north_lookup.possible] == [ch1.pk]

    # Bare [[North/Star]] renders as "North/Star" in chunk text, whose normalized text contains
    # the shared word "star"; South still has no certain appearance.
    south_lookup = lookup_page(south.pk, mode=PUBLIC)
    assert south_lookup.first is None
    assert south_lookup.appearances == []
    assert [row.page_id for row in south_lookup.possible] == [ch1.pk, ch4.pk]


@pytest.mark.django_db
def test_shared_alias_certain_after_possible_ambiguous_missing_heading_and_hidden_namesake(
    tmp_path: Path,
) -> None:
    _scan(
        tmp_path / "public",
        {
            "North/Star.md": "---\naliases: [Bright, Beacon]\n---",
            "South/Star.md": "---\naliases: [Bright]\n---",
            "Unique.md": "",
            f"{FOLDER}/AliasOnly.md": _chapter("1", "Bright shines here."),
            f"{FOLDER}/PossibleThenCertain.md": _chapter(
                "2", "# First\n[[Star|A figure]]\n# Second\nBeacon calls out."
            ),
            f"{FOLDER}/MissingHeading.md": _chapter("3", "[[Star#Gone|Figure]] [[Unique#Gone]]"),
            f"{FOLDER}/CertainLinkAfterPossible.md": _chapter(
                "4", "# One\n[[Star|Shadow]]\n# Two\n[[North/Star|Real]]"
            ),
            f"{FOLDER}/HiddenNamesakeChapter.md": _chapter("5", "Unique appears here."),
        },
    )
    # A hidden source with a namesake must not mark Unique as shared in PUBLIC mode.
    _scan(
        tmp_path / "hidden",
        {"Other/Unique.md": "---\naliases: [CANARY-PRIVATE]\n---"},
        source="unknown-source",
    )
    north = Page.objects.get(path="North/Star.md")
    unique = Page.objects.get(path="Unique.md")

    north_lookup = lookup_page(north.pk, mode=PUBLIC)
    assert [
        (row.chapter, row.heading, row.reason, row.name) for row in north_lookup.appearances
    ] == [
        ("2", 2, Reason.NAME, "Beacon"),
        ("4", 2, Reason.LINK, None),
    ]
    assert [(row.chapter, row.reason, row.name) for row in north_lookup.possible] == [
        ("1", Reason.NAME, "Bright"),
        ("3", Reason.LINK, None),
    ]
    missing_link = PageLink.objects.get(page__path=f"{FOLDER}/MissingHeading.md", target="Star")
    assert missing_link.status == LinkStatus.MISSING_HEADING

    unique_lookup = lookup_page(unique.pk, mode=PUBLIC)
    assert [(row.chapter, row.reason) for row in unique_lookup.appearances] == [
        ("3", Reason.LINK),
        ("5", Reason.NAME),
    ]
    assert unique_lookup.possible == []
