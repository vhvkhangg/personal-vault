# N2a — One rule: an entry is hidden only when it is NSFW

**Goal.** `nsfw` is the only thing that hides an entry. The override, the default and pin rule per kind, the level of a picture and
"export with private entries" go. Reader and assistant keep their code until N2b, except the lines named below.
Mostly deletion: no new layer, no compatibility code.

**Read first.** `docs/privacy.md` (whole; it wins over any module spec that still names a sensitivity, a default or an override),
`docs/plans/nsfw-only.md` → The rule, `.claude/rules/privacy.md`.

**Unchanged.** `PrivacyMode` and the PIN; the admin asks for the PIN on every page; 404 for hidden ids; dedup flags; `no-store`;
the sync rules (`nsfw` is a field like any other). No section, no admin without the PIN: that is N3.

## vault
- `kinds.register(kind, *, can_be_nsfw: bool = False)`: `REGISTRY[kind] = can_be_nsfw`; same `KIND_FORMAT` check, same "registered twice" rule. True for
  fiction, film, person, account. Conditions, `PUBLIC_PIN_RULES`, `NO_PUBLIC_PIN`, `_is_positive` go.
- `vault/sensitivity.py` goes. `selectors/visibility.py`: PUBLIC keeps `nsfw=False` for entries and `{owner}__nsfw=False` for children. An unregistered kind
  is not hidden by itself. `annotated_sensitivity`, `sensitivity_settings`, `SensitivitySettings`, `PUBLIC_FLAG` go.
- `services`: `set_sensitivity` → `set_nsfw(entry_id, *, mode, nsfw, now)`. Without the PIN: `NsfwNeedsPin`, after the id resolves (a hidden or unknown id is
  404 first). True on a kind that cannot be: `KindCannotBeNsfw`. False works for any kind. Same value: no write.
  Creating (`create_named_entry`, `create_work`): `nsfw=True` follows the same two refusals, before anything else is looked up.
  `PublicModeCanOnlyHide`, `PrivateRecordNeedsPrivateMode`, `refuse_public_pin`, `PublicPinNotAllowed`, `ensure_still_visible` go: no other write can hide an entry.
- Tags: `_visible_tags` in PUBLIC = tags with a visible live entry, or with no NSFW entry at all (live or in the trash); so a new tag shows with count 0.
  Groups in PUBLIC: all but those that have tags and none visible. Tag and group management works without the PIN (its refusal class goes);
  an id of a hidden tag, or of a hidden group, answers as unknown there, and a name clash with a hidden one says only "Đã có trong mục NSFW".
- API: `PUT /api/entries/{id}/sensitivity` → `/nsfw` with `{"nsfw": bool}`, its GET goes; `EntryOut.sensitivity` → `nsfw: bool`; dedup and quick check:
  `private_exact` / `private_similar` → `nsfw_exact` / `nsfw_similar`; constants `NSFW_EXACT_MESSAGE`, `NSFW_SIMILAR_MESSAGE`.
- `index_hooks`: the change carries `nsfw: bool` instead of a sensitivity. `admin_kit`: only the `nsfw` box, shown only for kinds that can have it, or while the entry has it.

## Modules
- fiction, film, people (person, account): keep `nsfw` in forms, API and imports; drop `sensitivity_override` everywhere.
  knowledge, collection, location, feed: drop both from services, schemas, admin and imports.
- people: `PUBLIC_ROLES`, `PINNABLE_ROLES` and `_refuse_private_role` go: every role is created and changed without the PIN. Platform management without the PIN.
  `credit_new_person`: the person is NSFW when the work is. An account whose holder is NSFW shows without the holder in PUBLIC.
- Still needs the PIN: order of credits and of collection items, holder of an account, source story of a film (`docs/privacy.md` → Special cases).
- feed: `save_items` copies no level from the source.
- finance: works without the PIN; `_require_private` and the same refusals in `selectors.py` and `reports.py` go, with the exception class. A function whose `mode`
  would then do nothing loses it, and its callers with it.
- media: `Media.is_private`, its constraint, `set_private`, `check_primary_and_private`, `PrivateNotPrimary`, `PrivateDuplicatePicture` and the `private` arguments and fields go;
  a picture shows when its entry does. The first picture of an entry becomes its main one, always.
- portability: `include_private`, its refusal, the "-all" file name, the "Riêng tư" column (export and import) and `ExportRow.private` go. An export reads as PUBLIC even with
  the PIN. A file exported before with a "Riêng tư" column: refused like any unknown column. The check that another site cannot start a download stays, now for every export.
  Every module's import columns: "NSFW" only for fiction, film and people.
- assistant, until N2b: a chunk of an entry is `PRIVATE` when the entry is NSFW, else `PUBLIC`. Reader: untouched.

## Texts
| Where | New text |
|:-|:-|
| `NsfwNeedsPin` | Nhập PIN để thêm, đánh dấu hoặc bỏ dấu NSFW. |
| `KindCannotBeNsfw` | Chỉ truyện, phim, người và tài khoản đánh dấu NSFW được. |
| Dedup, exact / similar | Đã có trong mục NSFW / Có thể trùng với một mục NSFW |
| Order of items / people | Nhập PIN để đổi thứ tự mục. / Nhập PIN để đổi thứ tự người tham gia. |
| Source story / holder | Nhập PIN để đổi truyện gốc của phim. / Nhập PIN để đổi người sở hữu tài khoản. |
| Import, export from another site | Nhập PIN để nhập dữ liệu. / Mở trang xuất từ chính app này để xuất dữ liệu. |
| First picture, no key | the same sentence, with "nhập PIN" for "mở khóa chế độ riêng tư (PIN)" |
| Help of the NSFW box | Bật: mục này bị ẩn, chỉ thấy sau khi nhập PIN. |
| Help of the picture's entry | Ảnh thuộc về mục này và ẩn theo mục. Ví dụ: Truyện A (Truyện). |
| Help of a new person on a work | Một Người sáng tác mới; là NSFW nếu tác phẩm là NSFW. |
| Tag, group and platform help that warns about the public mode | removed |
| Export file, scope line | removed; the importer still accepts an old file's scope line |
| Export box | one link per module: "Tải về (không có mục NSFW)" |
| PIN page / lock button title | Nhập PIN / Khóa ngay |
| `sync_now` | Có xung đột đang chờ: xem trong admin. |

No other on-screen text may say "riêng tư" or "công khai" for a display mode (a test greps labels, help texts and messages, except assistant's until N2b).

## Migrations (reversible; ask-first item approved 2026-12-22)
vault drops `sensitivity_override` and its constraint; media drops `is_private` and its constraint. No row changes. The bundle and backup formats follow the
models as today; an older bundle's dropped fields are handled by the version check that exists (say in the report what it does).

## Tests first
1. Visibility, every combination of kind (registered or not) × nsfw × trash × mode: hidden iff PUBLIC and nsfw; children and links the same.
2. `set_nsfw` and create with `nsfw`: with and without the PIN, both ways, each kind; hidden id → 404; no write when nothing changes; one outbox change when it does.
3. Finance, "Chính tôi", acquaintances, notes and journal-like entries: full answers in PUBLIC (lists, detail, search, reports, export).
4. Tags: unused shows with 0; only on NSFW hidden with its count and in the filter; on both kinds counts only the normal ones; an NSFW entry in the trash still hides it; groups; clash text.
5. Credits: a person typed on an NSFW work is NSFW, and on a normal one is not; NSFW holder missing from the account in PUBLIC and kept by an edit there.
6. Media: a picture is served iff its entry is visible; the first one is the main one.
7. Export with the PIN holds no NSFW entry, name, link or count; import: "NSFW" needs the PIN, "Riêng tư" is an unknown column.
8. Sync round trip of an entry with and without `nsfw`, and of a picture. Migrations forward and back with rows present.
9. Canary: hidden fixtures are NSFW ones only: one of each of the four kinds, live and in the trash, with names, tags, credits, relationships, collection items, pictures and
   decisions. Finance, notes, places and feed fixtures become normal ones. Keep the five session states, the differential check, the positive control and the sampling; remove only what tested dropped paths.
   Keep `CANARY-PRIVATE` as the marker, and `test_entry_writes`-style checks that a PUBLIC write changes no hidden row.

Remove tests of dropped rules; do not weaken a test of a kept rule. Run the focused tests per app, then lint, format, types and imports; `--fast` once at the end.

**Done when** the tests pass, `grep -rn "sensitivity_override\|is_private\|include_private\|effective_sensitivity" backend` finds only migrations (and assistant or reader lines
that N2b removes), and the owner can mark a story NSFW in the admin and see everything else without the PIN through the API.
