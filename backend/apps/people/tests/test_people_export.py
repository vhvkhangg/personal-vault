"""A person's row in the markdown export (docs/modules/people.md → Export)."""

import pytest

from apps.people.exports import COLUMNS, people_rows
from apps.people.models import Gender, PersonRole
from apps.people.services import PersonDetails
from apps.people.tests.factories import make_person
from apps.vault.models import Country
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


@pytest.mark.django_db
def test_a_person_row_has_every_column() -> None:
    korea = Country.objects.get(code="KR")
    make_person(
        "Idol thử", role=PersonRole.PUBLIC_FIGURE,
        details=PersonDetails(
            country_id=korea.pk, gender=Gender.FEMALE, birth_month=2, birth_day=14,
            height_cm=165, weight_kg=48, note="Ca sĩ",
        ),
    )  # fmt: skip
    make_person("Năm đủ", details=PersonDetails(birth_year=1995, birth_month=3, birth_day=1))
    rows = {r.cells[0]: dict(zip(COLUMNS, r.cells, strict=True)) for r in people_rows(mode=PUBLIC)}
    idol = rows["Idol thử"]
    assert (idol["Loại"], idol["Giới tính"], idol["Sinh nhật"]) == (
        "Người của công chúng", "Nữ", "14/2",
    )  # fmt: skip
    assert (idol["Quốc gia"], idol["Chiều cao (cm)"], idol["Cân nặng (kg)"]) == (
        korea.name_vi, "165", "48",
    )  # fmt: skip
    assert rows["Năm đủ"]["Sinh nhật"] == "1/3/1995"


@pytest.mark.django_db
def test_hidden_people_are_left_out_in_public_mode() -> None:
    make_person("Công khai")
    make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME, override=Sensitivity.PUBLIC)
    assert [r.cells[0] for r in people_rows(mode=PUBLIC)] == ["Công khai"]
    marks = {r.cells[0]: r.private for r in people_rows(mode=PRIVATE)}
    assert marks == {"Công khai": False, "Bạn CANARY-PRIVATE": True, "Tôi CANARY-PRIVATE": True}
