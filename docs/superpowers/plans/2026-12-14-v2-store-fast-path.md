# v2 phase 3: store fast path

Spec: `docs/superpowers/specs/2026-12-13-v2-runtime-design.md` §4 and 정한 것 ("인덱스 신선도", "git").

Done means: one `create_record` write runs without a subprocess for new/validate/index, the bot answers right
after `git commit`, pull/push runs in a bounded background worker, the bot searches its in-memory index, and
all four checks (records tests, bot tests, ruff, validate) pass. Before/after timing in the PR body.

Baseline (examples/records copy, real scripts, no push): `create` 184 ms median; search through the agent's
path (index.py rebuild + search.py) 65 ms.

## Tasks

1. **scripts: import paths** (records tests)
   - `new.py`: `create(doc_type, title, owner, date=None, by="agent", handle=None, root=...) -> (id, Path)`,
     raising `NewError`; `main` calls it (CLI unchanged).
   - `validate.py`: `Validator` keeps parsed docs per file (stat key), re-checks only changed files and runs the
     cross-file checks (unique ids, references, duplicate expenses) over the cached set. `errors(records, paths,
     hold=())` returns the errors of `paths`; files in `hold` (another write's uncommitted files) keep their
     last checked version. Same errors as `check()` for those files (test compares).
   - `index.py`: `doc_from_text(path, text)` (one record as indexed), `update(root, db, paths)` replaces the rows
     of changed files in place (WAL), falls back to `build` when the db is missing or another schema; `build`
     switches an existing db out of WAL before swapping the file.
   - `search.py`: `search_docs(docs, query, doc_type, limit)` over index-shaped docs (same matching, ordered
     newest first instead of FTS rank).
   - `prep.py`: `brief_docs(docs, query, today, days)`; `brief(con, ...)` keeps the CLI path.
2. **bot/store.py: in-memory index** — `RecordIndex` (path -> text, frontmatter, body, stat key; id -> path).
   Loaded on first use; per request the store reads git HEAD from `.git` files (no subprocess) and rescans
   (stat, re-read changed files only) when HEAD moved; the store's own writes update the entries directly.
   `read`, `path_of`, `all_of` use it. New: `search(query, type, limit)`, `prep(query, today, days)`.
3. **bot/store.py: write path** — `new.create` and `Validator` imported from the records repo's scripts (the
   subprocess path stays for an older company copy without them); index.db rows of touched files updated in
   process.
4. **Locks** — `doc_lock(*keys)` (per document id, weak registry so it stays bounded; all-or-back-off
   acquisition with a deadline, so two holders cannot deadlock), a shared/exclusive worktree lock (writes
   shared from first file write to commit; the sync's rebase exclusive) and one git lock. `store.lock` is
   gone; callers in actions, approvals, drafts, expense_chase, thread_tasks take the document's lock.
5. **Background sync** — `GitSync`: queue of size 1 (coalesces), worker thread, `fetch` and `push` outside the
   locks (timeouts, no prompt), `rebase` under them. Push rejected or network error: retry with backoff (3
   tries), then failed. Rebase conflict: `rebase --abort` (the local commit stays), failed at once. Entering a
   failed state calls `on_failure(text)` once; main wires it to a DM to the admin (`GIT_ADMIN`, default the
   approval approver). `store.sync_problem()` gives the line the morning brief adds ("원격 동기화 실패"). Git
   stderr is logged with credentials in URLs masked; chat text never carries stderr.
6. **calendars.py** uses `store.prep` (no index.py + prep.py subprocess per brief).
7. Docs (design.md store section, .env.example `GIT_ADMIN`), timing, self-review, PR.

## Interfaces for later phases

- `RecordStore.search(query, doc_type=None, limit=20) -> list[dict]`, `RecordStore.prep(query, today, days)
  -> dict`, `RecordStore.search_sql(sql)` (read-only SELECT on index.db, kept fresh by every write): the
  agent's `search` / `prep_meeting` tools (phase 1 owns bot/agent.py) can call these instead of
  `run_script("index.py")` + `search.py` / `prep.py`.
- `RecordStore.doc_lock(*ids)` replaces `store.lock`.
- `RecordStore.sync_problem() -> str | None`, `RecordStore.on_sync_failure`.

## Tests

- `tests/test_validate.py`: `Validator` gives the same errors as `check` for a changed file; a reference to a
  removed record is caught after the file goes; held files keep their checked version.
- `tests/test_index_search.py`: `update` equals a full `build` after add/change/delete; `search_docs` returns the
  same ids as `search` for the example queries.
- `tests/test_prep.py`: `brief_docs` equals `brief` on the examples.
- `bot/tests/test_store.py`: index refresh on HEAD change and after own writes; no subprocess for
  new/validate/index with real scripts; doc locks (same id serialises, different ids don't, no deadlock);
  sync worker against a bare remote: push, retry, conflict keeps the local commit and notifies once,
  sync_problem text, masked credentials.
- `bot/tests/test_scheduler.py`: the brief carries the sync line.
