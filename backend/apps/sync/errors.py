"""The errors of `sync` that its adapters raise too: they may not import the services."""

from __future__ import annotations


class SyncError(Exception):
    public_message = "Đồng bộ chưa xong."


class MachineBusy(SyncError):
    """Nothing is known about the file: never "damaged", "missing a key" or "lost"."""

    public_message = "Máy đang quá bận nên chưa mở được tệp đã khóa. Đợi một lát rồi thử lại."
