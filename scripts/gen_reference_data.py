"""Build backend/apps/vault/reference_data.json from the Unicode CLDR data in Babel.

Run by hand, never by the app (docs/modules/vault.md → Slice 8):

    uv run --with babel==2.18.0 python scripts/gen_reference_data.py

Babel is not a dependency of the app (owner, 2026-11-26). Ids already in the JSON are
kept, so a re-run never changes the id of an existing row (both machines must agree);
new rows get a new UUIDv7. Prints only counts and the codes that had no Vietnamese name.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from babel import Locale  # type: ignore[import-not-found]
from babel.core import get_global  # type: ignore[import-not-found]
from babel.numbers import (  # type: ignore[import-not-found]
    get_currency_precision,
    get_currency_symbol,
    get_territory_currencies,
)

OUT = Path(__file__).resolve().parent.parent / "backend" / "apps" / "vault" / "reference_data.json"
VI, EN = Locale("vi"), Locale("en")

# Two-letter CLDR region codes that are not ISO 3166-1 country codes: groupings,
# reserved or user-assigned codes.
NOT_ISO_3166 = {
    "EU",
    "EZ",
    "UN",
    "QO",
    "XA",
    "XB",
    "XK",
    "ZZ",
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
COMMON = {
    "countries": {"VN", "CN", "TW", "KR", "JP", "TH", "US", "GB"},
    "languages": {"vi", "zh", "en", "ja", "ko", "th"},
    "currencies": {"VND", "USD", "CNY", "JPY", "KRW", "EUR"},
}


def _existing_ids() -> dict[str, dict[str, str]]:
    if not OUT.exists():
        return {}
    data = json.loads(OUT.read_text(encoding="utf-8"))
    return {table: {row["code"]: row["id"] for row in rows} for table, rows in data.items()}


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
    codes = sorted(c for c in EN.languages if len(c) == 2 and c.isalpha() and c.islower())
    return [_named("languages", c, VI.languages.get(c), EN.languages[c], missing) for c in codes]


def currencies(missing: list[str]) -> list[dict[str, Any]]:
    today = date.today()
    codes: set[str] = set()
    for territory in EN.territories:
        codes.update(get_territory_currencies(territory, today, tender=True))
    # Legal tender somewhere today, so gold, SDR and test codes never appear; X-codes
    # that are real money (XAF, XOF, XCD, XPF) stay.
    codes = {c for c in codes if c in EN.currencies}
    rows = []
    for code in sorted(codes):
        row = _named("currencies", code, VI.currencies.get(code), EN.currencies[code], missing)
        symbol = get_currency_symbol(code, locale="vi")
        rows.append({**row, "symbol": symbol, "minor_units": get_currency_precision(code)})
    return rows


def main() -> None:
    missing: list[str] = []
    data = {
        "countries": countries(missing),
        "languages": languages(missing),
        "currencies": currencies(missing),
    }
    kept = _existing_ids()
    for table, rows in data.items():
        for row in rows:
            row["id"] = kept.get(table, {}).get(row["code"]) or str(uuid.uuid7())
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    counts = {table: len(rows) for table, rows in data.items()}
    missing_text = ", ".join(missing) or "none"
    sys.stdout.write(f"{counts}\nno Vietnamese name (English used): {missing_text}\n")


if __name__ == "__main__":
    main()
