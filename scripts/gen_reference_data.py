"""Build backend/apps/vault/reference_data.json (docs/modules/vault.md → Slice 8).

Run by hand, never by the app:

    uv run --with babel==2.18.0 python scripts/gen_reference_data.py <list-one.xml>

Sources:
- ISO 4217 list one, the official currency list (published by SIX for ISO,
  https://www.six-group.com/en/products-services/financial-information/data-standards.html):
  which currencies exist and their minor units (decimal places). Download it first.
- Unicode CLDR, through Babel (not a dependency of the app; owner, 2026-11-26): the
  country and language code lists, alpha-3 codes, Vietnamese and English names, and
  currency symbols.

The file only grows: ids already in it are kept, and a row no longer produced (a
withdrawn code) is kept unchanged, so both machines always create the same rows.
Prints counts, kept rows and the codes that had no Vietnamese name.
"""

from __future__ import annotations

import json
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from babel import Locale  # type: ignore[import-not-found]
from babel.core import get_global  # type: ignore[import-not-found]
from babel.numbers import get_currency_symbol  # type: ignore[import-not-found]

OUT = Path(__file__).resolve().parent.parent / "backend" / "apps" / "vault" / "reference_data.json"
VI, EN = Locale("vi"), Locale("en")

# Two-letter CLDR region codes that are not ISO 3166-1 country codes: groupings,
# reserved or user-assigned codes.
NOT_ISO_3166 = {"EU", "EZ", "UN", "QO", "XA", "XB", "XK", "ZZ"} | {
    "AC",
    "CP",
    "CQ",
    "DG",
    "EA",
    "IC",
    "TA",
}
ISO_3166_COUNT = 249
# CLDR also maps these withdrawn alpha-3 codes to a current country (Burma, Zaire, East
# Germany, Metropolitan France, East Timor, South Yemen).
HISTORIC_ALPHA3 = {"BUR", "ZAR", "DDR", "FXX", "TMP", "YMD"}
DEPRECATED_639_1 = {"sh"}  # Serbo-Croatian, withdrawn from ISO 639-1
# Dropped before any database loaded them (2026-11-26, review of slice 8); from now on
# nothing leaves the file.
DROPPED_BEFORE_FIRST_LOAD = {"currencies": {"BGN"}, "languages": {"sh"}}
COMMON = {
    "countries": {"VN", "CN", "TW", "KR", "JP", "TH", "US", "GB"},
    "languages": {"vi", "zh", "en", "ja", "ko", "th"},
    "currencies": {"VND", "USD", "CNY", "JPY", "KRW", "EUR"},
}


def _existing() -> dict[str, dict[str, dict[str, Any]]]:
    if not OUT.exists():
        return {}
    data = json.loads(OUT.read_text(encoding="utf-8"))
    return {table: {row["code"]: row for row in rows} for table, rows in data.items()}


def _named(table: str, code: str, vi: str | None, en: str, missing: list[str]) -> dict[str, Any]:
    if not vi:
        missing.append(f"{table}:{code}")
    return {"code": code, "name_vi": vi or en, "name_en": en, "common": code in COMMON[table]}


def countries(missing: list[str]) -> list[dict[str, Any]]:
    codes = sorted(
        c for c in EN.territories if len(c) == 2 and c.isalpha() and c not in NOT_ISO_3166
    )
    if len(codes) != ISO_3166_COUNT:
        raise SystemExit(f"expected {ISO_3166_COUNT} countries, got {len(codes)}")
    alpha3 = _alpha3_codes(set(codes))
    rows = []
    for code in codes:
        row = _named("countries", code, VI.territories.get(code), EN.territories[code], missing)
        rows.append({**row, "alpha3": alpha3[code]})
    return rows


def _alpha3_codes(countries: set[str]) -> dict[str, str]:
    """ISO alpha-3 per country, from CLDR's territory aliases (alpha-3 → alpha-2)."""
    found: dict[str, list[str]] = {}
    for three, targets in get_global("territory_aliases").items():
        is_alpha3 = len(three) == 3 and three.isalpha() and three not in HISTORIC_ALPHA3
        if is_alpha3 and len(targets) == 1 and targets[0] in countries:
            found.setdefault(targets[0], []).append(three)
    wrong = {code: found.get(code) for code in countries if len(found.get(code, [])) != 1}
    if wrong:
        raise SystemExit(f"not exactly one alpha-3 code: {wrong}")
    return {code: threes[0] for code, threes in found.items()}


def languages(missing: list[str]) -> list[dict[str, Any]]:
    codes = sorted(
        c for c in EN.languages
        if len(c) == 2 and c.isalpha() and c.islower() and c not in DEPRECATED_639_1
    )  # fmt: skip
    return [_named("languages", c, VI.languages.get(c), EN.languages[c], missing) for c in codes]


def currencies(iso_file: Path, missing: list[str]) -> list[dict[str, Any]]:
    """Every ISO 4217 currency that is money (not a fund code) with numeric minor units."""
    root = ET.parse(iso_file).getroot()  # noqa: S314 - the official ISO file, read by hand
    minor: dict[str, int] = {}
    iso_name: dict[str, str] = {}
    for entry in root.iter("CcyNtry"):
        code, units, name = entry.findtext("Ccy"), entry.findtext("CcyMnrUnts"), entry.find("CcyNm")
        if code and units and units.isdigit() and name is not None and name.get("IsFund") != "true":
            minor[code], iso_name[code] = int(units), name.text or code
    rows = []
    for code in sorted(minor):
        en = EN.currencies.get(code) or iso_name[code]
        row = _named("currencies", code, VI.currencies.get(code), en, missing)
        symbol = get_currency_symbol(code, locale="vi")
        rows.append({**row, "symbol": symbol, "minor_units": minor[code]})
    return rows


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: gen_reference_data.py <path to ISO 4217 list-one.xml>")
    missing: list[str] = []
    data = {
        "countries": countries(missing),
        "languages": languages(missing),
        "currencies": currencies(Path(sys.argv[1]), missing),
    }
    existing, kept = _existing(), []
    for table, rows in data.items():
        old = existing.get(table, {})
        for row in rows:
            row["id"] = old[row["code"]]["id"] if row["code"] in old else str(uuid.uuid7())
        produced = {row["code"] for row in rows}
        dropped = DROPPED_BEFORE_FIRST_LOAD.get(table, set())
        for code, row in old.items():
            if code not in produced and code not in dropped:
                rows.append(row)  # withdrawn since: kept, so no machine loses the row
                kept.append(f"{table}:{code}")
        rows.sort(key=lambda row: row["code"])
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    OUT.write_text(text, encoding="utf-8", newline="\n")
    counts = {table: len(rows) for table, rows in data.items()}
    sys.stdout.write(f"{counts}\nkept (withdrawn): {', '.join(kept) or 'none'}\n")
    sys.stdout.write(f"no Vietnamese name (English used): {', '.join(missing) or 'none'}\n")


if __name__ == "__main__":
    main()
