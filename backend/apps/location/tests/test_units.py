from copy import deepcopy

import pytest

from apps.location.admin_units import apply_units, read_units
from apps.location.models import Province, Ward
from apps.location.services import load_admin_units
from shared.ids import new_id


@pytest.mark.django_db
def test_shipped_units_load_with_fixed_ids_normalized_names_and_vietnamese_order() -> None:
    data = read_units()
    provinces, wards = data["provinces"], data["wards"]
    assert len(provinces) == 34
    assert len(wards) == 3321
    assert {str(unit.pk) for unit in Province.objects.all()} == {row["id"] for row in provinces}
    assert {str(unit.pk) for unit in Ward.objects.all()} == {row["id"] for row in wards}
    first = Province.objects.first()
    assert first is not None
    assert first.short_name == "An Giang"
    ward = Ward.objects.get(name="Phường Bến Thành")
    assert (ward.normalized, ward.short_name) == ("phường bến thành", "Bến Thành")
    before = list(Ward.objects.values())
    load_admin_units()
    assert list(Ward.objects.values()) == before


@pytest.mark.django_db
def test_loader_inserts_updates_orders_and_never_deletes() -> None:
    source = read_units()
    modified = deepcopy(source)
    province = modified["provinces"][0]
    province["closed"] = True
    province["name"] = "Tỉnh Đ thử"
    modified["provinces"].append(
        {
            "id": str(new_id()),
            "code": "99",
            "name": "Tỉnh D thử",
            "closed": False,
        }
    )
    ward = modified["wards"][0]
    ward["name"] = "Phường Bến Thử"
    ward["province"] = "99"
    removed_from_input = modified["wards"].pop()
    apply_units(Province, Ward, modified)
    closed = Province.objects.get(code=province["code"])
    inserted = Province.objects.get(code="99")
    assert closed.closed
    assert str(closed.pk) == province["id"]
    assert closed.short_name == "Đ thử"
    assert str(inserted.pk) == modified["provinces"][-1]["id"]
    assert inserted.position < closed.position
    changed = Ward.objects.get(code=ward["code"])
    assert str(changed.pk) == ward["id"]
    assert (changed.normalized, changed.province_id) == ("phường bến thử", inserted.pk)
    assert Ward.objects.filter(code=removed_from_input["code"]).exists()
    before = list(Ward.objects.values())
    apply_units(Province, Ward, modified)
    assert list(Ward.objects.values()) == before
