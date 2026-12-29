"""Wallets, categories, ledger entries, wallet checks, budgets, repeats and bank mails."""

from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID

from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id
from shared.money import AMOUNT_LIMIT

if TYPE_CHECKING:
    from apps.vault.models import EntryName, Tag

CATEGORY_NAME_MAX_LENGTH = 50
DEFAULT_CURRENCY_CODE = "VND"
FIRST_OPENED_ON = date(1900, 1, 1)
LAST_OPENED_ON = date(2100, 12, 31)
FIRST_BUDGET_MONTH = date(1900, 1, 1)
LAST_BUDGET_MONTH = date(2100, 12, 1)
MAIL_TAILS_MAX_LENGTH = 200
MAIL_READING_ID = UUID("019b6580-0000-7000-8000-000000000002")
RECURRING_NAME_MAX_LENGTH = 200
RECURRING_EVERY_MIN = 1
RECURRING_EVERY_MAX = 12

AMOUNT_LIMIT_MESSAGE = "Số tiền quá lớn."
MAIL_TAILS_MESSAGE = "Ghi 4 số cuối, cách nhau bằng dấu phẩy, ví dụ: 6789, 4321; ví MoMo ghi momo."
WALLET_CLOSED_MESSAGE = (
    'Ví đã đóng: bỏ chọn "Đã đóng" ở ví rồi mới ghi, sửa hay xóa giao dịch của ví.'
)
BANK_MAIL_MESSAGE_ID_REQUIRED_MESSAGE = "Mã thư ngân hàng không được để trống."
BANK_MAIL_SUBJECT_ONLY_OTHER_MESSAGE = "Chỉ thư khác mới lưu tiêu đề."
BUDGET_AMOUNT_MESSAGE = (
    "Ngân sách là số dương, ví dụ 3000000, hoặc để trống. "
    "Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
)
BUDGET_MONTH_RANGE_MESSAGE = "Tháng ngân sách phải là ngày đầu tháng từ 01/1900 đến 12/2100."
BUDGET_NOT_EMPTY_MESSAGE = "Mỗi dòng ngân sách cần ít nhất một mức ngân sách."
DUPLICATE_BUDGET_MESSAGE = "Mỗi danh mục, tiền tệ và tháng chỉ có một dòng ngân sách."
LEDGER_AMOUNT_MESSAGE = (
    "Số tiền là số dương, chỉ gồm chữ số và dấu chấm trước phần lẻ, ví dụ 45000 hoặc 12.34. "
    "Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
)
LEDGER_CATEGORY_MESSAGE = "Thu và Chi cần một danh mục cùng loại; Chuyển tiền không có danh mục."
LEDGER_TRANSFER_MESSAGE = (
    "Chuyển tiền cần một ví nhận khác ví chuyển; Thu và Chi không có ví nhận hay số tiền nhận."
)
LEDGER_DATE_RANGE_MESSAGE = "Ngày giao dịch phải từ 01/01/1900 đến 31/12/2100."
CHECK_DATE_RANGE_MESSAGE = "Ngày đối chiếu phải từ 01/01/1900 đến 31/12/2100."
NOTE_MAX_LENGTH = 200
WALLET_DATE_RANGE_MESSAGE = "Ngày bắt đầu phải từ 01/01/1900 đến 31/12/2100."
DUPLICATE_CATEGORY_MESSAGE = "Đã có danh mục cùng tên ở cấp này."
RECURRING_NAME_MESSAGE = "Tên cần có chữ hoặc số, tối đa 200 ký tự."
RECURRING_EVERY_MESSAGE = "Cách mấy kỳ là số từ 1 đến 12."
RECURRING_DATE_RANGE_MESSAGE = "Ngày lặp lại phải từ 01/01/1900 đến 31/12/2100."
RECURRING_LAST_BEFORE_FIRST_MESSAGE = "Ngày cuối không được trước ngày đầu tiên."
RECURRING_TRANSFER_MESSAGE = (
    "Chuyển tiền cần một ví nhận khác ví chuyển; Thu và Chi không có ví nhận."
)
RECURRING_SAME_CURRENCY_MESSAGE = "Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ."
RECURRING_TURN_DUPLICATE_MESSAGE = "Mỗi khoản lặp lại và ngày đến hạn chỉ có một lần đến hạn."
RECURRING_TURN_ENTRY_MESSAGE = "Chỉ lần đến hạn đã ghi mới gắn được với một giao dịch."
RECURRING_TURN_DATE_RANGE_MESSAGE = "Ngày đến hạn phải từ 01/01/1900 đến 31/12/2100."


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


class LedgerFlow(models.TextChoices):
    EXPENSE = CategoryFlow.EXPENSE.value, "Chi"
    INCOME = CategoryFlow.INCOME.value, "Thu"
    TRANSFER = "transfer", "Chuyển tiền"


class LedgerSource(models.TextChoices):
    MANUAL = "manual", "Tự nhập"
    REPEAT = "repeat", "Khoản lặp lại"
    MAIL = "mail", "Thư ngân hàng"


class RepeatUnit(models.TextChoices):
    WEEK = "week", "Mỗi tuần"
    MONTH = "month", "Mỗi tháng"
    YEAR = "year", "Mỗi năm"


class TurnState(models.TextChoices):
    OPEN = "open", "Đang chờ"
    RECORDED = "recorded", "Đã ghi"
    SKIPPED = "skipped", "Bỏ qua"


class BankMailKind(models.TextChoices):
    MB_TRANSFER = "mb_transfer", "Thư chuyển khoản MB"
    MB_CARD = "mb_card", "Thư thẻ MB"
    MOMO = "momo", "Thư MoMo"
    UNKNOWN = "unknown", "Không rõ"


class MailProblem(models.TextChoices):
    NONE = "none", "Không"
    NOT_READ = "not_read", "Không đọc được"
    CHECK_FAILED = "check_failed", "Không chắc do ngân hàng gửi"


class MailState(models.TextChoices):
    WAITING = "waiting", "Đang chờ"
    SETTLED = "settled", "Đã xử lý"
    OTHER = "other", "Thư khác"


class MailReadingProblem(models.TextChoices):
    NONE = "", "Không"
    KEY_REFUSED = "key_refused", "Gmail cần kết nối lại nên chưa đọc được thư mới."
    CLIENT_GONE = "client_gone", "File chìa khóa này không còn dùng được: làm lại từ bước 1."
    API_OFF = (
        "api_off",
        "Chưa bật Gmail API: bấm “Mở trang Gmail API”, bấm Enable, đợi vài phút rồi bấm “Xem thử”.",
    )
    NO_ANSWER = "no_answer", "Không kết nối được với Gmail. App tự thử lại sau 15 phút."
    WRONG_MAILBOX = (
        "wrong_mailbox",
        "Đây là hộp thư khác với hộp thư đang dùng: đăng nhập đúng Gmail nhận thư ngân hàng.",
    )
    KEY_STORE = (
        "key_store",
        "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại.",
    )
    UNEXPECTED = "unexpected", "App gặp lỗi khi đọc thư. App tự thử lại sau 15 phút."


class WaitingReason(StrEnum):
    """Why a waiting bank mail needs the owner, in the spec's priority order."""

    CHECK_FAILED = "check_failed"
    NOT_READ = "not_read"
    ANNOUNCED_BEFORE = "announced_before"
    MOMO_OTHER_SOURCE = "momo_other_source"
    UNKNOWN_TAIL = "unknown_tail"
    SHARED_TAIL = "shared_tail"
    CLOSED_WALLET = "closed_wallet"
    BEFORE_WALLET_START = "before_wallet_start"
    FOREIGN_AMOUNT = "foreign_amount"


class Wallet(Entry):
    if TYPE_CHECKING:
        balance: int
        pv_wallet_names: list[EntryName]
        pv_wallet_tags: list[Tag]

    wallet_type = models.CharField("loại ví", max_length=20, choices=WalletType.choices)
    currency = models.ForeignKey(
        "vault.Currency",
        models.PROTECT,
        related_name="+",
        verbose_name="tiền tệ",
        help_text="Chọn đúng ngay từ đầu: thêm ví rồi thì không đổi được.",
    )
    opening_balance = models.BigIntegerField("số dư đầu")
    opened_on = models.DateField("ngày bắt đầu")
    closed = models.BooleanField(
        "đã đóng",
        default=False,
        help_text=(
            "Ví không dùng nữa thì chọn ô này. Ví đã đóng không nhận giao dịch mới. "
            "Ví đã có giao dịch thì chỉ đóng được, không xóa được."
        ),
    )
    note = models.TextField(
        "ghi chú", blank=True, default="", help_text="Ví dụ: Ví dùng để chi tiêu hằng ngày."
    )
    mail_tails = models.CharField(
        "số cuối trong thư",
        max_length=MAIL_TAILS_MAX_LENGTH,
        blank=True,
        default="",
        help_text=(
            "Ví dụ: 6789, 4321. Ví MoMo ghi momo. "
            "App tự điền khi bạn chọn ví ở trang Cần xem lại. "
            "Hai thẻ trùng số cuối: ghi ở cả hai ví, app sẽ hỏi từng lần."
        ),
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
                violation_error_message=AMOUNT_LIMIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(opened_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_wallet_opened_on_range",
                violation_error_message=WALLET_DATE_RANGE_MESSAGE,
            ),
        ]


class Category(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(
        "tên",
        max_length=CATEGORY_NAME_MAX_LENGTH,
        help_text="Ví dụ: Cà phê. Tối đa 50 ký tự, không trùng tên với danh mục cùng cấp.",
    )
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


class BankMail(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    kind = models.CharField("loại thư", max_length=20, choices=BankMailKind.choices)
    message_id = models.CharField("mã thư", max_length=64, unique=True)
    mailbox = models.CharField("hộp thư", max_length=64)
    sent_at = models.DateTimeField("lúc gửi")
    occurred_at = models.DateTimeField("lúc giao dịch", null=True, blank=True)
    amount_text = models.CharField("số tiền", max_length=30, blank=True, default="")
    currency_code = models.CharField("tiền tệ", max_length=10, blank=True, default="")
    payee = models.CharField("nơi nhận", max_length=200, blank=True, default="")
    content = models.CharField("nội dung", max_length=500, blank=True, default="")
    reference = models.CharField("số tham chiếu", max_length=64, blank=True, default="")
    tail = models.CharField("số cuối", max_length=10, blank=True, default="")
    paid_from = models.CharField("nguồn tiền", max_length=100, blank=True, default="")
    subject = models.CharField("tiêu đề", max_length=200, blank=True, default="")
    problem = models.CharField(
        "vấn đề", max_length=20, choices=MailProblem.choices, default=MailProblem.NONE
    )
    state = models.CharField("trạng thái", max_length=20, choices=MailState.choices)
    round = models.PositiveIntegerField("lần xử lý", default=0)
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "thư ngân hàng"
        verbose_name_plural = "thư ngân hàng"
        indexes = [
            models.Index(fields=["state", "sent_at"], name="finance_bankmail_state_sent"),
            models.Index(fields=["kind", "reference"], name="finance_bankmail_kind_ref"),
            models.Index(
                fields=["kind", "tail", "occurred_at"], name="finance_bankmail_card_match"
            ),
            models.Index(fields=["sent_at"], name="finance_bankmail_sent_at"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(message_id=""),
                name="finance_bankmail_message_id_required",
                violation_error_message=BANK_MAIL_MESSAGE_ID_REQUIRED_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(state=MailState.OTHER) | models.Q(subject=""),
                name="finance_bankmail_subject_only_other",
                violation_error_message=BANK_MAIL_SUBJECT_ONLY_OTHER_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class MailReading(models.Model):
    """This machine's Gmail reading window and last status. One row, never synced."""

    id = models.UUIDField(primary_key=True, default=MAIL_READING_ID, editable=False)
    read_from = models.DateField("đọc từ ngày", null=True, blank=True)
    complete_at = models.DateTimeField("lần đọc xong gần nhất", null=True, blank=True)
    complete_mailbox = models.CharField(
        "hộp thư đã đọc xong", max_length=64, blank=True, default=""
    )
    last_ok_at = models.DateTimeField("lần đọc thành công gần nhất", null=True, blank=True)
    failing_since = models.DateTimeField("bắt đầu lỗi từ", null=True, blank=True)
    connected_at = models.DateTimeField("lúc kết nối", null=True, blank=True)
    problem = models.CharField(
        "vấn đề",
        max_length=20,
        choices=MailReadingProblem.choices,
        blank=True,
        default=MailReadingProblem.NONE,
    )

    class Meta:
        verbose_name = "trạng thái đọc thư"
        verbose_name_plural = "trạng thái đọc thư"

    def __str__(self) -> str:
        return str(self.pk)


class LedgerEntry(models.Model):
    if TYPE_CHECKING:
        wallet_name: str | None
        to_wallet_name: str | None

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    flow = models.CharField("loại", max_length=10, choices=LedgerFlow.choices)
    wallet = models.ForeignKey(Wallet, models.CASCADE, related_name="+", verbose_name="ví")
    amount = models.BigIntegerField("số tiền")
    category = models.ForeignKey(
        Category, models.PROTECT, related_name="+", null=True, blank=True, verbose_name="danh mục"
    )
    to_wallet = models.ForeignKey(
        Wallet, models.CASCADE, related_name="+", null=True, blank=True, verbose_name="đến ví"
    )
    to_amount = models.BigIntegerField("số tiền nhận", null=True, blank=True)
    occurred_on = models.DateField("ngày")
    note = models.CharField("ghi chú", max_length=NOTE_MAX_LENGTH, blank=True, default="")
    not_duplicate = models.BooleanField(
        "không trùng",
        default=False,
        help_text="Bỏ chọn để app hỏi lại giao dịch này có bị ghi hai lần không.",
    )
    source = models.CharField(
        "nguồn",
        max_length=20,
        choices=LedgerSource.choices,
        default=LedgerSource.MANUAL,
        editable=False,
    )
    mail = models.OneToOneField(
        BankMail,
        models.SET_NULL,
        related_name="entry",
        null=True,
        blank=True,
        verbose_name="thư ngân hàng",
    )
    remember = models.BooleanField(
        "lần sau tự ghi",
        default=False,
        help_text="Bật để lần sau thư từ cùng nơi nhận tự ghi với cùng lựa chọn.",
    )
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "giao dịch"
        verbose_name_plural = "giao dịch"
        indexes = [
            models.Index(fields=["wallet", "occurred_on"], name="finance_ledger_wallet_date"),
            models.Index(fields=["to_wallet", "occurred_on"], name="finance_ledger_to_date"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0)
                & (models.Q(to_amount__isnull=True) | models.Q(to_amount__gt=0)),
                name="finance_ledger_positive",
                violation_error_message=LEDGER_AMOUNT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(amount__lt=AMOUNT_LIMIT)
                & (models.Q(to_amount__isnull=True) | models.Q(to_amount__lt=AMOUNT_LIMIT)),
                name="finance_ledger_amount_limit",
                violation_error_message=AMOUNT_LIMIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(flow=LedgerFlow.TRANSFER, category__isnull=True)
                    | models.Q(flow__in=CategoryFlow.values, category__isnull=False)
                ),
                name="finance_ledger_category",
                violation_error_message=LEDGER_CATEGORY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        flow=LedgerFlow.TRANSFER, to_wallet__isnull=False, to_amount__isnull=False
                    )
                    | models.Q(
                        flow__in=CategoryFlow.values, to_wallet__isnull=True, to_amount__isnull=True
                    )
                ),
                name="finance_ledger_transfer",
                violation_error_message=LEDGER_TRANSFER_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(to_wallet__isnull=True)
                | ~models.Q(wallet=models.F("to_wallet")),
                name="finance_ledger_distinct_wallets",
                violation_error_message=LEDGER_TRANSFER_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(occurred_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_ledger_occurred_on_range",
                violation_error_message=LEDGER_DATE_RANGE_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class WalletCheck(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    wallet = models.ForeignKey(Wallet, models.CASCADE, related_name="+", verbose_name="ví")
    checked_on = models.DateField("ngày")
    balance = models.BigIntegerField("số dư thực tế")
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "lần đối chiếu"
        verbose_name_plural = "lần đối chiếu"
        indexes = [
            models.Index(fields=["wallet", "checked_on"], name="finance_check_wallet_date"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(balance__gt=-AMOUNT_LIMIT, balance__lt=AMOUNT_LIMIT),
                name="finance_walletcheck_balance_range",
                violation_error_message=AMOUNT_LIMIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(checked_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_walletcheck_checked_on_range",
                violation_error_message=CHECK_DATE_RANGE_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class Budget(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    category = models.ForeignKey(
        Category, models.CASCADE, related_name="+", verbose_name="danh mục"
    )
    currency = models.ForeignKey(
        "vault.Currency", models.PROTECT, related_name="+", verbose_name="tiền tệ"
    )
    month = models.DateField("tháng")
    amount = models.BigIntegerField("ngân sách từ tháng này", null=True, blank=True)
    month_amount = models.BigIntegerField("ngân sách chỉ tháng này", null=True, blank=True)
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "ngân sách"
        verbose_name_plural = "ngân sách"
        indexes = [
            models.Index(fields=["currency", "month"], name="finance_budget_currency_month"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["category", "currency", "month"],
                name="finance_budget_unique_month",
                violation_error_message=DUPLICATE_BUDGET_MESSAGE,
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(amount__isnull=True) | models.Q(amount__gte=0))
                    & (models.Q(month_amount__isnull=True) | models.Q(month_amount__gte=0))
                ),
                name="finance_budget_non_negative",
                violation_error_message=BUDGET_AMOUNT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(amount__isnull=True) | models.Q(amount__lt=AMOUNT_LIMIT))
                    & (
                        models.Q(month_amount__isnull=True)
                        | models.Q(month_amount__lt=AMOUNT_LIMIT)
                    )
                ),
                name="finance_budget_amount_limit",
                violation_error_message=AMOUNT_LIMIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(amount__isnull=False) | models.Q(month_amount__isnull=False),
                name="finance_budget_not_empty",
                violation_error_message=BUDGET_NOT_EMPTY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(
                    month__range=(FIRST_BUDGET_MONTH, LAST_BUDGET_MONTH),
                    month__endswith="-01",
                ),
                name="finance_budget_month_range",
                violation_error_message=BUDGET_MONTH_RANGE_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class Recurring(models.Model):
    if TYPE_CHECKING:
        wallet_name: str | None
        to_wallet_name: str | None
        next_due: date | None

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(
        "tên",
        max_length=RECURRING_NAME_MAX_LENGTH,
        help_text="Ví dụ: Tiền nhà. Cũng là ghi chú của giao dịch.",
    )
    flow = models.CharField(
        "loại", max_length=10, choices=LedgerFlow.choices, default=LedgerFlow.EXPENSE
    )
    wallet = models.ForeignKey(Wallet, models.PROTECT, related_name="+", verbose_name="ví")
    amount = models.BigIntegerField(
        "số tiền",
        null=True,
        blank=True,
        help_text="Để trống nếu mỗi lần một khác, ví dụ tiền điện.",
    )
    category = models.ForeignKey(
        Category, models.PROTECT, related_name="+", null=True, blank=True, verbose_name="danh mục"
    )
    to_wallet = models.ForeignKey(
        Wallet, models.PROTECT, related_name="+", null=True, blank=True, verbose_name="đến ví"
    )
    unit = models.CharField(
        "lặp lại", max_length=10, choices=RepeatUnit.choices, default=RepeatUnit.MONTH
    )
    every = models.PositiveSmallIntegerField(
        "cách mấy kỳ",
        default=1,
        help_text="1: kỳ nào cũng có. 3 với Mỗi tháng: ba tháng một lần.",
    )
    first_on = models.DateField(
        "ngày đầu tiên",
        help_text=(
            "Các lần sau tính từ ngày này. Ngày 31 thì tháng ngắn dùng ngày cuối tháng. "
            "Ngày đã qua cũng được: app chỉ nhắc từ hôm nay."
        ),
    )
    last_on = models.DateField(
        "ngày cuối",
        null=True,
        blank=True,
        help_text="Để trống nếu chưa biết khi nào hết. Ví dụ trả góp: ngày của lần cuối.",
    )
    remind_from = models.DateField("nhắc từ ngày")
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "khoản lặp lại"
        verbose_name_plural = "khoản lặp lại"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(flow=LedgerFlow.TRANSFER, category__isnull=True)
                    | models.Q(flow__in=CategoryFlow.values, category__isnull=False)
                ),
                name="finance_recurring_category",
                violation_error_message=LEDGER_CATEGORY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(flow=LedgerFlow.TRANSFER, to_wallet__isnull=False)
                    | models.Q(flow__in=CategoryFlow.values, to_wallet__isnull=True)
                ),
                name="finance_recurring_transfer",
                violation_error_message=RECURRING_TRANSFER_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(to_wallet__isnull=True)
                | ~models.Q(wallet=models.F("to_wallet")),
                name="finance_recurring_distinct_wallets",
                violation_error_message=RECURRING_TRANSFER_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(amount__isnull=True) | models.Q(amount__gt=0),
                name="finance_recurring_amount_positive",
                violation_error_message=LEDGER_AMOUNT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(amount__isnull=True) | models.Q(amount__lt=AMOUNT_LIMIT),
                name="finance_recurring_amount_limit",
                violation_error_message=AMOUNT_LIMIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(every__range=(RECURRING_EVERY_MIN, RECURRING_EVERY_MAX)),
                name="finance_recurring_every_range",
                violation_error_message=RECURRING_EVERY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(last_on__isnull=True)
                | models.Q(last_on__gte=models.F("first_on")),
                name="finance_recurring_last_on_order",
                violation_error_message=RECURRING_LAST_BEFORE_FIRST_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(first_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_recurring_first_on_range",
                violation_error_message=RECURRING_DATE_RANGE_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(last_on__isnull=True)
                | models.Q(last_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_recurring_last_on_range",
                violation_error_message=RECURRING_DATE_RANGE_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(remind_from__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_recurring_remind_from_range",
                violation_error_message=RECURRING_DATE_RANGE_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class RecurringTurn(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    recurring = models.ForeignKey(
        Recurring, models.CASCADE, related_name="turns", verbose_name="khoản lặp lại"
    )
    due_on = models.DateField("ngày đến hạn")
    state = models.CharField("trạng thái", max_length=10, choices=TurnState.choices)
    entry = models.ForeignKey(
        LedgerEntry,
        models.SET_NULL,
        related_name="+",
        null=True,
        blank=True,
        verbose_name="giao dịch",
    )
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "lần đến hạn"
        verbose_name_plural = "lần đến hạn"
        constraints = [
            models.UniqueConstraint(
                fields=["recurring", "due_on"],
                name="finance_turn_unique_due",
                violation_error_message=RECURRING_TURN_DUPLICATE_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(entry__isnull=True) | models.Q(state=TurnState.RECORDED),
                name="finance_turn_entry_only_recorded",
                violation_error_message=RECURRING_TURN_ENTRY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(due_on__range=(FIRST_OPENED_ON, LAST_OPENED_ON)),
                name="finance_turn_due_on_range",
                violation_error_message=RECURRING_TURN_DATE_RANGE_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)
