# Plan: "Chép" says so when the browser refuses

**Goal**: on the page "Tóm tắt bằng AI" the owner always knows whether the text was copied. Seen in the running app: the browser denied the clipboard, the button stayed "Chép" and said nothing, so an old clipboard would be pasted into the AI.
Spec: `docs/modules/work-parts.md` → "Summaries with an AI", box 1, "Chép". No new dependency, no migration.

## Code
`backend/apps/portability/static/portability/copy.js` only (and the button's `data-` attributes in `templates/portability/summaries.html`, where its labels stand):
- `navigator.clipboard.writeText`; when it is missing or refuses, focus and select the whole text box and try `document.execCommand("copy")`, which answers true or false.
- Copied, by either way: "Đã chép" for 1.5 seconds, as now.
- Not copied: the text stays selected, the button says "Bấm Ctrl+C để chép" for 6 seconds. Never "Đã chép" when nothing was copied.
- One small function that copies and answers true or false, one that shows a label; a second click while a label shows starts its time again.

## Tests first
`test_summaries_admin.py`: the page holds the button with both labels. There is no JavaScript test runner in the repo and none is added; Claude Code tries both cases in the browser.

## Checks to run
`backend/apps/portability/tests/test_summaries_admin.py`; the light `check.py` steps.

## Done when
Both labels come from the template, and the script holds no way to show "Đã chép" after a failed copy.
