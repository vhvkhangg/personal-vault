# Plan: a mistyped number is refused, never lost

**Goal** (owner, 2026-12-30): a place has Điểm 8; the owner types `8-10` and saves. Today the 8 is gone and the page says it was saved. Afterwards the page says what is wrong at that box, still shows `8-10`, and 8 stays stored.
**Cause**: Django draws number boxes as `<input type="number">` and the admin form is `novalidate`: for a text it cannot read as a number a browser sends an empty value (tried in the browser, 2026-12-30), which clears the stored one. A test that posts the text itself does not see this.
No model, no migration, no dependency.

## Code
- One text box for numbers in one shared place (`apps/vault/admin_kit.py`, or beside it if a form that needs it may not import that): `type="text"`, `inputmode="numeric"` ("decimal" for a number with decimals), `autocomplete="off"`; other attributes (class, `aria-label`, …) stay.
- Every number box of the app uses it, the form fields written out and those Django makes from a model (`formfield_overrides` in one shared mixin, not one by one): Điểm (place), Số chương, quyển / chương and mùa / tập boxes, Thứ tự (credits, items of a collection), birth year, month and day, "every" of a repeat, the year of the money report, and what the test below finds. "Điểm từ" of a collection and the amounts use a text box already: put them on the shared one only where that makes the code smaller.
- The checks on the server stay as they are; each box keeps its own message. One that now shows a text of Django's ("Nhập một số tổng thể." and the like) gets a sentence that says what to type, beside its other texts, for example "Điểm là số từ 1 đến 10." where the module has one already.
- A script that reads or fills such a box still works.

## Tests first
- One test over every form of the app (each form class in `apps.*`, and the form and formsets each registered admin makes for its add and edit pages): no widget has `input_type == "number"`; it names the form and the box, and says to use the shared box. No template under `backend/apps` has `type="number"`. New modules are covered by themselves.
- For one box of each module, on the edit page: `8-10` over a stored number → refused at its box, shown again, the stored number unchanged. An empty box still clears where empty is allowed.
- A number with decimals (chapter 12.5) is saved as before; a number of 5 000 digits is refused, no 500.
- Owner texts of the new messages.

## Checks to run
The admin tests of `collection`, `fiction`, `film`, `location`, `people`, `finance`, `vault`; `backend/tests/test_owner_text.py`, `test_architecture.py`; the light `check.py` steps. Independent commands may run side by side.

## Done when
No box of the app can lose a number without a word. A page that needs a behaviour not said here: stop and report.
