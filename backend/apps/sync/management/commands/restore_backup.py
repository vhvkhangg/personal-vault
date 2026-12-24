"""List the backups this computer can restore, or restore a chosen one with the app stopped:
this machine's own, or any machine's when no old database says which one this was."""

from argparse import ArgumentParser
from contextlib import suppress
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import services
from apps.vault import services as vault


def _with_hint(error: services.BackupError) -> str:
    """The text of the error, with the option of this command that helps."""
    text = str(error)
    if isinstance(error, services.SyncFolderUnreadable):
        return f"{text.removesuffix('.')}, hoặc chỉ rõ thư mục sao lưu bằng --folder."
    if isinstance(error, services.NoBackupsFound):
        return f"{text.removesuffix('.')}, hoặc chỉ rõ bằng --folder."
    if isinstance(error, services.BackupNotListed):
        return f"{text} Xem tên các bản sao lưu bằng --list."
    if isinstance(error, services.MissingOwnBundles):
        hint = "Nếu các gói này đã mất hẳn, chạy lại lệnh với --give-up."
        return f"{error.reason} {hint} {error.waiting_note}".rstrip()
    return text


class Command(BaseCommand):
    help = (
        "Liệt kê hoặc khôi phục các bản sao lưu mã hóa của máy này; trên máy mới hoặc khi dữ "
        "liệu cũ đã hỏng: của mọi máy."
    )
    # Django's checks open the live database, which may be the very file that is damaged.
    requires_system_checks = ()

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("name", nargs="?", help="Tên file sao lưu (xem bằng --list).")
        parser.add_argument("--list", action="store_true", help="Liệt kê các bản sao lưu.")
        parser.add_argument("--yes", action="store_true", help="Không hỏi xác nhận.")
        parser.add_argument(
            "--give-up",
            action="store_true",
            help="Khôi phục và bỏ hẳn các gói của máy này mà bản sao lưu không có (xem hướng dẫn).",
        )
        parser.add_argument(
            "--folder",
            help="Thư mục đồng bộ có bản sao lưu, ví dụ G:\\My Drive\\PersonalVault. Chỉ dùng "
            "cho máy mới, khi dữ liệu cũ đã hỏng hoặc khi không đọc được thư mục đang dùng.",
        )

    def _announce(self, choice: services.RestoreChoice) -> bool:
        for note in services.restore_notes(choice):
            self.stdout.write(note)
        return True

    def _confirm(self, choice: services.RestoreChoice) -> bool:
        self._announce(choice)
        backup = choice.backup
        self.stdout.write(
            f"Khôi phục bản ngày {backup.local_time:%Y-%m-%d %H:%M:%S}? Gõ yes để tiếp tục."
        )
        try:
            return input().strip() == "yes"
        except EOFError:
            return False

    def handle(self, *args: Any, **options: Any) -> None:
        name = options["name"]
        listing = options["list"]
        yes = options["yes"]
        give_up = options["give_up"]
        if (listing and (name or yes or give_up)) or (not listing and not name):
            raise CommandError(
                "Dùng --list hoặc nhập tên file sao lưu, có thể kèm --yes và --give-up; cả hai "
                "cách đều kèm được --folder."
            )
        folder = options["folder"]
        try:
            # Asked here to tell the owner. The services below do it again in any case, and refuse
            # with the reason when it fails, a restore only after it removed old plain copies.
            with suppress(services.BackupError):
                if services.finish_cut_off_restore():
                    self.stdout.write(
                        "Lần khôi phục trước bị dừng giữa chừng; dữ liệu cũ đã được đặt lại."
                    )
            if listing:
                for copy in services.list_backups(folder=folder):
                    date = f"{copy.local_time:%Y-%m-%d %H:%M:%S}"
                    self.stdout.write(f"{copy.name}  {date}  {copy.size} byte")
                return
            restore = services.restore_backup_giving_up if give_up else services.restore_backup
            restored = restore(
                name,
                now=vault.clock.now(),
                confirm=self._announce if yes else self._confirm,
                folder=folder,
            )
        except services.BackupError as error:
            raise CommandError(_with_hint(error)) from None
        self.stdout.write("Đã khôi phục. Hãy mở lại Personal Vault." if restored else "Đã hủy.")
