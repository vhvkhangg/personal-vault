from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.test import Client

from apps.reader import selectors, sources
from apps.reader.models import LinkStatus, Page, PageLink
from apps.reader.services import scan_source
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 15, 2, 30, tzinfo=UTC)


@pytest.fixture
def pages(tmp_path: Path) -> tuple[Page, Page]:
    """A page of the vault, and one of a source no longer configured that links to it."""
    vault = tmp_path / "vault"
    vault.mkdir()
    for folder in ("Đá", "Dune"):
        (vault / folder).mkdir()
        (vault / folder / "Child.md").touch()
    (vault / "Main.md").write_text(
        "---\naliases: [Sample]\n---\n# One\n## Two\n[[#One]]", encoding="utf-8"
    )
    (vault / "Incoming.md").write_text("[[Main]] and [[Main#Two]]", encoding="utf-8")
    scan_source(sources.Source("ideaverse", "Ideaverse", vault), now=NOW)
    old_root = tmp_path / "old"
    old_root.mkdir()
    (old_root / "Old page.md").write_text("# Old page", encoding="utf-8")
    for key in ("z-unknown", "a-unknown"):
        scan_source(sources.Source(key, "Unused label", old_root), now=NOW)
    main = Page.objects.get(path="Main.md")
    old = Page.objects.get(source="z-unknown")
    Page.objects.filter(pk=old.pk).update(position=100)
    PageLink.objects.create(
        page=old,
        target_page=main,
        order=1,
        line=1,
        target="Main",
        status=LinkStatus.OK,
        embed=False,
        markdown=False,
    )
    return main, old


def test_a_page_of_a_source_no_longer_configured_shows_until_the_scan_that_drops_it(
    pages: tuple[Page, Page], tmp_path: Path
) -> None:
    _, old = pages
    keys = {"ideaverse", "a-unknown", "z-unknown"}
    assert set(selectors.all_pages().values_list("source", flat=True)) == keys
    assert selectors.get_page(old.pk)[0] == old

    (tmp_path / "old" / "Old page.md").unlink()
    assert selectors.get_page(old.pk)[0] == old
    scan_source(sources.Source("z-unknown", "Unused label", tmp_path / "old"), now=NOW)
    with pytest.raises(selectors.PageNotFound):
        selectors.get_page(old.pk)


def test_page_selector_returns_a_tuple_of_ordered_headings(pages: tuple[Page, Page]) -> None:
    main, _ = pages
    page, headings = selectors.get_page(main.pk)

    assert page == main
    assert isinstance(headings, tuple)
    assert [(heading.order, heading.text) for heading in headings] == [(1, "One"), (2, "Two")]


def test_api_tree_orders_folders_pages_and_sources(pages: tuple[Page, Page]) -> None:
    client = make_owner_client()
    response = client.get("/api/reader/tree")

    assert response.status_code == 200
    rows = response.json()["sources"]
    assert [(row["key"], row["label"]) for row in rows] == [
        ("ideaverse", "Ideaverse"),
        ("a-unknown", "a-unknown"),
        ("z-unknown", "z-unknown"),
    ]
    source = rows[0]
    assert [folder["name"] for folder in source["folders"]] == ["Dune", "Đá"]
    assert [page["title"] for page in source["pages"]] == ["Incoming", "Main"]
    assert source["pages"][1] == {"id": str(pages[0].pk), "title": "Main"}
    assert source["folders"][0]["folders"] == []
    assert source["folders"][0]["pages"][0]["title"] == "Child"

    unlock(client)
    assert client.get("/api/reader/tree").json() == response.json()


def test_tree_leaves_out_configured_sources_with_no_pages() -> None:
    assert make_owner_client().get("/api/reader/tree").json() == {"sources": []}


def test_api_page_shape_and_backlinks_are_the_same_with_the_pin(pages: tuple[Page, Page]) -> None:
    client = make_owner_client()
    main, old = pages
    url = f"/api/reader/pages/{main.pk}"
    response = client.get(url)

    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    data = dict(response.json())
    modified_at = datetime.fromisoformat(data.pop("modified_at"))
    assert modified_at == main.modified_at.replace(
        microsecond=main.modified_at.microsecond // 1000 * 1000
    )
    assert data == {
        "id": str(main.pk),
        "source": "ideaverse",
        "source_label": "Ideaverse",
        "title": "Main",
        "folder": "",
        "frontmatter": {"aliases": ["Sample"]},
        "problems": [],
        "html": main.html,
        "headings": [
            {"order": 1, "level": 1, "text": "One", "anchor": "h-1"},
            {"order": 2, "level": 2, "text": "Two", "anchor": "h-2"},
        ],
        "backlinks": [
            {
                "page_id": str(Page.objects.get(title="Incoming").pk),
                "title": "Incoming",
                "folder": "",
                "count": 2,
            },
            {"page_id": str(old.pk), "title": "Old page", "folder": "", "count": 1},
        ],
    }
    assert '<h1 id="h-1">One</h1>' in data["html"]

    unlock(client)
    assert client.get(url).json() == response.json()


def test_api_missing_page_is_404_and_a_page_requires_login(pages: tuple[Page, Page]) -> None:
    client = make_owner_client()
    response = client.get(f"/api/reader/pages/{new_id()}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Không tìm thấy."}

    url = f"/api/reader/pages/{pages[1].pk}"
    assert client.get(url).json()["title"] == "Old page"
    assert Client().get(url).status_code == 401


def test_reader_openapi_exposes_both_paths_and_the_fixed_error_shape() -> None:
    schema = make_owner_client().get("/api/openapi.json").json()
    assert "200" in schema["paths"]["/api/reader/tree"]["get"]["responses"]
    response = schema["paths"]["/api/reader/pages/{page_id}"]["get"]["responses"]["404"]
    assert response["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorOut"
    }
