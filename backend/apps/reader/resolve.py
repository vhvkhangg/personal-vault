"""Resolve vault link destinations against the indexed paths and heading keys."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from unicodedata import normalize

from apps.reader.models import LinkStatus
from shared.markdown import heading_key


@dataclass(frozen=True)
class PageRef:
    path: str
    headings: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class LinkRef:
    page_path: str
    target: str
    heading: str
    markdown: bool


@dataclass(frozen=True)
class Resolution:
    status: LinkStatus
    target_path: str | None = None
    heading_order: int | None = None


def _key(path: str) -> str:
    return normalize("NFC", path).casefold()


class _Paths:
    def __init__(self, paths: Iterable[tuple[str, str]]) -> None:
        self.full: dict[str, list[str]] = defaultdict(list)
        self.suffix: dict[str, list[str]] = defaultdict(list)
        self.name: dict[str, list[str]] = defaultdict(list)
        # A ranked list also gives a deterministic fallback when there is no local match.
        for path, key in sorted(paths, key=lambda item: (len(item[0]), _key(item[0]), item[0])):
            self.full[key].append(path)
            parts = key.split("/")
            self.name[parts[-1]].append(path)
            for start in range(1, len(parts) - 1):
                self.suffix["/".join(parts[start:])].append(path)

    def match(self, target: str) -> Sequence[str]:
        if "/" in target:
            return self.full.get(target) or self.suffix.get(target) or ()
        return self.name.get(target, ())


def _relative(target: str, folder: str) -> str | None:
    parts = folder.split("/") if folder and not target.startswith("/") else []
    for part in target.split("/"):
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part and part != ".":
            parts.append(part)
    return "/".join(parts)


def _matches(index: _Paths, target: str, exact: Sequence[str]) -> Sequence[str]:
    for path in exact:
        if matches := index.full.get(path):
            return matches
    return index.match(target)


def _page_resolution(
    path: str, heading: str, headings: dict[str, int], status: LinkStatus
) -> Resolution:
    if not heading:
        return Resolution(status, path)
    order = headings.get(heading_key(heading))
    if order is None:
        return Resolution(LinkStatus.MISSING_HEADING, path)
    return Resolution(status, path, order)


def _resolve(
    link: LinkRef, pages: _Paths, others: _Paths, headings: dict[str, dict[str, int]]
) -> Resolution:
    if not link.target:
        return _page_resolution(
            link.page_path, link.heading, headings[link.page_path], LinkStatus.OK
        )

    folder = _key(link.page_path.rpartition("/")[0])
    target = _key(link.target).removeprefix("./")
    exact: list[str] = []
    if link.markdown:
        relative = _relative(target, folder)
        if relative is None or not relative:
            return Resolution(LinkStatus.MISSING_PAGE)
        exact.append(relative)
        root = _relative(target, "")
        if root is not None and root != relative:
            exact.append(root)

    matches = _matches(pages, target.removesuffix(".md"), [p.removesuffix(".md") for p in exact])
    if not matches:
        if _matches(others, target, exact):
            return Resolution(LinkStatus.OTHER_FILE)
        return Resolution(LinkStatus.MISSING_PAGE)
    local = [path for path in matches if _key(path.rpartition("/")[0]) == folder]
    chosen = local[0] if len(local) == 1 else matches[0]
    status = LinkStatus.OK if len(matches) == 1 else LinkStatus.AMBIGUOUS
    return _page_resolution(chosen, link.heading, headings[chosen], status)


def resolve_links(
    pages: Sequence[PageRef], other_files: Sequence[str], links: Iterable[LinkRef]
) -> list[Resolution]:
    page_paths = _Paths((page.path, _key(page.path).removesuffix(".md")) for page in pages)
    other_paths = _Paths((path, _key(path)) for path in other_files)
    # An ordinary link to a repeated heading opens the first occurrence.
    headings = {page.path: {key: order for order, key in reversed(page.headings)} for page in pages}
    return [_resolve(link, page_paths, other_paths, headings) for link in links]
