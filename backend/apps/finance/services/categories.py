"""Category writes for finance."""

import unicodedata
from collections.abc import Mapping
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from apps.finance import selectors
from apps.finance.models import (
    CATEGORY_NAME_MAX_LENGTH,
    DUPLICATE_CATEGORY_MESSAGE,
    Category,
    CategoryFlow,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault

CATEGORY_FIELDS = ("name", "parent")


class InvalidCategoryValue(vault_reads.VaultError):
    public_message = "Thông tin danh mục không hợp lệ."


class InvalidCategoryName(vault_reads.VaultError):
    public_message = "Tên danh mục cần ít nhất một chữ hoặc số, tối đa 50 ký tự."


class DuplicateCategoryName(vault_reads.VaultError):
    public_message = DUPLICATE_CATEGORY_MESSAGE


class InvalidCategoryParent(vault_reads.VaultError):
    public_message = (
        "Danh mục cha phải là danh mục cấp trên cùng loại Thu/Chi; "
        "danh mục đang có danh mục con thì không chuyển vào danh mục khác."
    )


class CategoryInUse(vault_reads.VaultError):
    public_message = "Danh mục còn danh mục con: chuyển hoặc xóa các danh mục con trước."


class CategoryHasEntries(vault_reads.VaultError):
    public_message = (
        "Danh mục đang có giao dịch: chuyển các giao dịch đó sang danh mục khác trước. "
        "Giao dịch của ví trong thùng rác chỉ hiện lại khi lấy ví ra khỏi thùng rác."
    )


class CategoryInRepeat(vault_reads.VaultError):
    public_message = (
        "Danh mục đang dùng cho một khoản lặp lại: đổi danh mục ở khoản đó trước. "
        "Không thấy khoản đó thì ví của nó đang trong thùng rác: khôi phục ví trước."
    )


def check_category_parent(
    *, flow: str, parent_id: object, category_id: UUID | None = None
) -> Category | None:
    """Resolve and validate a parent against the current tree for local and sync writes."""
    if flow not in CategoryFlow.values or (
        parent_id is not None and not isinstance(parent_id, UUID)
    ):
        raise InvalidCategoryValue
    if parent_id is None:
        return None
    if parent_id == category_id:
        raise InvalidCategoryParent
    parent = selectors.get_category(parent_id)
    if (
        parent.parent_id is not None
        or parent.flow != flow
        or (
            category_id is not None
            and selectors.category_rows().filter(parent_id=category_id).exists()
        )
    ):
        raise InvalidCategoryParent
    return parent


def _category_fields(
    name: object, *, flow: str, parent_id: object, exclude: UUID | None
) -> tuple[str, str, Category | None]:
    if not isinstance(name, str):
        raise InvalidCategoryName
    cleaned = unicodedata.normalize("NFC", name).strip()
    normalized = vault.normalized_if_valid(cleaned, max_length=CATEGORY_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidCategoryName
    parent = check_category_parent(flow=flow, parent_id=parent_id, category_id=exclude)
    siblings = selectors.category_rows().filter(flow=flow, parent=parent, normalized=normalized)
    if exclude is not None:
        siblings = siblings.exclude(pk=exclude)
    if siblings.exists():
        raise DuplicateCategoryName
    return cleaned, normalized, parent


def check_category_name(
    name: str, *, flow: str, parent_id: UUID | None, exclude: UUID | None = None
) -> str:
    """Check the admin form using the same rules as the write transaction."""
    return _category_fields(name, flow=flow, parent_id=parent_id, exclude=exclude)[0]


@transaction.atomic
def create_category(*, name: str, flow: str, parent_id: UUID | None = None) -> Category:
    cleaned, normalized, parent = _category_fields(
        name, flow=flow, parent_id=parent_id, exclude=None
    )
    category = Category(name=cleaned, normalized=normalized, flow=flow, parent=parent)
    try:
        vault.insert_record(category)
    except IntegrityError:
        raise DuplicateCategoryName from None
    return category


@transaction.atomic
def update_category(category_id: UUID, *, changes: Mapping[str, object]) -> Category:
    category = selectors.get_category(category_id)
    if not changes:
        return category
    if changes.keys() - set(CATEGORY_FIELDS):
        raise InvalidCategoryValue
    category.name, category.normalized, category.parent = _category_fields(
        changes.get('name', category.name), flow=category.flow,
        parent_id=changes.get('parent', category.parent_id), exclude=category.pk,
    )  # fmt: skip
    try:
        vault.save_record(category, fields=["name", "normalized", "parent"])
    except IntegrityError:
        raise DuplicateCategoryName from None
    return category


@transaction.atomic
def delete_category(category_id: UUID) -> None:
    category = selectors.get_category(category_id)
    if selectors.category_rows().filter(parent_id=category_id).exists():
        raise CategoryInUse
    if selectors.categories_with_ledger_entries([category_id]):
        raise CategoryHasEntries
    if selectors.categories_with_recurring([category_id]):
        raise CategoryInRepeat
    try:
        vault.delete_record(category)
    except ProtectedError:
        if selectors.categories_with_recurring([category_id]):
            raise CategoryInRepeat from None
        raise CategoryHasEntries from None
