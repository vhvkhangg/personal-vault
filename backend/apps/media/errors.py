from apps.media.models import CAPTION_MAX_LENGTH, DUPLICATE_PICTURE_MESSAGE
from apps.vault.selectors import NotFoundError, VaultError


class InvalidMediaValue(VaultError, ValueError):
    """A media field has the wrong type, length, or an unknown key."""

    public_message = "Thông tin của ảnh không hợp lệ."


class CaptionTooLong(InvalidMediaValue):
    public_message = f"Chú thích dài quá {CAPTION_MAX_LENGTH} ký tự."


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


class PictureInTrash(FileError):
    public_message = "Ảnh này đang ở trong Thùng rác. Khôi phục nó thay vì thêm lại."


class MediaFileMissing(VaultError):
    public_message = "Ảnh chưa tải về máy này. Hãy chờ Google Drive tải xong."


class MediaCannotOpen(VaultError):
    public_message = (
        "Không mở được ảnh: tệp bị hỏng hoặc thiếu chìa khóa đã khóa ảnh. "
        "Google Drive đang tải thì đợi một lát; nếu vẫn vậy, chép các file "
        "PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
    )


class CheckRunning(VaultError):
    """ "Kiểm tra kỹ" or "Sửa" was pressed while one of them works."""

    public_message = "Đang kiểm tra rồi. Chờ xong rồi bấm lại."


class MediaNotFound(NotFoundError):
    """A missing or invisible image."""
