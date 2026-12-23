import pytest
from django.db import IntegrityError, transaction

from apps.finance import selectors, services
from apps.finance.models import Category, CategoryFlow
from apps.finance.tests.factories import MARK, make_category
from apps.vault.models import SyncChange
from shared.ids import new_id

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
        services.update_category(second.pk, changes={"parent": a.pk})
    cleaned = services.update_category(first.pk, changes={"name": f"  Ca\u0300 {MARK}  "})
    assert cleaned.name == f"Cà {MARK}"
    assert str(cleaned) == str(cleaned.pk)
    for name in ("---", "x" * 51):
        with pytest.raises(services.InvalidCategoryName):
            services.create_category(name=name, flow=EXPENSE)
    with pytest.raises(services.InvalidCategoryValue):
        services.create_category(name=f"Thử {MARK}", flow="other")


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
            services.update_category(row.pk, changes={"parent": new_parent.pk})
    with pytest.raises(services.InvalidCategoryValue):
        services.update_category(child.pk, changes={"flow": INCOME})
    with pytest.raises(services.CategoryInUse):
        services.delete_category(parent.pk)
    moved = services.update_category(child.pk, changes={"parent": target.pk})
    assert moved.parent_id == target.pk
    assert moved.flow == EXPENSE
    root = services.update_category(child.pk, changes={"parent": None})
    assert root.parent_id is None
    assert services.update_category(root.pk, changes={}).rev == root.rev
    services.delete_category(parent.pk)
    with pytest.raises(selectors.CategoryNotFound):
        selectors.get_category(parent.pk)


def test_category_tree_order_and_flow_filter() -> None:
    d, dd = make_category("Dừa"), make_category("Đào")
    children = [make_category(name, parent_id=d.pk) for name in ("Áo", "Bê")]
    other_flow = make_category("A", flow=INCOME)
    expense = [row for row in selectors.list_categories(flow=EXPENSE) if not row.seeded]
    assert expense == [d, *children, dd]
    assert other_flow in selectors.list_categories(flow=INCOME)
    assert other_flow not in expense


def test_an_unknown_category_id_writes_nothing() -> None:
    before = SyncChange.objects.count()
    with pytest.raises(selectors.CategoryNotFound):
        services.update_category(new_id(), changes={"parent": None})
    with pytest.raises(selectors.CategoryNotFound):
        services.delete_category(new_id())
    with pytest.raises(selectors.CategoryNotFound):
        services.create_category(name=f"Thử {MARK}", flow=EXPENSE, parent_id=new_id())
    assert SyncChange.objects.count() == before
