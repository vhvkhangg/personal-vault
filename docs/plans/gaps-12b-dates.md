# Plan: a date is picked from a calendar, and read day first

**Goal**: a click on a date box opens a calendar (owner, 2026-12-30: "thay vì để cho tôi điền thì bạn làm kiểu chọn ngày đi"), and the box shows and reads `29/12/2026`. Today `05/12/2026` is stored as 12 May without a word, and `29/12/2026` is refused: Django's Vietnamese locale names no input formats, so the American ones apply. Asked for by the owner on 2026-12-30 ("Sửa luôn"). No migration, no dependency, no stored value changes (there is no real data).

## Rules
- Pick: a click on the box, or on the calendar sign beside it, opens the calendar Django's admin already has (Vietnamese; Hôm qua, Hôm nay, Ngày mai; opens at the date in the box, else today). A chosen day is written into the box as `29/12/2026`. "Hôm nay" beside the box as Django draws it.
- Typing stays possible, for a day years back or without scripts: Tab into the box, or close the calendar (Esc, "Hủy bỏ"), which leaves the cursor in the box.
- Ghé gần nhất of a place gets the calendar too and still takes `12/2026` and `2026` by typing; its reading and its messages stay as they are. The three birth boxes stay (day or year may be unknown).
- Read: `29/12/2026`, `5/12/2026`, `05-12-2026` (day first) and `2026-12-29`. Refused at the box, never guessed: `12/29/2026`, `31/02/2026`, `5/12/26`, `5/12`, `Dec 5 2026`. The box keeps what was typed.
- Shown: `29/12/2026`, when a stored record is opened and when a page fills the date in for the owner.
- Refusal, one sentence everywhere: "Ngày viết như 29/12/2026 (ngày/tháng/năm)."
- The API stays as it is (`2026-12-29` only). Native date pickers (`type="date"`: checks of a wallet, mail, report) stay: the browser shows them its own way and sends `2026-12-29`.

## Change
- `backend/config/formats/vi/formats.py` (with the two `__init__.py`) and `FORMAT_MODULE_PATH = "config.formats"` in `config/settings/base.py`: `DATE_INPUT_FORMATS` with `%d/%m/%Y` first, then `%d-%m-%Y`; `DATETIME_INPUT_FORMATS` the same with `%H:%M:%S` (first), `%H:%M` and none. Django adds the ISO ones by itself and takes every other format from its own module. A comment says why. Nothing else in the file.
- `backend/apps/vault/admin_kit.py`: `DateBox(AdminDateWidget)`, `autocomplete="off"`, with `vault/static/vault/date-box.js` in its `Media`: one delegated click on `input.vDateField` that opens the calendar of that box through Django's own link beside it (no copy of the calendar, no call that depends on the order of loading). Used by every date box named under Help texts, by `last_visited_on`, and by `StaleFormMixin.formfield_overrides` for a `DateField`; the split Ngày đăng keeps Django's widget and only needs the script on its page. Check that `admin:jsi18n` and the calendar's files are on each of these pages, the follow decision's too.
- `backend/locale/vi/LC_MESSAGES/django.po`: "Enter a valid date." and "Enter a valid date/time." with the sentence above (for the second: "Ngày giờ viết như 29/12/2026 09:30."), then `scripts/compile_messages.py`. If the project's text does not win over Django's own, say so and stop.
- `finance/admin/recurring.py`: "invalid" of `first_on` and `last_on` goes, so that a mistyped date gets the sentence above; a date outside the range keeps "Ngày lặp lại phải từ…" (it comes from the service; check that it still does).
- `finance/admin/ledger.py`: the three `initial["occurred_on"] = ….isoformat()` give the date itself, so that the box shows it day first. `REPEAT_DUE_FIELD` stays ISO (hidden, read by `fromisoformat`).
- Help texts, an example where a date is typed: Ngày of a ledger entry "Ví dụ: 29/12/2026. Để trống: hôm nay. Không sau hôm nay."; Ngày bắt đầu of a wallet "Ví dụ: 29/12/2026. Ngày tính số dư đầu. Để trống: hôm nay."; Ngày đầu tiên and Ngày cuối of a repeat, Ngày of a new follow decision ("Ví dụ: 29/12/2026. Trống: hôm nay.") and Ngày đăng of an article ("Ví dụ: 29/12/2026. Để trống được.") start the same way.
- Anything else that reads a localized date text back (a stale token, a script, a hidden field, `has_changed`): look for it and list what you checked. The calendar takes its format from `DATE_INPUT_FORMATS` by `jsi18n`; do not set it a second time.

## Tests first (`backend/tests/test_typed_dates.py`)
- Every value of Rules through `forms.DateField`, `forms.DateTimeField` and the split one of the admin, with the sentence.
- Over HTTP, `05/12/2026` in each box: ledger entry (add and change), wallet, repeat (both dates), follow decision, article: stored as 5 December; `12/29/2026`: nothing stored, the sentence once, the text still in the box; opening the stored record shows `05/12/2026`; saving that page without a change writes no outbox row.
- The add page of an entry opened from a repeat, from a mail and from a wallet check shows the date day first, and saving it stores that day.
- A sweep over every admin form (as `test_number_boxes.py` finds them): a date field reads `05/12/2026` as 5 December, so that a new module cannot bring the American order back.
- Every date box has the class `vDateField`, and its page the calendar's files, `date-box.js` and `jsi18n` with `%d/%m/%Y` first; the sweep refuses a date field of an admin form drawn any other way (native pickers excepted).
- Ghé gần nhất: `29/12/2026`, `12/2026`, `2026` and empty are stored and shown as today.
- Other formats do not change: a date shown in a list, a number with decimals and an amount of money before and after (`localize`, `date_format`).

## Checks to run
The new file, `backend/apps/{finance,people,feed,location}/tests`, `backend/tests/test_owner_text.py`, `test_architecture.py`, `test_number_boxes.py`; the canary scan with `-k admin`; the light `check.py` steps, `messages` among them.

## Done when
In the app a click on any date box opens the calendar, the chosen day is the stored one, and a typed `05/12/2026` is 5 December. Scripts are tried in the browser by the reviewer. A behaviour left open here: stop and report.
