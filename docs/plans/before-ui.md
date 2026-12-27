# Before the UI: the owner's list of 2026-12-27

Everything not tied to the UI is finished before Phase 9, Phase 10's modules included (owner, 2026-12-27).
This is a work list, not a plan for the implementer: each step below gets its own spec to approve, then a plan.
**No code before the owner has answered every open question.** "Proposed" is Claude's default, not a decision.
An item leaves this file when its spec holds it; the file goes when it is empty.

## Decided by the owner
- **Stories**: progress is chosen, not typed freely.
- **Marked chapters and episodes**: a mark means "something good happens here" and has its own note. The entry's
  note shows both in one place: the general note and the note of each marked one.
- **Summaries**: of a whole story or film and of a chapter or episode, as a source of ideas for Ideaverse. An AI outside the app
  writes them into a template the app gives; they come back by import, and can be exported.
- **Films**: which episodes were watched, when, and progress go, with what hangs on them.
- **People**: only the relationship between a person and the owner; none between two other people.
- **Assistant**: reads everything except NSFW (hidden because it is 18+, not for secrecy). Data may go to the Gemini API: the
  rule "nothing leaves the machine" ends for the assistant. Qwen goes. The tag filter read out of a question goes. Conversations with
  history. At most 10 minutes from question to answer on both machines; indexing may take any time. Quality first: hybrid search,
  a reranker, a summary per chunk and other techniques where they help.
- **Search**: the app-wide search leaves the Obsidian vault out; the vault gets its own exact search over file names and contents.
  Fields as `tag:"ngọt"`, plain words search everything.
- **Finance**: reports for a week, several months and a year too. The owner uses MBBank and MoMo.
- **The "Chưa có" lists** of stories, finance, places, notes, collections, pictures, feeds, import and export in `docs/tong-quan.html`.
- **The vault in the UI has a folder tree** (the admin already has one).
- **Sessions**: Claude may open new ones by itself, top-level rather than nested.
- **Codex** is on the owner's Plus account since 2026-12-27.

## Order (proposed)
1. **Remove first**: episode watch marks and film progress; relationships between two people become "with me". Less to carry along.
2. **Stories and films**: chosen progress, marked chapters and episodes with notes, summaries, the template, an import that
   changes an entry that exists.
3. **Finance**: report periods; statement import; budgets; monthly repeats; gold and crypto.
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
- **No GraphRAG or KAG** (proposed). Graphs win on questions over many documents and lose on plain facts (arXiv 2502.11371, 2506.05690);
  KAG needs Docker and its last release listed is 2025-06. The vault's wikilinks are already a graph, made by the owner. The whole vault is about 409,000 characters
  (measured), an estimated 130,000–200,000 tokens, so a question about all of it can send all of it: the models offered take 1M tokens.
- **Kept or added**: a context line per chunk (Anthropic's own test: failed searches 5.7% → 2.9% with word search, 1.9% with a reranker), a reranker, follow-up
  questions rewritten to stand alone, links followed two steps, every citation checked, sums and counts done by the app's selectors and never by the model.
- **Reranker**: the Gemini pages read name none; compare a cheap Gemini model with `bge-reranker-v2-m3` (local, 0.6B, needs a new dependency).
- **Embeddings**: `gemini-embedding-2` against `bge-m3`. Prices, tiers and model ids: check again in the spec.
- **Free or paid**: on the free tier Google may use the data and people may read it, and its terms say to send nothing personal; the paid tier does not use it for that. The key
  is typed by the owner and kept in Windows Credential Manager.
- To change with it (ask-first, wanted by the owner in words): `PROJECT-BRIEF.md` §8, `privacy.md`, `tech-stack.md`. Marking an entry NSFW cannot call back what was already sent.

## Looked at and not taken
- **Agent Reach** (MIT): lets an agent read social sites with the login copied from Chrome; its README warns that sites may restrict such accounts. Nothing here needs it.
- Python stays: the app's code loads in 2.3 s and takes 102 MB (desktop, test settings, 2026-12-27); vector search takes 57 ms. The WebView is measured in Phase 9.

## Waiting for the owner
- The answers to the questions sent on 2026-12-27.
- The text of two Facebook posts: the files are not on the desktop.
- The column names of an MBBank statement (no real rows), and whether MoMo can export at all: no source found says so.
