"""Compile the Vietnamese gettext catalogues without external tools."""

import argparse
import ast
import re
import struct
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

LOCALE_DIR = Path(__file__).resolve().parents[1] / "backend/locale/vi/LC_MESSAGES"
CATALOGUES = (LOCALE_DIR / "django.po", LOCALE_DIR / "djangojs.po")
DIRECTIVE = re.compile(r'(msgctxt|msgid|msgid_plural|msgstr(?:\[\d+\])?)\s+(".*")')


@dataclass(frozen=True)
class Entry:
    context: str | None
    msgid: str
    plural: str | None
    translations: dict[int, str]
    fuzzy: bool
    references: tuple[str, ...]

    @property
    def key(self) -> tuple[str | None, str, str | None]:
        return self.context, self.msgid, self.plural


def read_po(path: Path) -> Iterator[Entry]:
    fields: dict[str, str] = {}
    references: list[str] = []
    fuzzy = False
    current = ""
    for number, raw in enumerate([*path.read_text(encoding="utf-8").splitlines(), ""], 1):
        line = raw.strip()
        if not line or ("msgid" in fields and line.startswith(("#", "msgid ", "msgctxt "))):
            if "msgid" in fields:
                translations = {
                    int(key[7:-1]) if key != "msgstr" else 0: value
                    for key, value in fields.items()
                    if key.startswith("msgstr")
                }
                yield Entry(
                    fields.get("msgctxt"),
                    fields["msgid"],
                    fields.get("msgid_plural"),
                    translations,
                    fuzzy,
                    tuple(references),
                )
            fields.clear()
            references.clear()
            fuzzy = False
            current = ""
        if line.startswith("#,"):
            fuzzy |= "fuzzy" in line[2:].replace(",", " ").split()
        elif line.startswith("#:"):
            references.extend(line[2:].split())
        elif match := DIRECTIVE.fullmatch(line):
            current, quoted = match.groups()
            fields[current] = cast(str, ast.literal_eval(quoted))
        elif current and line.startswith('"') and line.endswith('"'):
            fields[current] += cast(str, ast.literal_eval(line))
        elif line and not line.startswith("#"):
            raise ValueError(f"{path}:{number}: invalid PO entry")


def catalogue_bytes(path: Path) -> bytes:
    messages = {}
    for entry in read_po(path):
        if entry.fuzzy or not entry.translations or not all(entry.translations.values()):
            continue
        key = entry.msgid
        if entry.context is not None:
            key = f"{entry.context}\x04{key}"
        if entry.plural is not None:
            key += f"\0{entry.plural}"
        messages[key.encode()] = "\0".join(
            entry.translations[index] for index in sorted(entry.translations)
        ).encode()

    keys = sorted(messages)
    # GNU MO revision 0: header, the original and translated string tables, then strings.
    count = len(keys)
    original_table = 7 * 4
    translation_table = original_table + count * 8
    offset = translation_table + count * 8
    tables = bytearray()
    strings = bytearray()
    for group in (keys, [messages[key] for key in keys]):
        for value in group:
            tables += struct.pack("<2I", len(value), offset + len(strings))
            strings += value + b"\0"
    header = struct.pack("<7I", 0x950412DE, 0, count, original_table, translation_table, 0, 0)
    return header + tables + strings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--po", type=Path)
    args = parser.parse_args()
    catalogues = (args.po,) if args.po is not None else CATALOGUES
    stale = False
    for po in catalogues:
        mo = po.with_suffix(".mo")
        compiled = catalogue_bytes(po)
        if args.check:
            if not mo.is_file() or mo.read_bytes() != compiled:
                sys.stderr.write(
                    f"{mo.name} is stale: run uv run python scripts/compile_messages.py\n"
                )
                stale = True
        else:
            mo.write_bytes(compiled)
    return int(stale)


if __name__ == "__main__":
    sys.exit(main())
