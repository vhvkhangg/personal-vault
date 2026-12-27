# Before the UI: the owner's list of 2026-12-27

Everything not tied to the UI is finished before Phase 9, Phase 10's modules included (owner, 2026-12-27).
This is a work list, not a plan for the implementer: each step below gets its own spec to approve, then a plan.
**No code before the owner has answered every open question** (last section). An item leaves this file when its spec holds it; the file goes when it is empty.

## Decided by the owner (2026-12-27; "ok" to a proposal counts)
**Stories and films**
- Story progress is chosen: "Chương" or "Ngoại truyện", then a number from the story's chapter count (typed when the count is unknown; 15.5 allowed), and a button for the next one.
- Films: watched marks and dates of episodes, progress and "Các lần xem" go. The episode list, status and rating stay. Stories keep "Các lần đọc".
- A marked chapter or episode means "something good happens here" and has its own note. "Nhận xét" is the general note; the notes of the marked ones show right below it.
- Three kinds of summary: the whole work; an arc (a named event or stage, from–to chapters or episodes); one chapter or episode. An AI outside the app writes them into a
  template the app gives, filled in with the name; import shows a preview before it overwrites; export too.
- Proposed: the template also asks for "Ý tưởng để học" (world, characters, conflict, twist), kept on the story. The app never writes to Ideaverse.

**People**: only the relationship between a person and the owner.

**Finance**
- Reports for a week, several months and a year too. A budget per category per month. Repeats remind, the owner confirms. Gold and crypto: left out for now.
- **Transactions come from bank e-mails, not statements.** MBBank is the main account; MoMo only pays Google AI Pro monthly and mails only payments to outside.
- Proposed: Gmail API, read-only, through an OAuth client in Google's "Personal mode" (only its creator, no verification; Google's pages, read 2026-12-27; check the 7-day limit of "Testing"
  does not apply to it). Not an app password: it opens the whole account and Google advises against it. The app asks Gmail only for the two senders, reads the text with fixed rules, never an
  AI. Two machines that read one mail before Drive catches up must end with one transaction (a test with two machines; keeping the message id on each is not enough: Codex, 2026-12-27). A mail it cannot read is shown, never guessed. A top-up of MoMo from MB is a transfer, not an expense.

**New modules**
- Journal: date, content, mood, pictures; people and places optional.
- Music: song, singer, album, tags, link.
- Shopping: item, price, link, priority. Buying creates **no** expense (e-mail does).
- Software: name, link, price, in use or not, alternatives.
- Vocabulary: English to learn; Chinese, Korean, Japanese and Hán Việt mainly to read stories and watch films. Word, language, meaning, pronunciation, example, and the story or film it
  came from (proposed); characters carry their Hán Việt reading. No spaced review yet.

**Assistant**
- Reads everything except NSFW (hidden because it is 18+, not for secrecy), finance, journal and people included. "Nothing leaves the machine" ends for the assistant. Qwen goes; so does the tag filter read out of a question.
- Gemini API, **paid tier**: Google AI Pro's 10 USD credit a month plus 150,000đ topped up; a spending cap. Answers need no offline mode; without network, word search still works.
- Conversations with history. At most 10 minutes per answer on both machines; indexing may take any time. Quality first.

**Search**: the app-wide search leaves the Obsidian vault out; the vault gets its own exact search over file names and contents. Fields as `tag:"ngọt"`; plain words search everything.
"ngot" finds "ngọt"; typed with accents, accents must match.

**Also**: the "Chưa có" lists of stories, places, notes, collections, pictures, feeds, import and export in `docs/tong-quan.html`; a folder tree for the vault in the UI (the admin has one).

## Order (accepted)
1. **Remove first**: what goes from films; relationships between two people.
2. **Stories and films**: chosen progress, marked chapters and episodes with notes, summaries, the template, an import that changes an entry that exists.
3. **Finance**: report periods, budgets, repeats; then bank e-mails.
4. **Small gaps**: places (visits, opening hours, price, nearby, import), notes (links, pictures in the text), collections (which ones hold an
   entry, filled by a filter), pictures (captions, check for missing or damaged ones), feeds (read marks, article pictures), dates only as `YYYY-MM-DD` in the API.
5. **Search**: field syntax everywhere, exact search in the vault.
6. **New modules**: journal, shopping, music, software, vocabulary, one slice each.
7. **Assistant with Gemini**, after the modules it reads: evaluation set first, then each technique kept only if it measures better.
8. **Full export that reads back**, once every table has its final shape; **update check** (every technology with the version in use and
   the newest; only looks; sends public package names only).

Left for Phase 9 because they are screens: cover cards, drag and drop, charts, the map, "Đọc lại".

## Assistant: findings (2026-12-27) and proposal
- Words and meaning are already combined (`assistant.md`); the right source is found for 92% of 25 questions, the weak part is the small local model (10–12 of 25 pass).
- **No GraphRAG or KAG.** Graphs win on questions over many documents and lose on plain facts (arXiv 2502.11371, 2506.05690);
  KAG needs Docker and its last release listed is 2025-06. The vault's wikilinks are already a graph, made by the owner. The whole vault is about 409,000 characters
  (measured), an estimated 130,000–200,000 tokens, so a question about all of it can send all of it: the models offered take 1M tokens.
- **Kept or added**: a context line per chunk (Anthropic's own test: failed searches 5.7% → 2.9% with word search, 1.9% with a reranker), a reranker, follow-up
  questions rewritten to stand alone, links followed two steps, every citation checked, sums and counts done by the app's selectors and never by the model.
- **Reranker**: the Gemini pages read name none; compare a cheap Gemini model with `bge-reranker-v2-m3` (local, 0.6B, needs a new dependency).
- **Embeddings**: `gemini-embedding-2` against `bge-m3`. Prices, tiers and model ids: check again in the spec.
- **Money** (Google's pages, 2026-12-27): the monthly credit must be claimed once; with a prepaid balance of 0 every call stops (HTTP 402), credit or not; a top-up ends after 12 months.
  The app says so in plain words. The key is typed by the owner and kept in Windows Credential Manager.
- **A conversation must not bring back what was hidden since** (Codex, 2026-12-27): a turn that used an entry now marked NSFW is not sent again. A test catches every outgoing
  request with a fake Gemini and looks for NSFW text in it.
- To change with it: `privacy.md`, `tech-stack.md`. Marking an entry NSFW cannot call back what was already sent.

## Looked at and not taken
- **Agent Reach** (MIT): lets an agent read social sites with the login copied from Chrome; its README warns that sites may restrict such accounts. Nothing here needs it.
- **Matt Pocock's skills and Lauren Tan's pstack** (articles about them and the livestream of early October 2026, read 2026-12-27; the video itself not watched): the ideas are already here (questions before
  building, a spec, tests first, another model reviews, rules as checks). Taken: a mistake made twice becomes a check before it becomes prose. For Phase 9: a map of the screens and
  Playwright flows, so that an agent proves the app works as a user sees it.
- Python stays: the app's code loads in 2.3 s and takes 102 MB (desktop, test settings, 2026-12-27); vector search takes 57 ms. The WebView is measured in Phase 9.

## Harness, before the first slice (Codex's review of 2026-12-27, checked against the code; waits for the owner's yes)
- `implement.py`: refuse a patch that touches `scripts/check.py`, `scripts/implement.py` or a migration that already exists, before the gate runs (today they are only marked
  `LOOK` for Claude's read); forget an earlier green when the gate runs again; keep the old job's patch safe when a new job fails to start.
- After `apply`, Claude tries what changed in the running app (`scripts\try.cmd`) and says what was seen; `/privacy-audit` only outside `/review`.

## Waiting for the owner
- What MBBank mails about: money out, money in, card or QR payments, fees; one sample of each kind with name, account and amounts changed.
- Whether a transaction read from an e-mail is entered at once (proposed, with a list "Cần xem lại" for those without a category) or waits for a yes.
- "Ý tưởng để học" in the template; the Gmail address the banks write to is the one used for Google AI Pro or another.
