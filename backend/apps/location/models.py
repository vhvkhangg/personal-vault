from django.db import models
from django.db.models import F, Q

from apps.vault.models import Entry
from shared.money import AMOUNT_LIMIT
from shared.partial_date import PartialDateField

STREET_MAX = 200
VIETNAM_CODE = "VN"
VND_CODE = "VND"
REVIEW_MAX = 20_000
COORDINATE_PLACES = 6
LATITUDE_MAX = 90
LONGITUDE_MAX = 180
COORDINATES_MESSAGE = "Tọa độ là vĩ độ, kinh độ dạng số thập phân, ví dụ: 10.772300, 106.698000."
COORDINATES_HELP = (
    "Vĩ độ, kinh độ. Ví dụ: 10.772300, 106.698000. Trên Google Maps, nhấp chuột phải "
    "vào điểm rồi nhấp dòng số đầu tiên để chép. Dán cả link dài của Google Maps cũng được."
)
PRICE_HELP = "Cho một người, một vé hoặc một đêm. Ví dụ: 45.000 hoặc 50.000 - 80.000."
PRICE_MESSAGE = "Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước."
WARD_PROVINCE_HELP = "Để trống ô Tỉnh/thành thì app tự điền."
WARD_PROVINCE_MESSAGE = f"Phường/xã cần có tỉnh/thành. {WARD_PROVINCE_HELP}"
STREET_HELP = "Ví dụ: 12 Hoa Sữa. Ở nước ngoài thì ghi cả địa chỉ ở đây."
LAST_VISITED_HELP = (
    "Ví dụ: 20/12/2026, 12/2026 hoặc 2026. Lần sau ghé lại thì sửa ngày ở đây. "
    "Điền ngày thì trạng thái tự thành Đã đến."
)


def closed_name(name: str, *, closed: bool) -> str:
    return f"{name} (đã sáp nhập)" if closed else name


class Province(models.Model):
    id = models.UUIDField("mã định danh", primary_key=True, editable=False)
    code = models.CharField("mã", max_length=2, unique=True)
    name = models.CharField("tên", max_length=100)
    short_name = models.CharField("tên ngắn", max_length=100)
    position = models.PositiveIntegerField("thứ tự")
    closed = models.BooleanField("đã sáp nhập", default=False)

    class Meta:
        verbose_name = "tỉnh/thành"
        verbose_name_plural = "tỉnh/thành"
        ordering = ("position",)

    def __str__(self) -> str:
        return closed_name(self.name, closed=self.closed)


class Ward(models.Model):
    id = models.UUIDField("mã định danh", primary_key=True, editable=False)
    code = models.CharField("mã", max_length=5, unique=True)
    name = models.CharField("tên", max_length=100)
    short_name = models.CharField("tên ngắn", max_length=100)
    normalized = models.CharField("tên để tìm", max_length=100)
    province = models.ForeignKey(Province, on_delete=models.PROTECT, verbose_name="tỉnh/thành")
    position = models.PositiveIntegerField("thứ tự")
    closed = models.BooleanField("đã sáp nhập", default=False)

    class Meta:
        verbose_name = "phường/xã"
        verbose_name_plural = "phường/xã"
        ordering = ("position",)

    def __str__(self) -> str:
        return closed_name(f"{self.name} — {self.province.name}", closed=self.closed)


class PlaceType(models.TextChoices):
    FOOD = "food", "Quán ăn"
    DRINK = "drink", "Quán nước"
    STAY = "stay", "Chỗ ở"
    SIGHT = "sight", "Tham quan"
    NATURE = "nature", "Thiên nhiên"
    SHOPPING = "shopping", "Mua sắm"
    FUN = "fun", "Vui chơi"
    OTHER = "other", "Khác"


class PlaceStatus(models.TextChoices):
    WANT = "want", "Muốn đến"
    VISITED = "visited", "Đã đến"


class Place(Entry):
    entry_ptr = models.OneToOneField(
        Entry, on_delete=models.CASCADE, parent_link=True, primary_key=True,
        related_name="+", editable=False,
    )  # fmt: skip
    place_type = models.CharField(
        "loại", max_length=8, choices=PlaceType, blank=True,
        help_text="Quán nước gồm cà phê, trà sữa, quán bar. Chi tiết hơn thì thêm tag.",
    )  # fmt: skip
    status = models.CharField("trạng thái", max_length=7, choices=PlaceStatus, blank=True)
    last_visited_on = PartialDateField("ghé gần nhất", help_text=LAST_VISITED_HELP)
    street = models.CharField(
        "số nhà, đường", max_length=STREET_MAX, blank=True,
        help_text=STREET_HELP,
    )  # fmt: skip
    ward = models.ForeignKey(
        Ward, on_delete=models.PROTECT, null=True, blank=True, verbose_name="phường/xã",
        related_name="+", limit_choices_to={"closed": False},
        help_text=(
            "Gõ vài chữ của tên, ví dụ: bến thành. Theo danh sách từ 01/07/2025 "
            "(không còn quận/huyện). Chọn phường/xã thì tỉnh/thành tự điền."
        ),
    )  # fmt: skip
    province = models.ForeignKey(
        Province, on_delete=models.PROTECT, null=True, blank=True, verbose_name="tỉnh/thành",
        related_name="+", help_text="Ví dụ: Tỉnh Lâm Đồng. Dùng khi chưa biết phường/xã.",
    )  # fmt: skip
    country = models.ForeignKey(
        "vault.Country", on_delete=models.PROTECT, null=True, blank=True, verbose_name="quốc gia",
        related_name="+",
    )  # fmt: skip
    latitude = models.DecimalField(
        "vĩ độ", max_digits=9, decimal_places=COORDINATE_PLACES, null=True, blank=True
    )
    longitude = models.DecimalField(
        "kinh độ", max_digits=9, decimal_places=COORDINATE_PLACES, null=True, blank=True
    )
    price_low = models.PositiveBigIntegerField("giá thấp nhất", null=True, blank=True)
    price_high = models.PositiveBigIntegerField("giá cao nhất", null=True, blank=True)
    currency = models.ForeignKey(
        "vault.Currency",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name="tiền tệ",
        related_name="+",
    )
    review = models.TextField(
        "nhận xét", blank=True, help_text="Món nên gọi, giờ mở cửa, đi cùng ai… Để trống được."
    )

    class Meta:
        verbose_name = "địa điểm"
        verbose_name_plural = "địa điểm"
        constraints = [
            models.CheckConstraint(
                condition=Q(latitude__isnull=True, longitude__isnull=True)
                | Q(
                    latitude__isnull=False,
                    longitude__isnull=False,
                    latitude__range=(-LATITUDE_MAX, LATITUDE_MAX),
                    longitude__range=(-LONGITUDE_MAX, LONGITUDE_MAX),
                ),
                name="location_place_coordinates",
                violation_error_message=COORDINATES_MESSAGE,
            ),
            models.CheckConstraint(
                condition=Q(ward__isnull=True) | Q(province__isnull=False),
                name="location_place_ward_needs_province",
                violation_error_message=WARD_PROVINCE_MESSAGE,
            ),
            models.CheckConstraint(
                condition=Q(price_low__isnull=True, price_high__isnull=True, currency__isnull=True)
                | Q(
                    price_low__isnull=False,
                    currency__isnull=False,
                    price_low__lt=AMOUNT_LIMIT,
                ),
                name="location_place_price_currency",
                violation_error_message=PRICE_MESSAGE,
            ),
            models.CheckConstraint(
                condition=Q(price_high__isnull=True)
                | Q(price_high__gt=F("price_low"), price_high__lt=AMOUNT_LIMIT),
                name="location_place_price_order",
                violation_error_message=PRICE_MESSAGE,
            ),
        ]
