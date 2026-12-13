# v2 phase: memory-budget (spec section 6)

Done when: tests for each task below pass, all four repo checks pass, idle RSS with fake clients is measured before/after.

## Tasks

1. `bot/limits.py` (new): `BoundedCache` (LRU dict, maxsize), `Gate` (semaphore; `enter(notice)` calls `notice` once if it must wait),
   `GatedAgent` (wraps any AgentRunner-like `run(prompt, ctx, model=None)`; says "순서 기다리는 중이에요" through `ctx.say`
   once per context; other attributes pass through), `KIND_LIMITS` (max bytes per file kind) and `kind_of(FileRef)`.
   Tests: `bot/tests/test_limits.py`.
2. Whisper: `bot/whisper.py` (new) `IdleModel(loader, idle=600, clock)` loads on first use, `sweep()` drops it after idle,
   a daemon timer calls `sweep`. `main.whisper_transcriber` uses it. Still optional (None when faster-whisper is missing).
3. Concurrency: `Settings.agent_concurrency` (`AGENT_CONCURRENCY`, default 4) and `download_concurrency`
   (`DOWNLOAD_CONCURRENCY`, default 4); `main.build` wraps the agent in `GatedAgent` (bot/agent.py untouched).
   `Secretary.fetch(file, kind)` is the one download door: gate, per-kind size cap; invoices.py and expense_chase.py use it.
4. Streaming: optional `Messenger.download_to(file, dest, limit)`; Slack and Discord implement it with a chunked
   `files.stream_url`; the audio flow downloads straight to the temp file (the largest attachment kind).
5. Caches: `Calendars._cache` becomes a `BoundedCache`; audit result recorded in the PR (people list, settings, seen set already bounded).
6. Docs: `deploy/.env.example` two lines; design.md note.
