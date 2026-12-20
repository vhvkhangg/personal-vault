"""Build and refresh the machine-local index from a vault folder."""

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import batched
from pathlib import PurePosixPath
from threading import Lock
from time import perf_counter
from uuid import UUID

from django.db import transaction

from apps.reader.adapters import MAX_PAGE_BYTES, FileInfo, LocalFolder, VaultFolder
from apps.reader.models import BROKEN_LINK_STATUSES, LinkStatus, Page, PageHeading, PageLink
from apps.reader.resolve import LinkRef, PageRef, resolve_links
from apps.reader.scan_hooks import ScannedText, hooks
from apps.reader.sources import Source, ideaverse
from shared.markdown import (
    LinkState,
    ParsedHeading,
    ParsedLink,
    ParsedPage,
    RenderLink,
    heading_key,
    parse_page,
    render_page,
)
from shared.text import grouped_integer, vietnamese_sort_key

_LOG = logging.getLogger(__name__)
_SCAN_LOCK = Lock()
_MAX_FILES = 20_000
_TOO_LARGE = "File lớn hơn 2 MB, app không đọc."
_NOT_UTF8 = "Không phải UTF-8"
_READ_ERROR = "Không đọc được file lúc quét."


def read_problem(page: Page) -> str:
    return next(
        (problem for problem in page.problems if problem in (_TOO_LARGE, _NOT_UTF8, _READ_ERROR)),
        "",
    )


class ReaderError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class SourceNotConfigured(ReaderError):
    pass


class SourceFolderMissing(ReaderError):
    pass


class TooManyFiles(ReaderError):
    pass


@dataclass(frozen=True)
class ScanResult:
    total: int
    new: int
    changed: int
    removed: int
    broken: int
    problem_pages: int

    def message(self, label: str) -> str:
        counts = (
            f"{grouped_integer(self.broken)} liên kết hỏng, "
            f"{grouped_integer(self.problem_pages)} trang có vấn đề."
        )
        if not (self.new or self.changed or self.removed):
            return f"{label}: {grouped_integer(self.total)} trang, không có gì thay đổi. {counts}"
        return (
            f"{label}: {grouped_integer(self.total)} trang "
            f"({grouped_integer(self.new)} mới, {grouped_integer(self.changed)} đổi, "
            f"{grouped_integer(self.removed)} bỏ đi). {counts}"
        )


@dataclass(frozen=True)
class _ScannedPage:
    file: FileInfo
    digest: str
    parsed: ParsedPage | None
    text: str | None = None


def _read_page(folder: VaultFolder, file: FileInfo) -> _ScannedPage:
    if file.size > MAX_PAGE_BYTES:
        return _ScannedPage(file, "", ParsedPage({}, (), (), (_TOO_LARGE,)))
    try:
        raw = folder.read(file.path)
    except OSError:
        return _ScannedPage(file, "", None)
    if len(raw) > MAX_PAGE_BYTES:
        return _ScannedPage(file, "", ParsedPage({}, (), (), (_TOO_LARGE,)))
    digest = sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _ScannedPage(file, digest, ParsedPage({}, (), (), (_NOT_UTF8,)))
    return _ScannedPage(file, digest, parse_page(text), text)


def _collect(source: Source, folder: VaultFolder) -> tuple[list[_ScannedPage], list[str]]:
    page_files: list[FileInfo] = []
    others: list[str] = []
    try:
        for count, file in enumerate(folder.walk(), 1):
            if count > _MAX_FILES:
                raise TooManyFiles(
                    f"Thư mục {source.root} có hơn 20 000 file, chắc không phải vault Ideaverse. "
                    "Kiểm tra IDEAVERSE_PATH trong file .env."
                )
            if file.path.casefold().endswith(".md") and not any(
                part.startswith(".") for part in file.path.split("/")
            ):
                page_files.append(file)
            else:
                others.append(file.path)
    except OSError:
        # An incomplete directory listing could otherwise delete healthy index rows.
        raise ReaderError("Không đọc được thư mục Ideaverse lúc quét.") from None
    page_files.sort(
        key=lambda file: (
            tuple(vietnamese_sort_key(part) for part in file.path.split("/")),
            file.path,
        )
    )
    return [_read_page(folder, file) for file in page_files], others


def _replace_rows(changes: list[tuple[Page, ParsedPage]]) -> None:
    for group in batched(changes, 500, strict=False):
        ids = [page.pk for page, _ in group]
        PageHeading.objects.filter(page_id__in=ids).delete()
        PageLink.objects.filter(page_id__in=ids).delete()
    PageHeading.objects.bulk_create(
        PageHeading(page=page, order=h.order, level=h.level, text=h.text, line=h.line)
        for page, parsed in changes
        for h in parsed.headings
    )
    PageLink.objects.bulk_create(
        PageLink(
            page=page,
            order=order,
            line=link.line,
            target=link.target,
            heading=link.heading,
            embed=link.embed,
            markdown=link.markdown,
            status=LinkStatus.MISSING_PAGE,
        )
        for page, parsed in changes
        for order, link in enumerate(parsed.links, 1)
    )


def _reresolve(source: str, pages: list[Page], others: list[str]) -> tuple[int, list[PageLink]]:
    by_path = {page.path: page.pk for page in pages}
    by_id = {page.pk: page.path for page in pages}
    headings: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for heading in PageHeading.objects.filter(page__source=source).order_by("order").iterator():
        headings[by_id[heading.page_id]].append((heading.order, heading_key(heading.text)))
    links = list(PageLink.objects.filter(page__source=source).order_by("order"))
    resolutions = resolve_links(
        [PageRef(path, tuple(headings[path])) for path in by_path],
        others,
        (LinkRef(by_id[row.page_id], row.target, row.heading, row.markdown) for row in links),
    )
    changed = []
    broken = 0
    for row, result in zip(links, resolutions, strict=True):
        target_id = by_path[result.target_path] if result.target_path is not None else None
        next_values = (result.status, target_id, result.heading_order)
        if (row.status, row.target_page_id, row.target_heading) != next_values:
            row.status, row.target_page_id, row.target_heading = next_values
            changed.append(row)
        broken += result.status in BROKEN_LINK_STATUSES
    PageLink.objects.bulk_update(
        changed, ("status", "target_page", "target_heading"), batch_size=500
    )
    return broken, links


_RENDER_STATES: dict[str, LinkState] = {
    LinkStatus.OK: LinkState.RESOLVED,
    LinkStatus.AMBIGUOUS: LinkState.RESOLVED,
    LinkStatus.MISSING_HEADING: LinkState.MISSING_HEADING,
    LinkStatus.MISSING_PAGE: LinkState.MISSING_PAGE,
    LinkStatus.OTHER_FILE: LinkState.OTHER_FILE,
}


def _store_html(scanned: list[_ScannedPage], pages: list[Page], links: list[PageLink]) -> None:
    by_path = {page.path: page for page in pages}
    by_id: dict[UUID, list[RenderLink]] = defaultdict(list)
    for link in links:
        by_id[link.page_id].append(
            RenderLink(
                _RENDER_STATES[link.status],
                str(link.target_page_id) if link.target_page_id is not None else None,
                link.target_heading,
            )
        )
    updated: list[Page] = []
    for record in scanned:
        if record.parsed is None:
            continue
        page = by_path[record.file.path]
        html = (
            ""
            if record.text is None
            else render_page(record.text, page_id=str(page.pk), links=by_id[page.pk])
        )
        if html != page.html:
            page.html = html
            updated.append(page)
    Page.objects.bulk_update(updated, ("html",), batch_size=500)


def _new_page(source: str, file: FileInfo) -> Page:
    path = PurePosixPath(file.path)
    return Page(source=source, path=file.path, title=path.stem, folder=file.path.rpartition("/")[0])


def _indexed_content(
    source: str,
) -> tuple[dict[UUID, list[ParsedHeading]], dict[UUID, list[ParsedLink]]]:
    headings: dict[UUID, list[ParsedHeading]] = defaultdict(list)
    links: dict[UUID, list[ParsedLink]] = defaultdict(list)
    for row in PageHeading.objects.filter(page__source=source).order_by("order").iterator():
        headings[row.page_id].append(ParsedHeading(row.order, row.level, row.text, row.line))
    for link in PageLink.objects.filter(page__source=source).order_by("order").iterator():
        links[link.page_id].append(
            ParsedLink(link.line, link.target, link.heading, link.embed, markdown=link.markdown)
        )
    return headings, links


@transaction.atomic
def _save_scan(
    source: str, scanned: list[_ScannedPage], others: list[str], now: datetime
) -> ScanResult:
    old = {page.path: page for page in Page.objects.filter(source=source)}
    old_headings, old_links = _indexed_content(source)
    added: list[Page] = []
    updated: list[Page] = []
    replacements: list[tuple[Page, ParsedPage]] = []
    changed = 0
    for position, scanned_page in enumerate(scanned, 1):
        file, parsed = scanned_page.file, scanned_page.parsed
        page = old.pop(file.path, None)
        is_new = page is None
        if page is None:
            page = _new_page(source, file)
        page.position, page.scanned_at = position, now
        page.problems = list(parsed.problems) if parsed is not None else [_READ_ERROR]
        if parsed is not None:
            bytes_changed = page.sha256 != scanned_page.digest
            changed += not is_new and bytes_changed
            # A parser fix can change the index for a file whose bytes still match.
            if (
                is_new
                or bytes_changed
                or parsed.headings != tuple(old_headings.get(page.pk, ()))
                or parsed.links != tuple(old_links.get(page.pk, ()))
            ):
                replacements.append((page, parsed))
            page.sha256 = scanned_page.digest
            page.frontmatter = parsed.frontmatter
        if parsed is not None or is_new:
            page.size, page.modified_at = file.size, file.modified_at
        (added if is_new else updated).append(page)

    for ids in batched((page.pk for page in old.values()), 500, strict=False):
        Page.objects.filter(pk__in=ids).delete()
    Page.objects.bulk_create(added)
    Page.objects.bulk_update(
        updated,
        ("position", "scanned_at", "problems", "sha256", "frontmatter", "size", "modified_at"),
        batch_size=500,
    )
    _replace_rows(replacements)
    pages = added + updated
    broken, links = _reresolve(source, pages, others)
    _store_html(scanned, pages, links)
    callbacks = hooks()
    if callbacks:
        by_path = {page.path: page for page in pages}
        texts = [
            ScannedText(
                by_path[record.file.path].pk,
                by_path[record.file.path].title,
                (record.text or "") if record.parsed is not None else None,
            )
            for record in scanned
        ]
        for hook in callbacks:
            hook(source, texts)
    return ScanResult(
        len(pages),
        len(added),
        changed,
        len(old),
        broken,
        sum(bool(page.problems) for page in pages),
    )


def scan_source(source: Source, *, now: datetime, folder: VaultFolder | None = None) -> ScanResult:
    started = perf_counter()
    # The write transaction is short. Serialize scans in this process before taking
    # the filesystem snapshot, so another request cannot apply an older snapshot later.
    with _SCAN_LOCK:
        root = source.root
        if root is None:
            raise SourceNotConfigured(
                "Chưa đặt thư mục Ideaverse. Thêm IDEAVERSE_PATH vào file .env "
                "rồi khởi động lại app."
            )
        if not root.is_dir():
            raise SourceFolderMissing(
                f"Không thấy thư mục Ideaverse: {root}. Sửa IDEAVERSE_PATH trong "
                "file .env rồi khởi động lại app."
            )
        pages, others = _collect(source, LocalFolder(root) if folder is None else folder)
        result = _save_scan(source.key, pages, others, now)
    _LOG.info(
        "Reader scan source=%s total=%d new=%d changed=%d removed=%d broken=%d problems=%d ms=%d",
        source.key,
        result.total,
        result.new,
        result.changed,
        result.removed,
        result.broken,
        result.problem_pages,
        round((perf_counter() - started) * 1000),
    )
    return result


def scan_ideaverse(*, now: datetime) -> str:
    source = ideaverse()
    return scan_source(source, now=now).message(source.label)
