"""List the backups this computer can restore, or restore a chosen one with the app stopped:
this machine's own, or any machine's when no old database says which one this was."""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import services
from apps.vault import services as vault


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
        if choice.takes_over:
            machine = choice.backup.machine
            self.stdout.write(
                f"Máy này sẽ trở thành “{machine}”. Chỉ làm vậy khi máy “{machine}” cũ đã hỏng "
                "hoặc không dùng nữa: hai máy cùng tên sẽ làm hỏng đồng bộ."
            )
        if choice.sets_aside:
            self.stdout.write(
                "Dữ liệu đang có trên máy này được cất sang file before-restore, không bị xóa."
            )
        if not choice.is_machine_known:
            self.stdout.write(
                "Chỉ khôi phục khi Google Drive đã tải xong thư mục PV-Sync. Gói nào đến muộn "
                "hơn sẽ bị bỏ qua."
            )
        if choice.is_waiting_lost:
            self.stdout.write(
                "Không đọc được một gói đang chờ gửi trong dữ liệu cũ; phần đó chỉ còn trong "
                "file before-restore."
            )
        if choice.given_up:
            first, last = choice.given_up[0], choice.given_up[-1]
            numbers = f"gói {first:06d}" if first == last else f"các gói từ {first:06d} trở đi"
            self.stdout.write(
                f"Bỏ hẳn {numbers} của máy này. Những gì máy kia chưa nhận từ các gói này "
                "sẽ mất; những gì nó đã nhận sẽ được gửi lại ở lần đồng bộ tới."
            )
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
            raise CommandError(str(error)) from None
        self.stdout.write("Đã khôi phục. Hãy mở lại Personal Vault." if restored else "Đã hủy.")
