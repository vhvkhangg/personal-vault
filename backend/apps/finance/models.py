"""Wallets and the two-level category list (docs/modules/finance.md → Slice 1)."""

from datetime import date
from typing import TYPE_CHECKING

from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id
from shared.money import AMOUNT_LIMIT

if TYPE_CHECKING:
    from apps.vault.models import EntryName, Tag

CATEGORY_NAME_MAX_LENGTH = 50
FIRST_OPENED_ON = date(1900, 1, 1)
LAST_OPENED_ON = date(2100, 12, 31)

WALLET_AMOUNT_LIMIT_MESSAGE = "Số tiền quá lớn."
WALLET_DATE_RANGE_MESSAGE = "Ngày bắt đầu phải từ 01/01/1900 đến 31/12/2100."
DUPLICATE_CATEGORY_MESSAGE = "Đã có danh mục cùng tên ở cấp này."


class WalletType(models.TextChoices):
    CASH = "cash", "Tiền mặt"
    BANK = "bank", "Ngân hàng"
    E_WALLET = "e_wallet", "Ví điện tử"
    CREDIT_CARD = "credit_card", "Thẻ tín dụng"
    SAVINGS = "savings", "Tiết kiệm"
    INVESTMENT = "investment", "Đầu tư"
    OTHER = "other", "Khác"


class CategoryFlow(models.TextChoices):
    EXPENSE = "expense", "Chi"
    INCOME = "income", "Thu"


class Wallet(Entry):
    if TYPE_CHECKING:
        pv_wallet_names: list[EntryName]
        pv_wallet_tags: list[Tag]

    wallet_type = models.CharField("loại ví", max_length=20, choices=WalletType.choices)
    currency = models.ForeignKey(
        "vault.Currency", models.PROTECT, related_name="+", verbose_name="tiền tệ"
    )
    opening_balance = models.BigIntegerField("số dư đầu")
    opened_on = models.DateField("ngày bắt đầu")
    closed = models.BooleanField("đã đóng", default=False)
    note = models.TextField(
        "ghi chú", blank=True, default="", help_text="Ví dụ: Ví dùng để chi tiêu hằng ngày."
    )

    class Meta:
        verbose_name = "ví"
        verbose_name_plural = "ví"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    opening_balance__gt=-AMOUNT_LIMIT, opening_balance__lt=AMOUNT_LIMIT
                ),
                name="finance_wallet_opening_balance_range",
                violation_error_message=WALLET_AMOUNT_LIMIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(opened_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_wallet_opened_on_range",
                violation_error_message=WALLET_DATE_RANGE_MESSAGE,
            ),
        ]


class Category(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField("tên", max_length=CATEGORY_NAME_MAX_LENGTH)
    normalized = models.CharField(max_length=CATEGORY_NAME_MAX_LENGTH, editable=False)
    flow = models.CharField("thu/chi", max_length=10, choices=CategoryFlow.choices)
    parent = models.ForeignKey(
        "self",
        models.PROTECT,
        related_name="children",
        null=True,
        blank=True,
        verbose_name="danh mục cha",
    )
    seeded = models.BooleanField("có sẵn", default=False, editable=False)
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "danh mục"
        verbose_name_plural = "danh mục"
        constraints = [
            models.UniqueConstraint(
                fields=["flow", "normalized"],
                condition=models.Q(parent__isnull=True),
                name="finance_category_unique_root",
                violation_error_message=DUPLICATE_CATEGORY_MESSAGE,
            ),
            models.UniqueConstraint(
                fields=["parent", "normalized"],
                condition=models.Q(parent__isnull=False),
                name="finance_category_unique_sibling",
                violation_error_message=DUPLICATE_CATEGORY_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)
