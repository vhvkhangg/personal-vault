import pytest

from apps.reader.models import LinkStatus
from apps.reader.resolve import LinkRef, PageRef, Resolution, resolve_links

PAGES = (
    PageRef("Lore/Đời/Chronicle.md", ((1, "mở đầu"), (2, "sau : đó"))),
    PageRef("Lore/Đời/Map.md", ()),
    PageRef("Lore/Map.md", ()),
    PageRef("Map.md", ((1, "south"), (2, "south"))),
    PageRef("Deep/Long/Draft.md", ()),
    PageRef("X/Draft.md", ()),
    PageRef("Y/Draft.md", ()),
    PageRef("X/Endings.md", ()),
    PageRef("Lore/Đời/Relative.md", ()),
    PageRef("Relative.md", ()),
)
SOURCE = "Lore/Đời/Chronicle.md"
OTHER = (".hidden/Drawing.canvas", "Media/Picture.PNG", "Lore/Đời/Local.base", ".h/Hidden.MD")


@pytest.mark.parametrize(
    ("target", "heading", "markdown", "status", "path", "order"),
    [
        ("", "MỞ [ĐẦU]", False, LinkStatus.OK, SOURCE, 1),
        ("Relative.md", "", True, LinkStatus.OK, "Lore/Đời/Relative.md", None),
        ("../../Relative.md", "", True, LinkStatus.OK, "Relative.md", None),
        ("X/Endings.md", "", True, LinkStatus.OK, "X/Endings.md", None),
        ("../../../X/Endings.md", "", True, LinkStatus.MISSING_PAGE, None, None),
        ("/Map.md", "SOUTH", True, LinkStatus.OK, "Map.md", 1),
        ("./lore/đời/MAP.MD", "", False, LinkStatus.OK, "Lore/Đời/Map.md", None),
        ("Đời/Map", "", False, LinkStatus.OK, "Lore/Đời/Map.md", None),
        ("Đo\u031b\u0300i/Chronicle", "", False, LinkStatus.OK, SOURCE, None),
        ("Endings", "", False, LinkStatus.OK, "X/Endings.md", None),
        ("Map", "", False, LinkStatus.AMBIGUOUS, "Lore/Đời/Map.md", None),
        ("Draft", "", False, LinkStatus.AMBIGUOUS, "X/Draft.md", None),
        ("Map", "Gone", False, LinkStatus.MISSING_HEADING, "Lore/Đời/Map.md", None),
        ("Drawing.canvas", "", False, LinkStatus.OTHER_FILE, None, None),
        ("Media/picture.png", "", False, LinkStatus.OTHER_FILE, None, None),
        ("Local.base", "", True, LinkStatus.OTHER_FILE, None, None),
        ("Hidden.md", "", False, LinkStatus.OTHER_FILE, None, None),
        ("Gone.md", "", False, LinkStatus.MISSING_PAGE, None, None),
    ],
)
def test_resolves_vault_links_and_reports_their_status(
    target: str,
    heading: str,
    markdown: bool,
    status: LinkStatus,
    path: str | None,
    order: int | None,
) -> None:
    assert resolve_links(PAGES, OTHER, [LinkRef(SOURCE, target, heading, markdown)]) == [
        Resolution(status, path, order)
    ]
