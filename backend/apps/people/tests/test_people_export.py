"""A person's row in the markdown export (docs/modules/people.md → Export)."""

import pytest

from apps.people.exports import COLUMNS, people_rows
from apps.people.models import Gender, PersonRole, RelationshipKind
from apps.people.services import PersonDetails
from apps.people.tests.factories import make_person
from apps.vault.models import Country
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_a_person_row_has_every_column() -> None:
    assert COLUMNS == (
        "Tên",
        "Tên khác",
        "Loại",
        "Quan hệ với tôi",
        "Giới tính",
        "Sinh nhật",
        "Quốc gia",
        "Tag",
        "Điểm",
        "Yêu thích",
        "Ghi chú",
    )
    korea = Country.objects.get(code="KR")
    make_person(
        "Idol thử", role=PersonRole.PUBLIC_FIGURE,
        details=PersonDetails(
            country_id=korea.pk, gender=Gender.FEMALE, birth_month=2, birth_day=14,
            note="Ca sĩ",
        ),
    )  # fmt: skip
    make_person("Năm đủ", details=PersonDetails(birth_year=1995, birth_month=3, birth_day=1))
    rows = {r.cells[0]: dict(zip(COLUMNS, r.cells, strict=True)) for r in people_rows(mode=PUBLIC)}
    idol = rows["Idol thử"]
    assert (idol["Loại"], idol["Quan hệ với tôi"], idol["Giới tính"], idol["Sinh nhật"]) == (
        "Người của công chúng", "Người lạ", "Nữ", "14/2",
    )  # fmt: skip
    assert (idol["Quốc gia"], idol["Ghi chú"]) == (korea.name_vi, "Ca sĩ")
    assert rows["Năm đủ"]["Sinh nhật"] == "1/3/1995"


@pytest.mark.django_db
def test_relationship_column_has_three_shapes_and_is_empty_for_me() -> None:
    make_person("Chỉ loại", role=PersonRole.ACQUAINTANCE, details=PersonDetails(
        relationships=[RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE],
    ))  # fmt: skip
    make_person("Có mô tả", role=PersonRole.ACQUAINTANCE, details=PersonDetails(
        relationships=[RelationshipKind.FAMILY], relationship_note="anh họ",
    ))  # fmt: skip
    make_person("Đủ cả ba", role=PersonRole.ACQUAINTANCE, details=PersonDetails(
        relationships=[RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE],
        relationship_note="bạn đại học",
        lost_contact=True,
    ))  # fmt: skip
    make_person("Tôi", role=PersonRole.ME)
    rows = {
        r.cells[0]: dict(zip(COLUMNS, r.cells, strict=True))["Quan hệ với tôi"]
        for r in people_rows(mode=PUBLIC)
    }
    assert rows["Chỉ loại"] == "Bạn bè, Đồng nghiệp"
    assert rows["Có mô tả"] == "Gia đình · anh họ"
    assert rows["Đủ cả ba"] == "Bạn bè, Đồng nghiệp · bạn đại học · không còn liên lạc"
    assert rows["Tôi"] == ""


@pytest.mark.django_db
def test_the_export_holds_every_role_and_leaves_out_only_nsfw_people() -> None:
    make_person("Nhà văn")
    make_person("Bạn", role=PersonRole.ACQUAINTANCE)
    make_person("Tôi", role=PersonRole.ME)
    make_person("Người CANARY-PRIVATE", nsfw=True)
    assert {r.cells[0] for r in people_rows(mode=PUBLIC)} == {"Nhà văn", "Bạn", "Tôi"}
