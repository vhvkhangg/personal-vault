from typing import cast

import pytest
from django.db import IntegrityError, transaction

from apps.finance import selectors, services
from apps.finance.models import Category, CategoryFlow
from apps.finance.tests.factories import CANARY, PRIVATE, PUBLIC, make_category
from apps.vault.models import SyncChange
from shared.ids import new_id
from shared.privacy import PrivacyMode

EXPENSE, INCOME = CategoryFlow.EXPENSE, CategoryFlow.INCOME
pytestmark = pytest.mark.django_db


def test_category_names_are_normalized_and_unique_among_siblings() -> None:
    a, b = make_category("An"), make_category("Bê")
    with pytest.raises(services.DuplicateCategoryName):
        make_category("AN")
    assert make_category("An", flow=INCOME).parent_id is None
    first = make_category("Cà", parent_id=a.pk)
    second = make_category("Cà", parent_id=b.pk)
    with pytest.raises(services.DuplicateCategoryName):
        make_category("CÀ", parent_id=a.pk)
    with pytest.raises(services.DuplicateCategoryName):
        services.update_category(second.pk, mode=PRIVATE, changes={"parent": a.pk})
    cleaned = services.update_category(
        first.pk, mode=PRIVATE, changes={"name": f"  Ca\u0300 {CANARY}  "}
    )
    assert cleaned.name == f"Cà {CANARY}"
    assert str(cleaned) == str(cleaned.pk)
    for name in ("---", "x" * 51):
        with pytest.raises(services.InvalidCategoryName):
            services.create_category(mode=PRIVATE, name=name, flow=EXPENSE)
    with pytest.raises(services.InvalidCategoryValue):
        services.create_category(mode=PRIVATE, name=f"Thử {CANARY}", flow="other")


@pytest.mark.parametrize("under_parent", [False, True])
def test_database_enforces_category_uniqueness(under_parent: bool) -> None:
    parent = make_category() if under_parent else None
    row = make_category("An", parent_id=parent.pk if parent else None)
    with pytest.raises(IntegrityError), transaction.atomic():
        Category.objects.create(
            name=row.name, normalized=row.normalized, flow=row.flow, parent=parent
        )


def test_category_tree_validation_and_delete() -> None:
    parent, target = make_category("An"), make_category("Bê")
    child = make_category("Cà", parent_id=parent.pk)
    income = make_category("Tiền", flow=INCOME)
    with pytest.raises(services.InvalidCategoryParent):
        make_category("Đá", parent_id=child.pk)
    with pytest.raises(services.InvalidCategoryParent):
        make_category("Đá", parent_id=income.pk)
    with pytest.raises(selectors.CategoryNotFound):
        make_category("Đá", parent_id=new_id())
    for row, new_parent in ((parent, target), (child, child), (child, income)):
        with pytest.raises(services.InvalidCategoryParent):
            services.update_category(row.pk, mode=PRIVATE, changes={"parent": new_parent.pk})
    with pytest.raises(services.InvalidCategoryValue):
        services.update_category(child.pk, mode=PRIVATE, changes={"flow": INCOME})
    with pytest.raises(services.CategoryInUse):
        services.delete_category(parent.pk, mode=PRIVATE)
    moved = services.update_category(child.pk, mode=PRIVATE, changes={"parent": target.pk})
    assert moved.parent_id == target.pk
    assert moved.flow == EXPENSE
    root = services.update_category(child.pk, mode=PRIVATE, changes={"parent": None})
    assert root.parent_id is None
    assert services.update_category(root.pk, mode=PRIVATE, changes={}).rev == root.rev
    services.delete_category(parent.pk, mode=PRIVATE)
    with pytest.raises(selectors.CategoryNotFound):
        selectors.get_category(parent.pk, mode=PRIVATE)


def test_category_tree_order_and_flow_filter() -> None:
    d, dd = make_category("Dừa"), make_category("Đào")
    children = [make_category(name, parent_id=d.pk) for name in ("Áo", "Bê")]
    other_flow = make_category("A", flow=INCOME)
    expense = [
        row for row in selectors.list_categories(mode=PRIVATE, flow=EXPENSE) if not row.seeded
    ]
    assert expense == [d, *children, dd]
    assert other_flow in selectors.list_categories(mode=PRIVATE, flow=INCOME)
    assert other_flow not in expense
    assert selectors.list_categories(mode=PUBLIC, flow=EXPENSE) == []
    assert selectors.list_categories(mode=cast(PrivacyMode, "PRIVATE")) == []
    with pytest.raises(selectors.CategoryNotFound):
        selectors.get_category(d.pk, mode=PUBLIC)


def test_public_category_services_refuse_before_resolving_ids() -> None:
    real = make_category()
    before = SyncChange.objects.count()
    for identifier in (real.pk, new_id()):
        with pytest.raises(services.FinanceNeedsPrivateMode):
            services.create_category(mode=PUBLIC, name=CANARY, flow=EXPENSE, parent_id=identifier)
        with pytest.raises(services.FinanceNeedsPrivateMode):
            services.update_category(identifier, mode=PUBLIC, changes={"parent": identifier})
        with pytest.raises(services.FinanceNeedsPrivateMode):
            services.delete_category(identifier, mode=PUBLIC)
        with pytest.raises(services.FinanceNeedsPrivateMode):
            services.check_category_name(CANARY, mode=PUBLIC, flow=EXPENSE, parent_id=identifier)
    assert SyncChange.objects.count() == before
