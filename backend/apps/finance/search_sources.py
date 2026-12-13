"""The wallet's own note augments the vault search document."""

from collections.abc import Iterable

from apps.finance.models import Wallet
from apps.vault.models import Entry


def wallet_text(entry: Entry) -> Iterable[str]:
    note = Wallet.objects.filter(pk=entry.pk).values_list("note", flat=True).first()
    return () if note is None else (note,)
