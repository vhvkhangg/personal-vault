# Plan: finance services and admin become packages (move only)

**Goal**: `backend/apps/finance/services.py` (675 lines) and `admin.py` (1,118 lines) with `admin_wallet_checks.py` (536) are split by topic, as `people` has them, before four slices add to them. **Nothing changes for the owner**: no behaviour, text, URL, migration or test expectation.
Read first: `backend/apps/people/services/__init__.py` and `backend/apps/people/admin/__init__.py` (the pattern: submodules by topic, one public face), `.claude/rules/coding-principles.md`.

## Code
- `finance/services/`: `wallets.py`, `categories.py`, `ledger.py` (entries, the mark "không trùng"), `wallet_checks.py`. Each error class goes with the rule that raises it; one that several files need lives in the lowest of them, with no import cycle and no new catch-all file unless a cycle would follow.
  `services/__init__.py` re-exports every name that is used outside the package today (apps, `sync`, `vault`, tests, canary), with `__all__` as `people` does. Private helpers stay private to their file; one that a second file needs loses its underscore.
- `finance/admin/`: `wallets.py`, `categories.py`, `ledger.py`, `report.py` (`report_view` as a mixin of the ledger admin, in the way `WalletChecksAdminMixin` is one), `duplicates.py` (the same for `duplicates_view`, its row views and its texts), `wallet_checks.py` (today's `admin_wallet_checks.py`). `admin/__init__.py` imports them so that every admin is registered, and re-exports the names used outside (`WALLET_DATE_REQUIRED`, `WalletAdmin`, …).
- Code is moved as it stands, comments included. Only imports, the lost underscores and the two mixins change. No renaming, no "improvements".
- `selectors.py`: `_ledger_sum` and `_wallet_sort_key` become `ledger_sum` and `wallet_sort_key` (used by `reports.py`).
- `pyproject.toml`: `(admin_wallet_checks)` leaves the layer list of import-linter.
- Tests change only in import paths, and only where a private place was named.

## Checks to run
`uv run pytest backend/apps/finance backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_outbox_complete.py`; `backend/apps/sync/tests/test_round_trip.py`, `test_pick_fields.py`; `backend/apps/vault/tests/test_stale_admin.py`, `test_stale_delete.py`; the light `check.py` steps (import contracts, types, lint, migrations).

## Done when
All of it passes, `makemigrations --check` finds nothing, no file of the two packages is over about 450 lines (`ledger.py` of the admin may be), and the old files are gone.
