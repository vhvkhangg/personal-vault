from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.test import Client

from apps.reader import sources
from apps.reader.models import LinkStatus, Page, PageLink
from apps.reader.services import scan_source
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 15, 2, 30, tzinfo=UTC)


@pytest.fixture
def pages(tmp_path: Path) -> tuple[Page, Page]:
    public_root = tmp_path / "public"
    public_root.mkdir()
    for folder in ("Đá", "Dune"):
        (public_root / folder).mkdir()
        (public_root / folder / "Child.md").touch()
    (public_root / "Main.md").write_text(
        "---\naliases: [Sample]\n---\n# One\n## Two\n[[#One]]", encoding="utf-8"
    )
    (public_root / "Incoming.md").write_text("[[Main]] and [[Main#Two]]", encoding="utf-8")
    scan_source(sources.Source("ideaverse", "Ideaverse", public_root, Sensitivity.PUBLIC), now=NOW)
    private_root = tmp_path / "private"
    private_root.mkdir()
    (private_root / "CANARY-PRIVATE.md").write_text("# CANARY-PRIVATE", encoding="utf-8")
    scan_source(
        sources.Source("z-unknown", "Unused label", private_root, Sensitivity.PRIVATE), now=NOW
    )
    scan_source(
        sources.Source("a-unknown", "Unused label", private_root, Sensitivity.PRIVATE), now=NOW
    )
    main = Page.objects.get(path="Main.md")
    hidden = Page.objects.get(source="z-unknown")
    Page.objects.filter(pk=hidden.pk).update(position=100)
    # Future cross-source incoming links must still be filtered at both ends.
    PageLink.objects.create(
        page=hidden,
        target_page=main,
        order=1,
        line=1,
        target="Main",
        status=LinkStatus.OK,
        embed=False,
        markdown=False,
    )
    return main, hidden


@pytest.mark.parametrize(
    ("mode", "keys"),
    [
        (PrivacyMode.PUBLIC, {"ideaverse"}),
        (PrivacyMode.PRIVATE, {"ideaverse", "a-unknown", "z-unknown"}),
        (None, {"ideaverse"}),
        ("PRIVATE", {"ideaverse"}),
    ],
)
def test_visible_pages_fail_closed_for_unknown_source_or_mode(
    pages: tuple[Page, Page], mode: PrivacyMode, keys: set[str]
) -> None:
    from apps.reader import selectors

    assert sources.sensitivity_of("ideaverse") is Sensitivity.PUBLIC
    assert sources.sensitivity_of("z-unknown") is Sensitivity.PRIVATE
    assert set(selectors.visible_pages(mode=mode).values_list("source", flat=True)) == keys


def test_hidden_and_missing_page_raise_the_same_error(pages: tuple[Page, Page]) -> None:
    from apps.reader import selectors

    for page_id in (pages[1].pk, new_id()):
        with pytest.raises(selectors.PageNotFound):
            selectors.get_page(page_id, mode=PrivacyMode.PUBLIC)


def test_configured_private_source_is_visible_only_in_private_mode(
    pages: tuple[Page, Page], monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.reader import selectors

    public, private = pages
    configured = (
        *sources.configured(),
        sources.Source(private.source, "Fixture", None, Sensitivity.PRIVATE),
    )
    monkeypatch.setattr(sources, "configured", lambda: configured)

    assert set(
        selectors.visible_pages(mode=PrivacyMode.PUBLIC).values_list("source", flat=True)
    ) == {public.source}
    assert selectors.visible_pages(mode=PrivacyMode.PRIVATE).filter(pk=private.pk).exists()


def test_page_selector_returns_a_tuple_of_ordered_headings(pages: tuple[Page, Page]) -> None:
    from apps.reader import selectors

    main, _ = pages
    page, headings = selectors.get_page(main.pk, mode=PrivacyMode.PUBLIC)

    assert page == main
    assert isinstance(headings, tuple)
    assert [(heading.order, heading.text) for heading in headings] == [(1, "One"), (2, "Two")]


def test_get_page_returns_no_headings_if_page_is_hidden_after_first_query(
    pages: tuple[Page, Page],
) -> None:
    from collections.abc import Callable
    from typing import Any

    from django.db import connection

    from apps.reader import selectors

    main, _ = pages
    hid = False

    def hide_after_first(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal hid
        result = execute(sql, params, many, context)
        if not hid:
            hid = True
            Page.objects.filter(pk=main.pk).update(source="z-unknown")
        return result

    with connection.execute_wrapper(hide_after_first):
        _, headings = selectors.get_page(main.pk, mode=PrivacyMode.PUBLIC)

    assert hid
    assert headings == ()


def test_api_tree_orders_folders_pages_and_sources(pages: tuple[Page, Page]) -> None:
    client = make_owner_client()
    response = client.get("/api/reader/tree")

    assert response.status_code == 200
    [source] = response.json()["sources"]
    assert source["key"] == "ideaverse"
    assert source["label"] == "Ideaverse"
    assert [folder["name"] for folder in source["folders"]] == ["Dune", "Đá"]
    assert [page["title"] for page in source["pages"]] == ["Incoming", "Main"]
    assert source["pages"][1] == {"id": str(pages[0].pk), "title": "Main"}
    assert source["folders"][0]["folders"] == []
    assert source["folders"][0]["pages"][0]["title"] == "Child"

    unlock(client)
    private_tree = client.get("/api/reader/tree").json()["sources"]
    assert [(row["key"], row["label"]) for row in private_tree] == [
        ("ideaverse", "Ideaverse"),
        ("a-unknown", "a-unknown"),
        ("z-unknown", "z-unknown"),
    ]


def test_tree_leaves_out_configured_sources_with_no_visible_pages() -> None:
    assert make_owner_client().get("/api/reader/tree").json() == {"sources": []}


def test_api_page_shape_and_backlinks_filter_before_counting(pages: tuple[Page, Page]) -> None:
    client = make_owner_client()
    main, hidden = pages
    url = f"/api/reader/pages/{main.pk}"
    response = client.get(url)

    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    data = response.json()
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
            }
        ],
    }
    assert '<h1 id="h-1">One</h1>' in data["html"]

    unlock(client)
    assert client.get(url).json()["backlinks"] == [
        *data["backlinks"],
        {
            "page_id": str(hidden.pk),
            "title": "CANARY-PRIVATE",
            "folder": "",
            "count": 1,
        },
    ]


def test_api_hidden_detail_matches_missing_and_requires_login(pages: tuple[Page, Page]) -> None:
    client = make_owner_client()
    url = f"/api/reader/pages/{pages[1].pk}"
    for path in (url, f"/api/reader/pages/{new_id()}"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.json() == {"detail": "Không tìm thấy."}
    assert Client().get(url).status_code == 401

    unlock(client)
    assert client.get(url).json()["title"] == "CANARY-PRIVATE"


def test_reader_openapi_exposes_both_paths_and_the_fixed_error_shape() -> None:
    schema = make_owner_client().get("/api/openapi.json").json()
    assert "200" in schema["paths"]["/api/reader/tree"]["get"]["responses"]
    response = schema["paths"]["/api/reader/pages/{page_id}"]["get"]["responses"]["404"]
    assert response["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorOut"
    }
