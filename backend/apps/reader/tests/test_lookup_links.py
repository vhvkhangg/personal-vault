from datetime import UTC, datetime
from pathlib import Path

import pytest

from apps.reader import selectors, sources
from apps.reader.models import LinkStatus, Page, PageLink
from apps.reader.services import scan_source
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 16, tzinfo=UTC)


@pytest.fixture
def page(tmp_path: Path) -> Page:
    for title, text in {
        "Main": "[[Out]] [[Both]] [[Out]] [[Main]] [[Missing]]",
        "Out": "",
        "Both": "# One\n[[Main]]\n## Two\n[[Main]]",
        "In": "[[Main]]\n# One\n[[Main]]",
    }.items():
        (tmp_path / f"{title}.md").write_text(text, encoding="utf-8")
    scan_source(sources.Source("ideaverse", "Ideaverse", tmp_path, Sensitivity.PUBLIC), now=NOW)
    return Page.objects.get(title="Main")


def test_related_pages_deduplicate_resolved_links_and_order_by_position_then_id(page: Page) -> None:
    from apps.reader.selectors import LinkDirection, related_pages

    both = Page.objects.get(title="Both")
    out = Page.objects.get(title="Out")
    incoming = Page.objects.get(title="In")
    Page.objects.filter(pk__in=[both.pk, out.pk]).update(position=1)
    Page.objects.filter(pk=incoming.pk).update(position=2)

    rows = related_pages(page, mode=PrivacyMode.PUBLIC)

    expected = {
        both.pk: LinkDirection.BOTH,
        out.pk: LinkDirection.OUT,
        incoming.pk: LinkDirection.IN,
    }
    assert [(row.page_id, row.direction) for row in rows] == [
        *((pk, expected[pk]) for pk in sorted((both.pk, out.pk))),
        (incoming.pk, LinkDirection.IN),
    ]
    assert [(row.title, row.location) for row in rows] == [
        ({both.pk: "Both", out.pk: "Out", incoming.pk: "In"}[row.page_id], "Ideaverse")
        for row in rows
    ]


def test_link_sections_use_earliest_line_and_last_heading_at_or_before_it(page: Page) -> None:
    both = Page.objects.get(title="Both")
    incoming = Page.objects.get(title="In")
    # Deliberately reverse the link line order and make the first one share heading 1's line.
    PageLink.objects.filter(page=both, order=1).update(line=4)
    PageLink.objects.filter(page=both, order=2).update(line=1)

    assert selectors.link_sections(page, mode=PrivacyMode.PUBLIC) == {
        both.pk: [selectors.LinkSection(1, LinkStatus.OK)],
        incoming.pk: [selectors.LinkSection(None, LinkStatus.OK)],
    }


def test_link_sections_keep_earliest_section_per_link_status(tmp_path: Path) -> None:
    for path, text in {
        "North/Star.md": "",
        "South/Star.md": "",
        "Chapter.md": (
            "# One\n[[Star]]\n## Two\n[[Star#Gone]]\n"
            "## Three\n[[North/Star]]\n## Four\n[[North/Star]]"
        ),
    }.items():
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    scan_source(sources.Source("ideaverse", "Ideaverse", tmp_path, Sensitivity.PUBLIC), now=NOW)
    north = Page.objects.get(path="North/Star.md")
    chapter = Page.objects.get(path="Chapter.md")

    assert selectors.link_sections(north, mode=PrivacyMode.PUBLIC) == {
        chapter.pk: [
            selectors.LinkSection(1, LinkStatus.AMBIGUOUS),
            selectors.LinkSection(2, LinkStatus.MISSING_HEADING),
            selectors.LinkSection(3, LinkStatus.OK),
        ]
    }


@pytest.mark.parametrize("mode", list(PrivacyMode))
@pytest.mark.parametrize("source", ["ideaverse", "unknown-source"])
def test_link_selectors_require_visibility_of_both_ends(
    page: Page, mode: PrivacyMode, source: str
) -> None:
    other = Page.objects.create(
        source=source,
        path="Other.md",
        title="CANARY-PRIVATE Other" if source != "ideaverse" else "Other",
        folder="Folder/Nested",
        position=1,
        size=0,
        modified_at=NOW,
        scanned_at=NOW,
    )
    for origin, target in ((page, other), (other, page)):
        PageLink.objects.create(
            page=origin,
            target_page=target,
            order=10,
            line=1,
            target=target.title,
            status=LinkStatus.OK,
            embed=False,
            markdown=False,
        )

    visible = mode is PrivacyMode.PRIVATE or source == "ideaverse"
    related = [row for row in selectors.related_pages(page, mode=mode) if row.page_id == other.pk]
    sections = selectors.link_sections(page, mode=mode)
    assert (other.pk in sections) is visible
    if visible:
        [row] = related
        label = "Ideaverse" if source == "ideaverse" else source
        assert (row.title, row.location, row.direction) == (
            other.title,
            f"{label} / Folder / Nested",
            "both",
        )
        assert selectors.link_sections(other, mode=mode) == {
            page.pk: [selectors.LinkSection(None, LinkStatus.OK)]
        }
    else:
        assert related == []
        assert selectors.related_pages(other, mode=mode) == []
        assert selectors.link_sections(other, mode=mode) == {}


@pytest.mark.parametrize(("folder", "location"), [("", "Ideaverse"), ("A/B", "Ideaverse / A / B")])
def test_location_includes_the_source_label_and_folder_segments(folder: str, location: str) -> None:
    assert sources.location_of("ideaverse", folder) == location
