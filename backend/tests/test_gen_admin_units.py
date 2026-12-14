import unicodedata
from uuid import UUID

import pytest
from scripts.gen_admin_units import merge_units

PROVINCE_HEADER = ["Mã", "Tên", "Tên Tiếng Anh", "Cấp", "Nghị định"]
WARD_HEADER = [*PROVINCE_HEADER, "Mã TP", "Tỉnh / Thành Phố"]


def provinces() -> list[list[str]]:
    return [
        PROVINCE_HEADER,
        ["01", "Thành phố Hà Nội", "", "", ""],
        ["91", "Tỉnh An Giang", "", "", ""],
        ["", "Số lượng: 2", "", "", ""],
    ]


def wards() -> list[list[str]]:
    return [
        WARD_HEADER,
        ["00004", "phường   Ba\nĐi\u0300nh", "", "", "", "01", "Thành phố Hà Nội"],
        ["30387", "Xã An Châu", "", "", "", "91", "Tỉnh An Giang"],
    ]


def test_merge_cleans_names_and_preserves_known_ids_and_missing_rows() -> None:
    initial = merge_units({}, provinces(), wards())
    assert initial["wards"][0]["name"] == unicodedata.normalize("NFC", "Phường Ba Đình")
    revised_provinces = [PROVINCE_HEADER, ["01", "Thành phố Hà Nội mới", "", "", ""]]
    revised_wards = [
        WARD_HEADER,
        ["00004", "Phường Tên Mới", "", "", "", "01", "Thành phố Hà Nội mới"],
        ["00008", "Phường Mới", "", "", "", "01", "Thành phố Hà Nội mới"],
    ]
    revised = merge_units(initial, revised_provinces, revised_wards)
    for table in ("provinces", "wards"):
        assert revised[table][0]["id"] == initial[table][0]["id"]
        assert revised[table][0]["name"] != initial[table][0]["name"]
        assert revised[table][-1] == {**initial[table][-1], "closed": True}
    assert UUID(revised["wards"][1]["id"]).version == 7
    assert revised["wards"][1]["closed"] is False


@pytest.mark.parametrize(
    ("row", "error"),
    [
        (["bad header"], "Tiêu đề"),
        (["00001", "Xã Mới", "", "", "", "99", "Tỉnh Khác"], "không có mã"),
        (["00001", "Xã Mới", "", "", "", "01", "Tỉnh Khác"], "không khớp"),
        (["1", "Xã Mới", "", "", "", "01", "Thành phố Hà Nội"], "Mã"),
    ],
)
def test_merge_rejects_invalid_exports(row: list[str], error: str) -> None:
    bad_wards = [row] if len(row) == 1 else [WARD_HEADER, row]
    with pytest.raises(ValueError, match=error):
        merge_units({}, provinces(), bad_wards)


def test_merge_rejects_duplicate_codes() -> None:
    rows = wards()
    with pytest.raises(ValueError, match="Mã"):
        merge_units({}, provinces(), [*rows, rows[-1]])
