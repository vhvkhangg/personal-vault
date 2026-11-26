"""The export read (docs/modules/portability.md → Use cases). Rows come from each
module's exporter, which reads through its selectors with the mode chosen here."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from django.utils import timezone

from apps.portability.exporters import EXPORTERS, Exporter
from apps.portability.render import markdown_file
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

logger = logging.getLogger(__name__)

PRIVATE_COLUMN = "Riêng tư"
PRIVATE_MARK = "✓"


class IncludePrivateNeedsPrivateMode(VaultError):
    """Private entries are exported only from PRIVATE mode."""

    public_message = "Unlock PRIVATE mode to export private entries."


class CrossSiteExportRefused(VaultError):
    """Another site may not make the browser download PRIVATE entries (they would land
    in the download folder in plain text)."""

    public_message = "Open the export from this app to include private entries."


# `Sec-Fetch-Site` values of a request the owner started here: a link in the app, or the
# address typed in the browser. Browsers without the header are treated as same-site.
OWN_REQUEST_SITES = frozenset({"same-origin", "none"})


@dataclass(frozen=True)
class ExportFile:
    file_name: str
    text: str


def list_exports(*, mode: PrivacyMode) -> list[Exporter]:
    """Every module that can be exported. The list is the same in both modes; `mode`
    stays because every selector takes it (an architecture test)."""
    return EXPORTERS.all()


def export_module(
    module: str,
    *,
    mode: PrivacyMode,
    include_private: bool,
    now: datetime,
    fetch_site: str | None,  # no default: every caller says where the request came from
) -> ExportFile:
    """The module's file: PUBLIC entries only, unless `include_private` in PRIVATE mode
    and the request came from this app (`fetch_site`, the `Sec-Fetch-Site` header)."""
    exporter = EXPORTERS.get(module)
    if include_private and mode is not PrivacyMode.PRIVATE:
        raise IncludePrivateNeedsPrivateMode
    if include_private and fetch_site is not None and fetch_site not in OWN_REQUEST_SITES:
        raise CrossSiteExportRefused
    export_mode = PrivacyMode.PRIVATE if include_private else PrivacyMode.PUBLIC
    rows = sorted(exporter.rows(mode=export_mode), key=lambda r: vietnamese_sort_key(r.cells[0]))
    columns, cells = exporter.columns, [row.cells for row in rows]
    if include_private:
        columns = (*columns, PRIVATE_COLUMN)
        cells = [(*row.cells, PRIVATE_MARK if row.private else "") for row in rows]
    scope = "gồm cả mục riêng tư" if include_private else "chỉ mục công khai"
    stamp = timezone.localtime(now).strftime("%Y-%m-%d %H:%M")
    summary = f"Xuất lúc {stamp} (giờ Việt Nam) · {len(rows)} mục · {scope}"
    logger.info("export module=%s rows=%d include_private=%s", module, len(rows), include_private)
    suffix = "-all" if include_private else ""
    return ExportFile(
        file_name=f"{module}{suffix}.md",
        text=markdown_file(title=exporter.title, summary=summary, columns=columns, rows=cells),
    )
