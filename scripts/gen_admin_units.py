"""Refresh the official Vietnamese administrative-unit list (docs/modules/location.md)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from importlib import import_module
from pathlib import Path
from typing import Any, NotRequired, TypedDict
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, OpenerDirector, Request, build_opener

SOURCE = "https://danhmuchanhchinh.nso.gov.vn/default.aspx"
OUT = Path(__file__).resolve().parent.parent / "backend/apps/location/admin_units.json"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
PREFIX = "ctl00$PlaceHolderMain$"
VALIDATION_FIELDS = (
    "cmbCap", "cmbCap$DDD$L", "txtNgay", "txtNgay$DDD$C", "txtMa", "txtTen",
    "check", "check2", "chkDienTich", "chkDanSo", "chkGhiChu", "rNgayBoQH",
    "rNgayBoQH$DDD$C", "txtBoQH",
)  # fmt: skip
PROVINCE_HEADER = ("Mã", "Tên", "Tên Tiếng Anh", "Cấp", "Nghị định")
WARD_HEADER = (*PROVINCE_HEADER, "Mã TP", "Tỉnh / Thành Phố")


class Unit(TypedDict):
    id: str
    code: str
    name: str
    closed: bool
    province: NotRequired[str]


class Units(TypedDict):
    source: str
    as_of: str
    provinces: list[Unit]
    wards: list[Unit]


class ExportForm(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self.in_form = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "form":
            self.in_form = True
        if tag != "input" or not self.in_form:
            return
        attributes = dict(attrs)
        name = attributes.get("name")
        kind = attributes.get("type")
        if not name or kind in {"button", "submit", "reset", "image"}:
            return
        if kind in {"checkbox", "radio"} and "checked" not in attributes:
            return
        self.fields[name] = attributes.get("value") or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.in_form = False


def _form(opener: OpenerDirector) -> dict[str, str]:
    with opener.open(SOURCE, timeout=45) as response:
        parser = ExportForm()
        parser.feed(response.read().decode(response.headers.get_content_charset() or "utf-8"))
    if "__VIEWSTATE" not in parser.fields:
        raise ValueError("Không tìm thấy biểu mẫu xuất Excel.")
    return {**parser.fields, **{f"{PREFIX}{name}$CVS": "" for name in VALIDATION_FIELDS}}


def _post(fields: dict[str, str]) -> Request:
    return Request(SOURCE, data=urlencode(fields).encode("ascii"), headers={"Referer": SOURCE})


def _excel(opener: OpenerDirector, level: str, label: str) -> bytes:
    fields = _form(opener)
    fields.update(
        {
            "ctl00_PlaceHolderMain_cmbCap_VI": level,
            f"{PREFIX}cmbCap$DDD$L": level,
            f"{PREFIX}cmbCap": label,
        }
    )
    if level == "3":
        callback = {
            **fields,
            "__EVENTTARGET": "",
            "__EVENTARGUMENT": "",
            "__CALLBACKID": f"{PREFIX}grid3",
            "__CALLBACKPARAM": "GB|19;14|CUSTOMCALLBACK0|;",
        }
        with opener.open(_post(callback), timeout=45) as response:
            response.read()
    fields.update(__EVENTTARGET=f"{PREFIX}btnExcel", __EVENTARGUMENT="Click")
    with opener.open(_post(fields), timeout=45) as response:
        content_type = response.headers.get_content_type()
        if content_type != "application/xls":
            raise ValueError(f"Xuất cấp {label}: HTTP {response.status}, kiểu {content_type}.")
        xls: bytes = response.read()
        return xls


def fetch(directory: Path) -> None:
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    directory.mkdir(parents=True, exist_ok=True)
    for filename, level, label in (("provinces", "1", "Tỉnh"), ("wards", "3", "Xã")):
        path = directory / f"{filename}.xls"
        path.write_bytes(_excel(opener, level, label))
        sys.stdout.write(f"Đã tải {path.name}.\n")


def _name(value: object) -> str:
    result = " ".join(unicodedata.normalize("NFC", str(value)).split())
    if not result:
        raise ValueError("Tên đơn vị đang trống.")
    return result[0].upper() + result[1:]


def _read_rows(
    rows: Sequence[Sequence[object]], header: tuple[str, ...], digits: int
) -> dict[str, Sequence[object]]:
    if not rows or tuple(rows[0]) != header:
        raise ValueError(f"Tiêu đề Excel không khớp: {', '.join(header)}.")
    parsed = {}
    for row in rows[1:]:
        if not row or row[0] in ("", None):
            continue
        code = str(row[0])
        if (
            len(row) != len(header)
            or not re.fullmatch(rf"[0-9]{{{digits}}}", code)
            or code in parsed
        ):
            raise ValueError(f"Mã sai hoặc trùng trong Excel: {code}.")
        parsed[code] = row
    if not parsed:
        raise ValueError("Danh sách đơn vị trong Excel đang trống.")
    return parsed


def _merge(old: Sequence[Unit], fresh: Mapping[str, dict[str, str]]) -> list[Unit]:
    by_code = {row["code"]: row for row in old}
    rows: list[Unit] = []
    for code, values in fresh.items():
        unit: Unit = {
            "id": by_code[code]["id"] if code in by_code else str(uuid.uuid7()),
            "code": code,
            "name": values["name"],
            "closed": False,
        }
        if "province" in values:
            unit["province"] = values["province"]
        rows.append(unit)
    rows.extend({**row, "closed": True} for code, row in by_code.items() if code not in fresh)
    return sorted(rows, key=lambda row: row["code"])


def merge_units(
    old: Mapping[str, Any],
    province_rows: Sequence[Sequence[object]],
    ward_rows: Sequence[Sequence[object]],
) -> Units:
    province_names = {
        code: _name(row[1]) for code, row in _read_rows(province_rows, PROVINCE_HEADER, 2).items()
    }
    wards = {}
    for code, row in _read_rows(ward_rows, WARD_HEADER, 5).items():
        province = str(row[5])
        if province not in province_names:
            raise ValueError(f"Phường/xã {code} có tỉnh/thành không có mã {province}.")
        if _name(row[6]) != province_names[province]:
            raise ValueError(f"Tên tỉnh/thành của phường/xã {code} không khớp.")
        wards[code] = {"name": _name(row[1]), "province": province}
    return {
        "source": SOURCE,
        "as_of": datetime.now(timezone(timedelta(hours=7))).date().isoformat(),
        "provinces": _merge(
            old.get("provinces", []),
            {code: {"name": name} for code, name in province_names.items()},
        ),
        "wards": _merge(old.get("wards", []), wards),
    }


def _sheet(path: Path) -> list[list[object]]:
    # This optional tool is installed only in the generator's uv environment.
    with import_module("xlrd").open_workbook(str(path)) as book:
        sheet = book.sheet_by_index(0)
        return [sheet.row_values(index) for index in range(sheet.nrows)]


def _report(label: str, rows: list[Unit], old: list[Unit]) -> None:
    previous = {row["code"]: row["name"] for row in old}
    closed = sum(row["closed"] for row in rows)
    new = sum(row["code"] not in previous for row in rows)
    renamed = sum(previous.get(row["code"], row["name"]) != row["name"] for row in rows)
    sys.stdout.write(
        f"{label}: {len(rows) - closed} còn hiệu lực, {closed} đã sáp nhập, "
        f"{new} mới, {renamed} đổi tên.\n"
    )


def build(provinces: Path, wards: Path) -> None:
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    data = merge_units(old, _sheet(provinces), _sheet(wards))
    OUT.write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    _report("Tỉnh/thành", data["provinces"], old.get("provinces", []))
    _report("Phường/xã", data["wards"], old.get("wards", []))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch").add_argument("directory", type=Path)
    builder = commands.add_parser("build")
    builder.add_argument("provinces", type=Path)
    builder.add_argument("wards", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            fetch(args.directory)
        else:
            build(args.provinces, args.wards)
    except (ValueError, URLError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
