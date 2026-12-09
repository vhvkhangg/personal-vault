# Plan: Phase 5 review fixes

Goal: fix what the Phase 5 whole-code review found before Phase 6 starts
(`docs/workflow.md` → Phase review). No migration, no new dependency, no change to the
bundle format or a privacy rule. Specs: `docs/modules/people.md` (slice 4),
`docs/modules/vault.md`, `docs/modules/sync.md` (slices 8–9). Doc drift is already
fixed by Claude; code comments and docstrings are listed below.

Work in the order below, one commit per item (`fix(<app>): …`), tests first for items
1–5. Done when every item and the nits you take are done, `uv run python
scripts/check.py` is green, and the report lists any nit left with its reason.

## Review

### 1. important: the quick check's name flag covers every kind
`backend/apps/people/selectors/check.py:155-161`. `find_duplicates` computes
`private_exact`/`private_similar` over every kind (`vault/selectors/names.py:111-112`),
so a hidden Person, story or film named like the pasted text answers "Đã có trong mục
riêng tư" and leaves out the "Thêm" form although no account matches. The approved spec
(people.md slice 4 → Privacy) says the flag concerns hidden **accounts** only, and with
a platform chosen that platform only.
Fix: give `find_duplicates` a keyword `hidden_among: QuerySet[Entry] | None = None`;
when given, both flags are computed over the names of those entries only (every kind
otherwise, as `/api/dedup` keeps). The check passes its account `scope` (all accounts,
or the chosen or guessed platform's). The visible match lists do not change.
Tests: in PUBLIC mode, a hidden Person (and a hidden story) with the pasted name and no
account → no flag, prefill present; a hidden account with that name → flag, no
prefill; a hidden account on platform A, check with platform B → no flag; same three
for a similar name and `private_similar`. `/api/dedup` still flags a hidden other kind.

### 2. important: `update_work` writes when nothing changed
`backend/apps/vault/services/works.py:205-211` skips only an empty change; re-sending
an unchanged value makes a new `rev`, an outbox row and, with an edit on the other
machine, a false sync conflict (sync.md: "A save that changes nothing records nothing").
Fix: keep only keys whose value differs from the stored one, as `update_person` does.
Test: re-sending every current value of a story and of a film writes no outbox row and
keeps `rev` and `updated_at`.

### 3. important: names on create written three times
`vault/services/works.py:172-180`, `people/services/people.py:195-199`,
`people/services/accounts.py:197-201` repeat the "add names, the first primary" loop;
finance would copy it a fourth time (coding-principles → DRY, third copy).
Fix: one vault service `add_names(entry_id, names, *, mode, now)` used by all three,
exported from `vault.services` (Claude adds it to `docs/adding-a-module.md` when
closing). Each module keeps its own empty-names check and exception.
Test: `add_names` makes the first name primary and keeps order.

### 4. important: a lost declaration bundle loses the send-back
`sync/services/lost.py:68-76`, `apply.py:540-541`. After `restore_backup --give-up`, W
declares `gives_up=K` in B1 and closes its `GiveUp`. If R never applies B1 (missing,
damaged or refused) and asks for it, W's `declare_give_up(B1)` makes a new pending row
from B1; B2 says `gives_up=B1`, and R's `note_send_back(W, B1, B2)` finds nothing, so
what R had applied from K..L never returns to W.
Fix: in `declare_give_up(number)`, lower `number` to the `from_sequence` of any own
`GiveUp` with `declared_in >= number`.
Test: restore with `--give-up`, R loses the declaration bundle and asks; after the
next round R sends back the records it had applied from K..L, and W has them.

### 5. important: a held item applied after the send-back never returns
`apply.py:329-334` with `760-780`, `lost.py:193-195`, `212-218`. An item of W's bundle K
held on R (missing link, link in conflict) is applied by `retry_held` after R sent back
K..B (or after `note_send_back` made no row because nothing in K..B was applied yet);
its `AppliedChange` is written but no send-back carries it.
Fix: `note_send_back` always records the declared range; `recovery_push` leaves out a
send-back with nothing applied in its range (no empty bundle); `record_applied_change`
for a (machine, sequence) inside a send-back range (`asked_at` null) clears its
`resent_in`, so the next push sends the range again.
Tests: the held item applied after the send-back reaches W; a declared range with
nothing applied makes no bundle; a later held apply in it makes one.

### Nits (listed once; take the cheap ones, say which you leave)
- `works.py:41-46`: `InvalidWorkValue.public_message` still mentions authors (dropped).
- `portability/selectors.py:78`: the export log line drops `rows=` (it counts PRIVATE rows).
- Stale docstrings and comments: `sync/records.py:4-6` and `vault/internal.py:3-8`
  (readers per the `pyproject.toml` allow-lists); `vault/services/entries.py:96-97`
  ("when the outbox arrives"); `sync/models.py:1-2`, `:31` (comment above
  `last_push_at`), `:49-50` (own bundles too); `sync/services/__init__.py:1-2`.
- `test_outbox_complete.py:72`: the whole `sync` app is exempt with an outdated reason,
  though sync services now write synced records; check them or narrow the exemption.
- `sync/admin.py:101`: `sync_now_view` turns a `DatabaseError` into a 500 page; show the
  fixed "unexpected" message as the timer records it.
- `sync/services/apply.py:337-345`: a retry rewrites `detected_at`; keep the first one.
- `sync/services/resolve.py:174-177`: "Giữ bản máy này" that deletes the record leaves
  items held for a missing link to it open for ever; close them as resolved here.
- The rev of a deleted record is worked out three ways (`replica.local_rev`,
  `apply._here`, `records._resend_item`) with different precedence; one function.
- `vault/hide_guards.py:14`: `bool | None` used as three states; an enum.
- `vault/services/entries.py:37`: `UnhideWaitsForHide.public_message` in Vietnamese,
  the others in English; match them.
- `vault/internal.py:65-77`: `NOT_SYNCED` names `sync` models inside `vault`; a model
  attribute or registry would let an app declare its own.
- DRY helpers (third copy): NFC-trim-max-length check (`works.py:103`,
  `people.py:105`, `accounts.py:86`, `decisions.py:48`, `film/services.py:196`,
  `credits.py:70`); `IntegrityError` → domain error (`people.py:259`, `credits.py:99`,
  `accounts.py:275`); `_number` in the three `exports.py`.
- `people/services/credits.py:123-126`: a PUBLIC-mode `position` past the end is taken
  as last; refuse it with the existing invalid-value error, or leave it and say why in
  the report.
