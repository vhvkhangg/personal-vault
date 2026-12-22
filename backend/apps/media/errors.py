from apps.media.models import (
    DUPLICATE_PICTURE_MESSAGE,
    PRIVATE_NOT_PRIMARY_MESSAGE,
)
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE, NotFoundError, VaultError


class FileError(VaultError):
    def __init__(self, file_name: str) -> None:
        super().__init__(self.public_message)
        self.file_name = file_name


class NoPicture(VaultError):
    public_message = "Chọn ít nhất một ảnh."


class TooManyFiles(VaultError):
    public_message = "Mỗi lần thêm tối đa 10 ảnh và 200 MB; hãy chia thành nhiều lần."


class UploadTooLarge(TooManyFiles):
    pass


class NotAPicture(FileError):
    public_message = "Tệp này không phải ảnh JPG, PNG, WebP hoặc GIF."


class PictureTooBig(FileError):
    public_message = "Ảnh lớn quá 30 MB."


class TooManyPixels(FileError):
    public_message = "Ảnh quá lớn: tối đa 64 megapixel."


class DamagedPicture(FileError):
    public_message = "Ảnh bị hỏng, không mở được."


class DuplicatePicture(FileError):
    public_message = DUPLICATE_PICTURE_MESSAGE


class PrivateDuplicatePicture(DuplicatePicture):
    public_message = PRIVATE_EXACT_MESSAGE


class PrivateNotPrimary(VaultError):
    public_message = PRIVATE_NOT_PRIMARY_MESSAGE


class MediaFileMissing(VaultError):
    public_message = "Ảnh chưa tải về máy này. Hãy chờ Google Drive tải xong."


class MediaKeyMissing(VaultError):
    public_message = (
        "Máy này chưa có khóa ảnh: mở khóa chế độ riêng tư (PIN) để thêm ảnh đầu tiên, "
        "hoặc chờ Google Drive tải khóa về."
    )


class MediaCannotOpen(VaultError):
    public_message = (
        "Không mở được ảnh: tệp bị hỏng hoặc thiếu chìa khóa đã khóa ảnh. "
        "Google Drive đang tải thì đợi một lát; nếu vẫn vậy, chép các file "
        "PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
    )


class MediaNotFound(NotFoundError):
    """A missing or invisible image."""


class MediaUnhideWaitsForHide(VaultError):
    """Un-hiding would undo a verified hide waiting for sync."""

    public_message = "Ảnh này đang chờ lệnh ẩn từ máy kia: đồng bộ xong rồi thử lại."
