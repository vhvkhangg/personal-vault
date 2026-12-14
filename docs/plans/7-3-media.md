# Plan 7.3 — Images (`media`)

Spec: [modules/media.md](../modules/media.md). Every rule, label, text and walk-through
is there; copy the texts exactly. Recipe: [adding-a-module.md](../adding-a-module.md);
templates: `apps/collection` (a record with its own `rev`, the "Tên (Loại)" picker),
`apps/sync/adapters.py` (folder and cipher adapters, fakes in `sync/tests/fakes.py`).

## Goal
The owner adds pictures to any entry on the admin page Ảnh, sees them small in the list,
picks the main one, hides one with Riêng tư, deletes; the API lists, adds, changes and
serves them. Every file is sealed in `PV-Media/`; PUBLIC mode never sees a hidden image.

## Approved ask-first items (owner, 2026-12-14)
- App label `media` (permanent, ADR-0001). Dependency `pillow==13.0.0`
  (`docs/tech-stack.md`). Privacy additions: every image encrypted; a per-image Riêng tư
  mark. A new `PV-Media/` folder beside `PV-Sync/` (no change to the bundle format).
- Nothing else. If the work seems to need more (a sync format change, a data migration),
  stop and report.

## Settled with this plan
- `shared/files.py` `write_new_file(path: Path, data: bytes) -> None`: the temporary
  name, fsync, rename and refuse-existing logic moved out of `SyncFolder.write_new`,
  which now calls it (DRY; sync tests stay green untouched).
- `apps/sync` gains a small public surface (`services/secrets.py`, exported from
  `services/__init__.py`): `seal_secret(data: bytes) -> bytes`, `open_secret(data: bytes)
  -> bytes` (the passphrase through `adapters.seal`/`unseal`; `NotSetUp` without a
  machine or passphrase; `SecretCannotOpen(SyncError)` wraps `adapters.CannotOpen`), and
  `machine_key_id() -> UUID` (`Machine.machine_id`; `NotSetUp` without one). Media
  imports only `apps.sync.services`; sync never imports media.
- `apps/vault`: `selectors.kind_label(kind: str) -> str` and
  `selectors.picker_entries(*, mode, exclude_kinds: Sequence[str] = ()) -> list[Entry]`
  (live visible entries via `entry_rows`, sorted by `vietnamese_sort_key` of the primary
  name), moved from `collection.selectors._kind_label` / `addable_entries`;
  `admin_kit.EntryKindChoiceField` (label "Tên (Loại)"), moved from
  `collection.admin.ItemEntryChoiceField`'s label. Collection calls them; its tests stay
  green.
- App `apps/media`: `apps.py` (verbose "Ảnh"), `models.py`, `adapters.py`,
  `services.py`, `selectors.py`, `schemas.py`, `api.py`, `admin.py`, migration `0001`,
  `tests/` (`factories.py`, `test_rules.py`, `test_storage.py`, `test_visibility.py`,
  `test_media_http.py`, `test_media_admin.py`). No kind, search source or exporter.
- `Media` as the spec table: `rev` as `CollectionItem`; `entry` FK `related_name="+"`;
  constraints `media_once_per_entry` (entry, sha256), `media_one_primary` (entry where
  `is_primary`), `media_primary_not_private` (check); messages are module constants
  shared with the services' exceptions; `created_at` from the vault clock.
- `adapters.py` (Pattern: Adapter):
  - `MediaFolder(path)`: `read(rel) -> bytes` (`FileNotFoundError` passes up),
    `exists(rel) -> bool`, `write_new(rel, data)` via `write_new_file`;
    `media_folder() -> MediaFolder` = `settings.SYNC_DIR / "PV-Media"`, raising
    `sync.services.NoSyncFolder` when unset.
  - `KeyCipher` Protocol + `X25519Cipher` (pyrage `x25519`): `new_identity() -> str`,
    `encrypt(data, *, identity) -> bytes` (to the identity's public key),
    `decrypt(data, *, identity) -> bytes` (raises `MediaCannotOpen`). Real cipher in tests
    (about 10 ms); the passphrase uses the sync fake cipher in tests.
  - Pillow: `inspect(data: bytes) -> PictureFacts(content_type, width, height)` and
    `small_picture(data: bytes) -> bytes`. `Image.open(BytesIO(data), formats=("JPEG",
    "PNG", "WEBP", "GIF"))` inside `warnings.catch_warnings()` with
    `DecompressionBombWarning` as an error; pixels checked before `load()`;
    `verify()`, then reopen and `load()`; `UnidentifiedImageError` → `NotAPicture`,
    bomb warning/error or > 64 000 000 pixels → `TooManyPixels`, `OSError`,
    `SyntaxError`, `ValueError` on load → `DamagedPicture`. Small: `ImageOps.exif_transpose`,
    first frame, RGB/RGBA, `thumbnail((480, 480))`, WebP quality 80.
- `services.py`:
  - Paths: `original_path(media) = f"{created_at:%Y-%m}/{id}.age"` (UTC),
    `small_path(...)` = `….small.age`, `key_path(key_id) = f"keys/{key_id}.age"`.
  - Keys: `_identities: dict[UUID, str]` behind a `threading.Lock`;
    `_own_key() -> tuple[UUID, str]`: `machine_key_id()`; if `keys/<id>.age` is absent,
    `new_identity()` sealed with `seal_secret` and written (`FileExistsError` → read it);
    `_identity(key_id)`: cache, else read and `open_secret` (`FileNotFoundError` →
    `MediaFileMissing`, `SecretCannotOpen` → `MediaCannotOpen`).
  - `check_upload_size(content_length: int | None)` → `UploadTooLarge` past 200 MiB (the
    memory upload handler drops files past its limit silently: verified in Django's
    source); called by the API and the admin before reading files.
  - `add_media`, `set_primary`, `set_private`, `delete_media`, `read_picture`,
    `picture_problem(media) -> str | None` (the admin's text in place of the picture) as
    the spec. Rows through `vault.insert_record` / `save_record` / `delete_record`; the
    constraint violations caught in a savepoint as the collection's duplicate.
  - Exceptions (`VaultError`, spec texts): `NoPicture`, `TooManyFiles` (also
    `UploadTooLarge`, same text), `NotAPicture`, `PictureTooBig`, `TooManyPixels`,
    `DamagedPicture`, `DuplicatePicture`, `PrivateNotPrimary`, `MediaFileMissing`,
    `MediaCannotOpen`; each file error carries `file_name`. Not found →
    `MediaNotFound(NotFoundError)`. PUBLIC add with `private=True` →
    `vault.PrivateRecordNeedsPrivateMode`.
- `selectors.py`: `media_rows(*, mode)` = `visible_links(Media…, ends=("entry",))`
  and, outside PRIVATE mode, `is_private=False`; `list_media`, `get_media` on it.
- Settings `base.py`: `FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.
  MemoryFileUploadHandler"]`, `FILE_UPLOAD_MAX_MEMORY_SIZE = 200 * 1024 * 1024`.
- API: router at `/media` in `config/api.py`; `GET ?entry=` (whole list),
  `POST` with `Form` fields `entry: UUID`, `private: bool = False` and
  `files: File[list[UploadedFile]]` (django-ninja 1.8 docs), `PATCH {is_primary?,
  is_private?}`, `DELETE` 204, `GET …/file` and `…/small` returning `HttpResponse` with
  the spec headers. The file errors answer 400 `{detail, file}`; `MediaFileMissing` 404
  with its text; `NoSyncFolder`/`NotSetUp` 400 with their `public_message`.
- Admin: `MediaAdmin` with `media_rows(mode=PRIVATE)`; `add_view` uses a plain form
  (`EntryKindChoiceField` over `picker_entries`, a multiple-file field as Django's
  documented `MultipleFileField` pattern, `private`), calls `add_media`, shows file
  errors as "<file name>: <message>", redirects to the list with "Đã thêm N ảnh.";
  change form `is_primary`, `is_private` → services (both ticked → the form error);
  `delete_model` and `delete_queryset` → `delete_media`; columns, filters and the small
  picture (`<img src="/api/media/<id>/small" width="80" alt="">` or the
  `picture_problem` text) as the spec.

## Files outside the new app
1. `config/settings/base.py` (`INSTALLED_APPS`, upload settings); `config/api.py`;
   `pyproject.toml` (`pillow`, import-linter `containers` gains `apps.media`); `uv lock`.
2. `shared/files.py`; `apps/sync/adapters.py`; `apps/sync/services/secrets.py` and
   `__init__.py`.
3. `apps/vault/selectors` (`kind_label`, `picker_entries`), `admin_kit.py`;
   `apps/collection/selectors.py`, `admin.py` use them.
4. `apps/vault/selectors/outbox.py` `RECORD_LABELS` `"media.media": "Ảnh"`.
5. `backend/tests/test_outbox_complete.py` (`"media.media": RECORD`, the services, the
   checks); `test_migrations.py`; `test_api.py` OpenAPI paths.
6. `backend/tests/canary/`: fixtures as the spec's canary (files written to a temporary
   `SYNC_DIR`); multipart probes and binary bodies are new to the harness: extend
   `Probe` (a multipart body) and the scan (bytes compared, the marker searched in
   bytes) without weakening any existing check.

## Tests first (one line per rule)
- `write_new_file`: writes whole, refuses an existing name, leaves no temporary file.
- `inspect`: JPEG, PNG, WebP, GIF accepted with size; PDF, SVG, text named `.jpg`,
  HEIC → `NotAPicture`; truncated JPEG → `DamagedPicture`; 64 000 001 pixels →
  `TooManyPixels` (no warning escapes). `small_picture`: 480 longest side, WebP, EXIF
  orientation 6 comes out upright, GIF first frame, small inputs not enlarged.
- `add_media` rules: 30 MiB ok, +1 byte → `PictureTooBig`; 0 files, 11 files; 200 MiB
  `check_upload_size`; duplicate on the entry and inside one upload; PUBLIC upload of a
  picture already on the entry as a Riêng tư image → the vault's `PRIVATE_EXACT_MESSAGE`
  (400 with `file`, no id), also when the clash is found at insert; one bad file of
  three → nothing written (no row, no outbox row; files may stay); hidden, trashed,
  missing entry → 404; PUBLIC + private → refused; entry `rev` unchanged.
- Main rules: first becomes main; first private does not; next upload does not replace
  it; `set_primary` unsets the other; unticking; private + main refused; hiding the main
  unsets it; same value → same `rev`; the three DB constraints hold.
- Visibility: every combination of entry PUBLIC/PRIVATE × trashed × `is_private` × mode
  over `list_media`, `get_media`, `media_rows`; restore brings back, purge removes rows.
- Storage: paths from id and month; sealed bytes ≠ original; round trip of original and
  small; the key file created once per machine and reused across a cleared cache; a
  second machine's key opens its images; missing picture or key file →
  `MediaFileMissing`; wrong passphrase → `MediaCannotOpen`; not set up / no folder →
  sync messages; no file left in the system temp dir after an upload.
- HTTP: every route in both modes; headers; 404 for hidden equals a random id's; error
  bodies; OpenAPI.
- Admin: walk-throughs 1–3 and 6–8 (list values and date, messages, multiple files,
  form errors with nothing written); writes only through services; collection admin and
  picker unchanged.
- Canary scan with the new probes; owner-text checks for the new model and forms.

## Risks
- Pillow's own bomb guard warns at about 89 MP; pytest turns warnings into errors, so the
  catch-warnings wrapper must be in the adapter, not in tests.
- Django admin's add view saves one object; overriding `add_view` keeps it a plain form
  calling the service (no `ModelForm.save`).
- The canary harness extension is the widest change; keep each new check additive.

## What the owner can use
Ảnh in admin: add one or several pictures to any entry, see them small, set the main
one, hide one, delete; pictures sealed in `PV-Media/` on Drive.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md` (Ảnh, `PV-Media` offline),
`docs/data-model.md` and the data-model diagram when closing.

## Review
Round 1 (Claude, 2026-12-14, on `0da7f29`). No privacy leak found. The spec gained the
decisions below (Rules → Types and Limits, walk-through 9, Storage and encryption).
Each finding: test first, then the smallest fix.

1. **Important**, `apps/media/adapters.py:97`: a JPEG with an MP header and more than one
   image opens as `MpoImageFile` (`format == "MPO"`, Pillow's `jpeg_factory`), so
   `FORMATS["MPO"]` raises `KeyError` → 500. Reproduced: a two-frame MPO from
   `Image.save(format="MPO", save_all=True)`. Fix: map `"MPO"` to `ContentType.JPEG`
   (stored and served as `image/jpeg`); tests for `inspect` and `add_media` with an MPO.
2. **Important**, `apps/media/services.py:62-70` (`_own_key`): with `keys/<machine_id>.age`
   absent and no cached identity, a new identity is written under the same key id. After
   a restore (same `machine_id`) before Drive has downloaded `keys/`, Drive ends up with
   two key files for one name and every image sealed with the other one fails for good.
   Fix: create the key only when no `Media` row (internal read, any mode) has
   `key == key_id`; otherwise raise `MediaFileMissing`. Test: a row with the key id and
   no key file → `MediaFileMissing`, no file written.
   Settled after Codex's question: make the key only in PRIVATE mode (rows checked as
   above). In PUBLIC mode a missing key file always raises one new error whose
   `public_message` is the spec's "Máy này chưa có khóa ảnh: …" (Storage and
   encryption), whatever rows exist. Tests: PUBLIC with no rows, with only a hidden row
   naming the key, and with a visible one → the same status and body; no file written.
3. **Important**, the start script's Waitress cap (`--max-request-body-size`, 201 MiB)
   with `templates/media/add.html`: Waitress refuses a larger body with its own English
   413 page, so the owner sees "Mỗi lần thêm tối đa 10 ảnh và 200 MB; hãy chia thành
   nhiều lần." only between 200 and 201 MiB. Keep the cap. Fix: an `onsubmit` check in
   the add form that counts the chosen files and adds up their sizes (`> 10` files or
   `> 200 * 1024 * 1024` bytes) and shows that same message without sending (the text
   and both limits rendered from the constants, not copied). Test: the rendered form
   carries the message and both limits.
4. **Important**, `apps/media/tests/test_storage.py:184-209`: patching
   `tempfile.NamedTemporaryFile` never reaches Django's upload handler (on Windows
   `django/core/files/temp.py` uses its own class over `tempfile.mkstemp`), and the temp
   file is deleted when the request closes, so the test passes without the protection.
   Fix: during the post, make `TemporaryFileUploadHandler.new_file` and `tempfile.mkstemp`
   fail the test; assert `settings.FILE_UPLOAD_MAX_MEMORY_SIZE >= services.MAX_UPLOAD_SIZE`
   and that `FILE_UPLOAD_HANDLERS` is the memory handler only. Check that the test fails
   with the handler setting removed.
5. **Important**, `apps/media/services.py:42-55` with `admin.py:127`: `_identity` caches
   only successes, so with a wrong passphrase each list row repeats the ~2 s passphrase
   open while holding `_identity_lock`: 100 rows ≈ 200 s. Fix: remember a failed open
   per key id for 60 s (time from `vault.clock`), raising `MediaCannotOpen` at once
   meanwhile. Test with the fake clock: two reads → one open; after 61 s → opened again.
6. **Important**, `apps/media/admin.py:83-91, 185`: on the main image's page Ảnh chính is
   already ticked, so ticking Riêng tư is refused with "Ảnh riêng tư không làm ảnh chính
   được."; the spec says it makes the image not main. Fix: when `is_private` is newly
   ticked and `is_primary` is not in `changed_data`, pass `primary=None` (the service
   unsets it) and skip the form error; ticking both on a non-main image is still refused.
   Test: walk-through 3 on the main image.
7. **Important**, `tests/canary/factory.py:178`: the canary's trashed-entry image sits on
   a PRIVATE note (`to_trash[1]`), so a leak of a trashed PUBLIC entry's image would pass
   the scan. Fix: use `to_trash[0]` (PUBLIC) for that image, and add a Riêng tư image on
   the same entry so the PUBLIC purge probes exercise the Media exception in
   `scan.py:329`.
8. **Important (test only)**: spec walk-through 9 has no test. Add sync round trips:
   both machines add a first (main) image to one entry; both add the same picture. Each
   ends with one clash conflict per machine; unticking Ảnh chính (or deleting one copy)
   on one machine applies the held image there and closes the other machine's conflict
   after the next sync. If it does not converge, stop and report.

Nits (take them if cheap): the custom `EditMediaForm.clean` may show the constraint's
message twice next to the model's `CheckConstraint` (check, keep one); the second
`check_upload_size` in `add_media` (`services.py:166`) repeats line 164; the admin uses
`mode=PRIVATE` where `request_mode(request)` would add depth behind the admin gate.
