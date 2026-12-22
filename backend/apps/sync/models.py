"""Local bookkeeping for sync, backup, conflicts and lost-bundle recovery."""

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from django.db import models

from apps.sync.backups import MACHINE_NAME_MAX_LENGTH
from apps.sync.backups import MACHINE_NAME_PATTERN as MACHINE_NAME_PATTERN
from apps.vault.selectors import ENTRY_ENTITY
from shared.ids import new_id


def hide_key(entity: str, entity_id: uuid.UUID) -> str:
    """Local JSON key for pending/taken hides: bare id for entries, '<entity>:<id>' otherwise."""
    return str(entity_id) if entity == ENTRY_ENTITY else f"{entity}:{entity_id}"


def parse_hide_key(key: str) -> tuple[str, uuid.UUID]:
    """Read a key from pending/taken hides; bare ids stored before this change are entries."""
    if ":" in key:
        entity, raw_id = key.split(":", 1)
        return entity, uuid.UUID(raw_id)
    return ENTRY_ENTITY, uuid.UUID(key)


def merge_hides(base: dict[str, bool], added: dict[str, bool]) -> dict[str, bool]:
    """Combine hide maps so hides only grow and NSFW wins over plain PRIVATE."""
    merged = dict(base)
    for key, nsfw in added.items():
        merged[key] = merged.get(key, False) or bool(nsfw)
    return merged


TookInput = Mapping[tuple[str, uuid.UUID], Iterable[uuid.UUID]] | Iterable[Mapping[str, Any]] | None


def took_map(raw: TookInput) -> dict[tuple[str, uuid.UUID], set[uuid.UUID]]:
    """Parse a saved, received or mapped delete list (`{entity, id, rev}` or `revs`)."""
    result: dict[tuple[str, uuid.UUID], set[uuid.UUID]] = {}
    if not raw:
        return result
    if isinstance(raw, Mapping):
        for key, revs in raw.items():
            if revs:
                result[key] = set(revs)
        return result
    for entry in raw:
        key = (str(entry["entity"]), uuid.UUID(str(entry["id"])))
        revs = result.setdefault(key, set())
        if "revs" in entry:
            revs.update(uuid.UUID(str(rev)) for rev in entry["revs"])
        elif "rev" in entry:
            revs.add(uuid.UUID(str(entry["rev"])))
    return result


def serialize_took(
    entries: Mapping[tuple[str, uuid.UUID], Iterable[uuid.UUID]],
) -> list[dict[str, Any]]:
    """Format a delete list for bundles and `sync.Tombstone`: `[{entity, id, revs}]`."""
    return [
        {"entity": entity, "id": str(entity_id), "revs": sorted({str(rev) for rev in revs})}
        for (entity, entity_id), revs in sorted(
            entries.items(), key=lambda pair: (pair[0][0], str(pair[0][1]))
        )
        if revs
    ]


def outbox_took(
    entries: Mapping[tuple[str, uuid.UUID], Iterable[uuid.UUID]],
) -> list[dict[str, str]]:
    """Format a delete list for `vault.SyncChange.took`: `[{entity, id, rev}]`."""
    return [
        {"entity": entity, "id": str(entity_id), "rev": rev}
        for (entity, entity_id), revs in sorted(
            entries.items(), key=lambda pair: (pair[0][0], str(pair[0][1]))
        )
        for rev in sorted({str(value) for value in revs})
    ]


def merge_took_map(
    base: TookInput, added: TookInput
) -> dict[tuple[str, uuid.UUID], set[uuid.UUID]]:
    merged = took_map(base)
    for key, revs in took_map(added).items():
        merged.setdefault(key, set()).update(revs)
    return merged


def merge_took(base: TookInput, added: TookInput) -> list[dict[str, Any]]:
    return serialize_took(merge_took_map(base, added))


def new_here_digest(items: Iterable[tuple[str, uuid.UUID, uuid.UUID]]) -> str:
    """Deterministic digest of the `(entity, id, rev)` set that a delete would remove here."""
    entries = sorted({(entity, str(entity_id), str(rev)) for entity, entity_id, rev in items})
    if not entries:
        return ""
    payload = json.dumps(entries, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class BackupProblem(models.TextChoices):
    NOT_SET_UP = "not_set_up", "Máy này chưa bật đồng bộ: bấm “Bật đồng bộ” ở trang Đồng bộ."
    FOLDER = "folder", "Không đọc, ghi hoặc dọn được thư mục sao lưu trong thư mục đồng bộ."
    DAMAGED_COPY = "damaged_copy", "Bản sao cơ sở dữ liệu không toàn vẹn."
    CHECK_FAILED = "check_failed", "Không xác minh được bản sao lưu vừa ghi."
    UNEXPECTED = "unexpected", "Lần sao lưu gặp lỗi không lường trước; thử lại bằng nút."


class Machine(models.Model):
    """This machine: its name (in the bundle file names), a random id that tells two
    machines of the same name apart, and the last bundle number it wrote. One row."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(
        verbose_name="tên máy",
        help_text="Ví dụ: desktop hoặc laptop.",
        max_length=MACHINE_NAME_MAX_LENGTH,
        unique=True,
    )
    machine_id = models.UUIDField(default=uuid.uuid4, editable=False)
    sequence = models.PositiveIntegerField(default=0, editable=False)
    fresh_from = models.PositiveIntegerField(
        verbose_name="số gói sau khôi phục", default=0, editable=False
    )
    last_push_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_backup_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_backup_name = models.CharField(max_length=44, blank=True, editable=False)
    backup_problem = models.CharField(
        max_length=20, choices=BackupProblem.choices, blank=True, editable=False
    )
    backup_problem_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "máy này"
        verbose_name_plural = "máy này"

    def __str__(self) -> str:
        return self.name  # a machine name, chosen by the owner: no record data


class OutgoingBundle(models.Model):
    """A sealed bundle committed on this machine and waiting to reach PV-Sync.

    Pattern: transactional outbox — at most one row waits while a push is backed up and
    written to PV-Sync, so a retry always delivers the exact same bytes.
    """

    sequence = models.PositiveIntegerField(verbose_name="gói số", primary_key=True)
    data = models.BinaryField(verbose_name="dữ liệu")
    created_at = models.DateTimeField(verbose_name="lúc tạo")

    class Meta:
        verbose_name = "gói chờ gửi"
        verbose_name_plural = "gói chờ gửi"

    def __str__(self) -> str:
        return str(self.sequence)


class ReceivedBundle(models.Model):
    """Receipt or give-up record for a peer bundle or this machine's own history.

    Bundle contents stay in the folder; apply opens the file again.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    machine = models.CharField(verbose_name="máy gửi", max_length=MACHINE_NAME_MAX_LENGTH)
    sequence = models.PositiveIntegerField(verbose_name="gói số")
    received_at = models.DateTimeField(verbose_name="lúc nhận")
    applied_at = models.DateTimeField(verbose_name="lúc áp dụng", null=True, blank=True)
    given_up_at = models.DateTimeField(verbose_name="lúc bỏ hẳn", null=True, blank=True)
    # Record hide key (`hide_key`) to NSFW flag. A hide can stay pending after apply if absent.
    pending_hides = models.JSONField(verbose_name="lệnh ẩn đang chờ", default=dict, blank=True)
    # The pending hides inherited from given-up bundles, until this bundle applies.
    taken_hides = models.JSONField(verbose_name="lệnh ẩn đã nhận", default=dict, blank=True)

    class Meta:
        verbose_name = "gói đã nhận"
        verbose_name_plural = "gói đã nhận"
        constraints = [
            models.UniqueConstraint(
                fields=["machine", "sequence"],
                name="sync_received_once",
                violation_error_message="Gói này đã nhận rồi.",
            )
        ]

    def __str__(self) -> str:
        return f"{self.machine}-{self.sequence}"


class SeenBundle(models.Model):
    """A readable peer bundle seen ahead of a gap, never a receipt.

    Keeps the file's SHA-256 digest and `gives_up` so later pulls skip re-opening unchanged
    files, and its verified hides so they stay enforced until receipt or give-up.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    machine = models.CharField(verbose_name="máy gửi", max_length=MACHINE_NAME_MAX_LENGTH)
    sequence = models.PositiveIntegerField(verbose_name="gói số")
    digest = models.CharField(verbose_name="mã băm", max_length=64)
    replaced = models.BooleanField(verbose_name="đã bị thay", default=False)
    gives_up = models.PositiveIntegerField(verbose_name="bỏ từ gói", null=True, blank=True)
    # Record hide key (`hide_key`) to NSFW flag, same shape as `ReceivedBundle.pending_hides`.
    hides = models.JSONField(verbose_name="lệnh ẩn", default=dict, blank=True)

    class Meta:
        verbose_name = "gói đọc trước"
        verbose_name_plural = "gói đọc trước"
        constraints = [
            models.UniqueConstraint(
                fields=["machine", "sequence"],
                name="sync_seen_once",
                violation_error_message="Gói này đã đọc trước rồi.",
            )
        ]

    def __str__(self) -> str:
        return f"{self.machine}-{self.sequence}"


class ProblemKind(models.TextChoices):
    GAP = "gap", "thiếu gói"
    UNREADABLE = "unreadable", "gói không mở được"
    UNKNOWN_FORMAT = "unknown_format", "gói lạ"
    OTHER_PASSPHRASE = "other_passphrase", "thiếu chìa khóa của máy kia"
    NEWER_APP = "newer_app", "app mới hơn"
    SAME_NAME = "same_name", "trùng tên máy"
    OWN_PASSPHRASE = "own_passphrase", "thiếu chìa khóa của máy này"
    FOLDER = "folder", "lỗi thư mục"
    CANNOT_APPLY = "cannot_apply", "gói không áp dụng được"
    UNEXPECTED = "unexpected", "lỗi không lường trước"


ASKABLE = frozenset(
    {
        ProblemKind.GAP,
        ProblemKind.UNREADABLE,
        ProblemKind.UNKNOWN_FORMAT,
        ProblemKind.CANNOT_APPLY,
    }
)


class SyncProblem(models.Model):
    """The latest problem with one machine's bundles (or this machine's own); gone once
    the next sync no longer meets it."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    machine = models.CharField(verbose_name="máy", max_length=MACHINE_NAME_MAX_LENGTH, unique=True)
    kind = models.CharField(verbose_name="vấn đề", max_length=20, choices=ProblemKind.choices)
    sequence = models.PositiveIntegerField(verbose_name="gói số", null=True, blank=True)
    seen_at = models.DateTimeField(verbose_name="lúc thấy")

    class Meta:
        verbose_name = "vấn đề đồng bộ"
        verbose_name_plural = "vấn đề đồng bộ"

    def __str__(self) -> str:
        return f"{self.machine}: {self.kind}"


class ConflictKind(models.TextChoices):
    BOTH_EDITED = "both_edited", "cả hai máy cùng sửa"
    DELETED_HERE = "deleted_here", "máy này đã xóa, máy kia sửa"
    DELETED_THERE = "deleted_there", "máy kia đã xóa, máy này sửa"
    DELETED_WITH_NEW = "deleted_with_new", "máy kia đã xóa, máy này có thêm thứ gắn với nó"
    NEVER_HERE = "never_here", "máy này chưa từng có bản ghi này"
    CLASH = "clash", "trùng với một bản ghi ở máy này"
    MISSING_LINK = "missing_link", "thiếu bản ghi liên kết"


class ConflictClosed(models.TextChoices):
    RESOLVED_THERE = "resolved_there", "giải quyết ở máy kia"
    APPLIED = "applied", "đã áp dụng khi đủ liên kết"
    APPLIED_AFTER_CLASH = "applied_after_clash", "đã áp dụng khi hết trùng"
    KEPT_HERE = "kept_here", "giữ bản máy này"
    TOOK_THERE = "took_there", "lấy bản máy kia"


class Conflict(models.Model):
    """A record the other machine changed that cannot be applied here as it is: this
    machine's version stays untouched until the owner chooses (slice 5: keep it or take
    the other) or the other machine resolves it. `incoming` is the other machine's item
    (its record included): read only through the PRIVATE-mode selectors."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entity = models.CharField(verbose_name="loại bản ghi", max_length=100)
    entity_id = models.UUIDField(verbose_name="ID bản ghi")
    kind = models.CharField(
        verbose_name="loại xung đột", max_length=20, choices=ConflictKind.choices
    )
    machine = models.CharField(verbose_name="máy kia", max_length=MACHINE_NAME_MAX_LENGTH)
    sequence = models.PositiveIntegerField(verbose_name="gói số")
    local_rev = models.UUIDField(verbose_name="phiên bản máy này", null=True, blank=True)
    incoming = models.TextField(
        verbose_name="bản máy kia"
    )  # the item as JSON text (`incoming_item`)
    detected_at = models.DateTimeField(verbose_name="lúc phát hiện")
    closed_at = models.DateTimeField(verbose_name="lúc đóng", null=True, blank=True)
    closed_how = models.CharField(
        verbose_name="cách giải quyết", max_length=20, choices=ConflictClosed.choices, blank=True
    )

    class Meta:
        verbose_name = "xung đột"
        verbose_name_plural = "xung đột"
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "entity_id"],
                condition=models.Q(closed_at__isnull=True),
                name="sync_one_open_conflict",
                violation_error_message="Bản ghi này đã có một xung đột đang mở.",
            )
        ]

    def __str__(self) -> str:
        return str(self.id)  # the record may be PRIVATE: its id only

    def incoming_item(self) -> dict[str, Any]:
        item: dict[str, Any] = json.loads(self.incoming)
        return item


class Tombstone(models.Model):
    """The rev of a record deleted by an applied bundle, so a later change based on that
    deletion (a restore) applies. Records deleted here keep theirs in the outbox."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entity = models.CharField(verbose_name="loại bản ghi", max_length=100)
    entity_id = models.UUIDField(verbose_name="ID bản ghi")
    rev = models.UUIDField(verbose_name="phiên bản")
    deleted_at = models.DateTimeField(verbose_name="lúc xóa")
    took = models.JSONField(verbose_name="thứ bị xóa theo", default=list, blank=True)

    class Meta:
        verbose_name = "bản ghi đã xóa"
        verbose_name_plural = "bản ghi đã xóa"
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "entity_id"],
                name="sync_one_tombstone",
                violation_error_message="Bản ghi này đã được ghi nhận là xóa hẳn.",
            )
        ]

    def __str__(self) -> str:
        return str(self.id)


class AppliedChange(models.Model):
    """Revision history from an applied item (peer or replayed own), without the record itself."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    machine = models.CharField(verbose_name="máy gửi", max_length=MACHINE_NAME_MAX_LENGTH)
    sequence = models.PositiveIntegerField(verbose_name="gói số")
    entity = models.CharField(verbose_name="loại bản ghi", max_length=100)
    entity_id = models.UUIDField(verbose_name="ID bản ghi")
    revs = models.JSONField(verbose_name="phiên bản")

    class Meta:
        verbose_name = "thay đổi đã áp dụng"
        verbose_name_plural = "thay đổi đã áp dụng"
        indexes = [
            models.Index(fields=["machine", "sequence"], name="sync_applied_stream"),
            models.Index(fields=["entity", "entity_id"], name="sync_applied_entity"),
        ]

    def __str__(self) -> str:
        return str(self.id)


class GiveUp(models.Model):
    """A pending ask or declaration, or a closed range whose applied items go back."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    machine = models.CharField(verbose_name="máy", max_length=MACHINE_NAME_MAX_LENGTH)
    from_sequence = models.PositiveIntegerField(verbose_name="từ gói")
    before_sequence = models.PositiveIntegerField(
        verbose_name="đến trước gói", null=True, blank=True
    )
    asked_at = models.DateTimeField(verbose_name="lúc hỏi", null=True, blank=True)
    asked_in = models.PositiveIntegerField(verbose_name="hỏi trong gói", null=True, blank=True)
    declared_in = models.PositiveIntegerField(verbose_name="báo trong gói", null=True, blank=True)
    resent_in = models.PositiveIntegerField(verbose_name="gửi lại trong gói", null=True, blank=True)

    class Meta:
        verbose_name = "lần bỏ gói"
        verbose_name_plural = "lần bỏ gói"
        constraints = [
            models.UniqueConstraint(
                fields=["machine"],
                condition=models.Q(before_sequence__isnull=True),
                name="sync_one_open_give_up",
                violation_error_message="Máy này đã có một lần bỏ gói đang chờ.",
            )
        ]

    def __str__(self) -> str:
        return str(self.id)
