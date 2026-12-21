# Plan pre9-3: wallets, passphrase and small privacy gaps

**Goal.** Fix findings A3, A4, A6, C7, C8 and C12 of `docs/plans/pre9-review.md`. The specs
are updated already; read only the headings named in each part. For each part: failing
tests first, then the smallest change. No new dependency, no change of the sync format.
Vietnamese texts come word for word from the specs.

## 1. A wallet's currency is fixed (A3)
Spec: `finance.md` → Models (Currency), Guards that span records, Texts, Admin.
- `update_wallet` accepts `currency` only unchanged (`WalletCurrencyFixed`); admin shows it
  read-only on the change form. Delete what becomes dead (`check_currency_change`,
  `CurrencyChangeLosesDecimals`, their tests and texts).
- `apps/finance/sync_checks.py`: `check_received_wallet`, registered next to the category
  check: another currency than the wallet here has → `IntegrityError`.
- Tests: change refused with and without entries, by service, API and admin (a forged POST
  too); the same currency sent again is fine; a received change of currency is held as a
  clash and "Giữ bản máy này" resolves it; a new received wallet is accepted.

## 2. A wallet with entries is not deleted (A4)
Spec: same headings; `vault.md` → Slice 6.
- `vault/delete_guards.py` (Pattern: Registry, like `record_checks.py`): by entry kind, a
  function that raises a `VaultError`. `trash_entry` and `purge_entry` ask it;
  `empty_trash` skips an entry it refuses. Finance registers `WalletHasEntries`, true when
  any entry names the wallet on either side, visible or not. `EntryAdminMixin` handles the
  refusal for one row and for the list action (nothing deleted, all or none); the wallet
  admin lists it with a link to the entries, as `CategoryAdmin.get_deleted_objects`.
- Sync: `check_received_wallet` also refuses a wallet trashed there while entries here name
  it. A received delete needs the same question before `delete_received` cascades: extend
  `record_checks` with a check for deletes, called where a received or chosen tombstone is
  written, raising `IntegrityError` so the clash path, its retry after the rest of the
  bundle, and `TakeClash` work as they are.
- `Wallet.closed` and `currency` help texts change: one migration of texts only (approved).
- Tests: trash refused for an entry's wallet, for a transfer's source and target, and when
  the other wallet of the transfer is trashed; allowed when empty and after its entries are
  deleted; purge and `empty_trash` with a wallet trashed before the rule; the API answers
  the module's text; other kinds are unaffected; received trash and received delete with an
  entry only here → held, entry and balances untouched; the same with the entries' deletes
  in the same bundle, in both orders → applied; keep here → the wallet comes back there.
- The canary and other fixtures that trash a wallet with entries must build that state the
  way it can still arise (received from the other machine), not by weakening the guard.

## 3. The passphrase is checked before it seals anything (A6)
Spec: `sync.md` → Slice 2, Use cases (`sync_setup`). `management/commands/sync_setup.py`,
`services/setup.py`, `services/transfer.py`, `services/backup.py`, `services/secrets.py`.
- One function answers "does this passphrase open the identity files in the folder" with
  the first machine whose file does not open or cannot be read. The command uses it before
  saving; `_claim_name`, the backup and the first sealed image use it only while this
  machine's own identity file is not in the folder. Those three report through the
  problems that exist already.
- Nothing is saved, and the machine row is not created, when the command refuses. Prompts
  go through `input`; the passphrase stays in `sensitive_variables` and out of messages.
- Tests: the wrong passphrase twice on a second machine → message with the machine's name,
  no key, no machine row, no file; the right one → saved; folder with only this machine's
  own file (a replaced computer), right and wrong; unreadable file; no file with `c`, `k`
  and another answer; `--passphrase-only` on a set-up machine; no folder → saved with the
  note; services with a wrong passphrase already stored → no identity, bundle, backup or
  image file written, and after the right one is stored the next sync works.

## 4. PRIVATE ends with the process, whatever the clock says (C12)
Spec: `privacy.md` → the mode ("PRIVATE holds only if…"), `users.md` → How the mode is
decided. `apps/users/selectors.py`, `services.py`.
- `PROCESS_ID = secrets.token_hex(16)` at import replaces `PROCESS_STARTED_AT` everywhere
  (also the `started_at` parameter); `unlock` stores it, `lock` removes it, `privacy_mode`
  requires it. The canary's "unlocked before a restart" state uses another process id.
- Tests: a session of another process is PUBLIC at any time, also when the clock moved back
  (unlock 10:05, new process at 10:03, request at 10:06); a missing or non-text id; the
  property test of `privacy_mode` keeps every rule it has.

## 5. Names and tags are read with their visibility (C7)
Spec: `.claude/rules/privacy.md` → Where the filter lives.
`vault/selectors/names.py::list_names`, `tags.py::list_entry_tags`.
- The second query filters by visibility itself (`visible_children`, `visible`), so an entry
  hidden between the two reads gives nothing; a hidden id is still 404 at the first read.
- Look for the same two-step pattern in the other selectors that PUBLIC mode reaches; fix
  the ones with the same one-line shape and list the others in the report.
- Tests: hide the entry between the check and the evaluation (evaluate the returned queryset
  after hiding; for tags, hide from `connection.execute_wrapper` after the first query) → no
  name, no tag, also when another PUBLIC entry has that tag.

## 6. Data and sync folders apart, cleanup by exact name (C8)
Spec: `sync.md` → Slice 3, Privacy ("refuses to start") and Slice 6, Restore (temporary
folders). `config/env.py`, `config/settings/prod.py`, `sync/adapters.py`.
- `env.py` stays stdlib only (a hook imports it): a function that raises with the spec's
  text when the two resolved folders are equal or nested; `prod.py` calls it before
  `load_or_create_secret_key` and ends with that text, no traceback. Never import or run
  `config.settings.prod`: test the function, and that `prod.py` calls it first by reading
  its source (`ast`).
- `clear_backup_staging` removes only directories whose name starts with one of the three
  prefixes, compared exactly (case too).
- Tests: equal, nested both ways, another letter case, a trailing slash, `..`, siblings with
  a common prefix (`PV` and `PV-Drive`) accepted, no sync folder accepted; cleanup keeps
  `PV-Backup`, `pv-rescue`, a file with a matching name, and a fresh folder.

## Approved by the owner (2026-12-21)
Wallets with entries are only closed; currency fixed from creation; the rest of the list.

## Checks to run
The tests of `finance`, `vault`, `sync`, `users`; `backend/tests/test_architecture.py`,
`test_owner_text.py`, `test_api.py`, `test_outbox_complete.py`; the canary with `-k` on
wallets, names, tags and trash, and its self-tests; then `check.py --only format`, `lint`,
`types`, `imports`, `migrations`, `messages`.

## Done when
Every test line above exists and passes, and no other test had to be weakened; name each
existing test you changed and why.
