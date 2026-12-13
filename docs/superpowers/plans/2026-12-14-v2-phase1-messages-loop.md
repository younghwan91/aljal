# v2 Phase 1: Messages API loop instead of Agent SDK — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every LLM flow runs as a direct Messages API tool loop inside the bot process; `claude-agent-sdk` and the Claude Code CLI are gone, with no behavior change visible to people.

**Architecture:** `bot/llm.py` owns the one `anthropic` client, the cached prompt layout, streaming and usage accounting. `bot/repo_tools.py` replaces the CLI's Read/Glob/Grep with allow-listed, in-process functions. `bot/agent.py` keeps `AgentRunner.run(prompt, ctx, model=None) -> AgentOutcome` and `Toolbox` unchanged for callers, and swaps the SDK session for a manual `stop_reason == "tool_use"` loop.

**Tech Stack:** Python 3.11+, `anthropic` Python SDK (pin the newest 2.x released on or before 2026-11-30, i.e. `anthropic==2.15.0`, after checking it installs), unittest.

**Spec:** `docs/superpowers/specs/2026-12-13-v2-runtime-design.md` (sections 1–3, step 1 of 단계).

## Global Constraints

- Callers do not change: `AgentRunner.run(prompt: str, ctx: RunContext, model: str | None = None) -> AgentOutcome`, `Toolbox` method names and return shape `{"content": [{"type": "text", "text": ...}], "is_error"?: True}`, `tool_names(flow)`, `READ_ONLY_FLOWS`, `READ_TOOLS`, `SUMMARY_FLOWS`, `THREAD_FLOWS`.
- No subprocess for model calls; no `claude_agent_sdk` import anywhere after Task 5.
- Models: `settings.model` (default `claude-sonnet-5-5`) and `settings.receipt_model` (default `claude-haiku-5-5`), unchanged.
- Auth: `ANTHROPIC_API_KEY` only (zero-arg `anthropic.Anthropic()` reads it). Never log it.
- The model may read only: `records/`, `skills/`, `templates/`, `schemas/`, `examples/`, `aljal.toml`, `policy.yaml`, `AGENTS.md`, `drafts/`, `cards/`, `attachments/` paths that exist under the records repo root, resolved with symlinks followed and still inside the root. Everything else is refused, explicitly including `.env*`, `.aljal/`, `.git/`.
- Prompt cache order: tools (fixed order) → system: static rules → preloaded SKILL.md texts → team memory → `cache_control` breakpoint → (messages) date, requester, input.
- Limits: `settings.max_turns` (default 30) model calls per run, `settings.agent_timeout` (default 1200 s) per run, `max_tokens=16000` per call, read_file returns at most 200 KB, grep at most 200 lines.
- Prices for the cost estimate (USD per 1M tokens, input/output/cache read; cache write = 1.25 × input): `claude-sonnet-5-5` 2/10/0.10, `claude-haiku-5-5` 0.10/0.50/0.01, `claude-opus-5-5` 4/20/0.20. Unknown model → `cost_usd=None`.
- Sonnet 5.5 and Opus 5.5 requests enable the server-side refusal fallback (`betas=["server-side-fallback-2026-07-01"]`, `fallbacks="default"` on `client.beta.messages`); Haiku 5.5 requests do not (no server-side fallback there).
- Commit messages English Conventional Commits with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; branch `feat/v2-messages-loop` off `develop`; PR into `develop`.
- Checks that must pass before every commit: `python3 -m unittest discover -s tests`, the bot test command from `.github/workflows/validate.yml`, `ruff check .`, `python3 scripts/validate.py`.

## Review Focus

1. A tool call whose `input` is not valid for the tool (missing field, wrong type, model-made path like `../../.env`): the run continues, the tool returns `is_error` text, nothing is read or written.
2. `stop_reason` of `max_tokens`, `refusal` or `pause_turn` mid-run: the person gets a Korean "끝까지 처리하지 못했어요 (<reason>)" message plus whatever records were already saved, never a crash or silence.
3. An attachment that is not an image or PDF (e.g. `.txt` transcript, `.eml`): it is not sent as an image block; the model reads it through `read_file`.
4. A HEIC/oversized image (>5 MB): not sent as an image block; the model is told it could not be attached and to ask the person (same as today's "image unreadable" path).
5. API errors (rate limit, overload, connection): `AgentOutcome(ok=False, text="처리하다가 문제가 생겼어요. 잠시 뒤에 다시 해 주세요.")`, created/updated lists preserved.

---

### Task 1: LLM gateway

**Files:**
- Create: `bot/llm.py`
- Test: `bot/tests/test_llm.py`

**Interfaces:**
- Produces:
  - `@dataclass Usage(model: str, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int, ms: int)`, with `cost_usd() -> float | None` from the price table.
  - `def system_blocks(rules: str, skills: list[tuple[str, str]], memory: str) -> list[dict]` — text blocks in that order (`skills` are `(path, text)`, rendered as `<skill path="...">text</skill>`; empty memory omitted); the last block carries `{"cache_control": {"type": "ephemeral"}}`.
  - `class LLM: __init__(self, client=None)`; `call(self, *, model: str, system: list[dict], messages: list[dict], tools: list[dict], max_tokens: int = 16000) -> tuple[Message, Usage]` — streams (`.stream(...)` + `.get_final_message()`), uses `client.beta.messages` with the fallback beta for Sonnet/Opus and `client.messages` for Haiku, logs one `llm model=… in=… out=… cache_read=… ms=…` line. `client=None` builds `anthropic.Anthropic()` lazily on first call.

- [ ] **Step 1: Write failing tests** in `bot/tests/test_llm.py` with a fake client whose `stream()` returns a context manager yielding a canned message (`usage.input_tokens=1000, output_tokens=200, cache_read_input_tokens=800, cache_creation_input_tokens=0`):
  - `test_system_blocks_order_and_single_breakpoint`: blocks are rules, skill, memory in order; only the last has `cache_control`.
  - `test_system_blocks_skip_empty_memory`.
  - `test_usage_cost_sonnet`: `input_tokens` is the uncached input the API reports (cache reads/writes are separate). 1000 in / 200 out / 800 cache read / 0 cache write on `claude-sonnet-5-5` → `round(cost, 6) == round((1000*2 + 200*10 + 800*0.10)/1e6, 6)`; with 400 cache write add `400*2*1.25/1e6`.
  - `test_unknown_model_cost_is_none`.
  - `test_sonnet_uses_fallback_beta` / `test_haiku_uses_plain_messages`: assert which fake namespace was called and that `betas`/`fallbacks` were passed only for Sonnet.
- [ ] **Step 2:** Run the bot test command filtered to `bot.tests.test_llm` — expect import failure.
- [ ] **Step 3:** Implement `bot/llm.py`. Check the installed SDK for the exact `beta.messages.stream` keyword names (`betas`, `fallbacks`) before writing; if `fallbacks` is not a named parameter in the pinned version, pass it through `extra_body={"fallbacks": "default"}`.
- [ ] **Step 4:** Tests pass; add `anthropic==2.15.0` to `bot/requirements.txt` (keep `claude-agent-sdk` until Task 5).
- [ ] **Step 5:** Commit `feat(bot): add Messages API gateway with cached prompt layout`.

### Task 2: Repo tools (replace Read/Glob/Grep)

**Files:**
- Create: `bot/repo_tools.py`
- Test: `bot/tests/test_repo_tools.py`

**Interfaces:**
- Produces:
  - `ALLOWED_TOP = ("records", "skills", "templates", "schemas", "examples", "drafts", "cards", "attachments", "aljal.toml", "policy.yaml", "AGENTS.md")`
  - `def resolve(root: Path, path: str) -> Path | None` — accepts repo-relative or absolute paths, returns the resolved path only when inside root, first component in `ALLOWED_TOP`, no component starting with `.env`, and not under `.aljal`/`.git`.
  - `def read_file(root: Path, args: dict) -> dict` (`{"path": str, "offset"?: int, "limit"?: int}` lines; images/PDF → error text "use the attached file"), `def glob(root: Path, args: dict) -> dict` (`{"pattern": str}`, max 500 paths, repo-relative), `def grep(root: Path, args: dict) -> dict` (`{"pattern": str (regex), "path"?: str, "glob"?: str}`, `path:line:text`, max 200 lines). All return the Toolbox result shape.
  - `TOOL_DEFS: list[dict]` — the three Messages API tool definitions (`name`, `description`, `input_schema`).

- [ ] **Step 1: Write failing tests** against a temp repo (records/, skills/x/SKILL.md, .env, .aljal/state.db, .git/config, a symlink `records/evil -> /etc`):
  - `test_read_record_ok`, `test_read_relative_and_absolute_same`.
  - `test_refuses_env`, `test_refuses_aljal_state`, `test_refuses_git_config`, `test_refuses_dotdot_escape` (`records/../.env`), `test_refuses_symlink_outside`, `test_refuses_unlisted_top` (`bot/agent.py`).
  - `test_read_caps_size` (300 KB file → truncated with a note), `test_grep_finds_and_caps`, `test_grep_skips_refused_paths` (pattern present in `.env` is not returned), `test_glob_lists_only_allowed`.
- [ ] **Step 2:** Run — fails.
- [ ] **Step 3:** Implement with `pathlib` + `re` (no ripgrep). Errors are `is_error` results, never exceptions.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit `feat(bot): allow-listed read, glob and grep tools for the model`.

### Task 3: Tool definitions and dispatch

**Files:**
- Modify: `bot/agent.py` (replace `build_tools`/`build_server` with the functions below; keep the `*_SCHEMA` dicts)
- Test: `bot/tests/test_agent_tools.py` (replace the SDK-only test class at line ~195)

**Interfaces:**
- Consumes: `repo_tools.TOOL_DEFS`, `repo_tools.read_file/glob/grep`, existing `Toolbox` methods.
- Produces:
  - `def tool_defs(flow: str) -> list[dict]` — Messages API definitions, fixed order: `read_file, glob, grep` then the bot tools in `TOOL_NAMES` order filtered by `tool_names(flow)`. Descriptions are the strings currently passed to `@tool(...)`.
  - `def call_tool(toolbox: Toolbox, root: Path, name: str, args: dict) -> tuple[str, bool]` — returns `(text, is_error)`; unknown or disallowed-for-flow name → `("unknown tool", True)`; `ask_user` runs `asyncio.run(toolbox.ask_user(args))` (the loop runs in a worker thread); any exception in a tool → `(f"tool error: {e}", True)` and logged.

- [ ] **Step 1: Write failing tests:** `test_tool_defs_order_fixed`, `test_routine_flow_gets_read_tools_only` (names == `["read_file","glob","grep","search","suggest","prep_meeting"]`), `test_call_tool_unknown_name`, `test_call_tool_write_refused_in_routine` (create_record in flow `routine` → is_error), `test_call_tool_bad_input_is_error_not_raise` (create_record with `{}`), `test_call_tool_ask_user_returns_answer` (answer delivered through `PendingQuestions.answer` from another thread).
- [ ] **Step 2:** Run — fails.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit `feat(bot): Messages API tool definitions and dispatch`.

### Task 4: The loop in AgentRunner

**Files:**
- Modify: `bot/agent.py` (`AgentRunner.__init__`, `run`, `_run`; remove `build_options`, `DENY_RULES`, `BUILTIN_TOOLS`, `FORBIDDEN_TOOLS`)
- Test: `bot/tests/test_agent_loop.py`

**Interfaces:**
- Consumes: `LLM.call`, `system_blocks`, `Usage`, `tool_defs`, `call_tool`, `team_memory` (whatever function the current `_run`/prompt code uses to read `records/memory.md`).
- Produces:
  - `AgentRunner.__init__(self, settings, store, people, config, questions, llm: LLM | None = None)` (new optional `llm` for tests).
  - `def skill_paths(prompt: str) -> list[str]` — unique `skills/<name>/SKILL.md` paths named in the prompt, in order of first mention.
  - `def first_message(prompt: str, ctx: RunContext, root: Path) -> dict` — user message: image block (`.jpg .jpeg .png .gif .webp`, ≤5 MB, base64, media type from extension) or PDF document block (`.pdf`, ≤32 MB) for `ctx.attachment` when present, then the prompt text; otherwise text only, plus a line "The attached file could not be attached; ask the person to resend it as JPG or PNG." for HEIC/oversized images.
  - `AgentOutcome` unchanged; `cost_usd` = sum of `Usage.cost_usd()` (None if any is None).

- [ ] **Step 1: Write failing tests** with a scripted fake `LLM` (returns queued `(message, usage)` pairs; records each call's `system`, `messages`, `tools`):
  - `test_tool_use_then_end_turn`: first response `tool_use search {"query":"노트북"}`, second `end_turn` text "끝났어요" → outcome ok, text "끝났어요", tool_result sent back with the matching `tool_use_id`, assistant content appended unchanged.
  - `test_skill_preloaded_in_system`: prompt naming `skills/receipt/SKILL.md` → that file's text is in a system block; prompt for flow `ask` with no skill → no skill block.
  - `test_memory_in_system_before_breakpoint`.
  - `test_receipt_image_sent_as_block` / `test_heic_not_sent` / `test_pdf_sent_as_document`.
  - `test_max_turns_stops` (fake always returns tool_use; `max_turns=3` → 3 calls, outcome ok=False, text contains "끝까지 처리하지 못했어요").
  - `test_stop_reasons_reported` for `max_tokens` and `refusal`.
  - `test_api_error_message` (fake raises `anthropic.APIConnectionError`) → the Korean retry message, created list preserved.
  - `test_timeout` (fake sleeps past `agent_timeout=1`).
  - `test_cost_sums_usage`.
- [ ] **Step 2:** Run — fails.
- [ ] **Step 3:** Implement `_run` as the manual loop: build system once per run, `messages=[first_message(...)]`, loop up to `max_turns`: call; append `{"role":"assistant","content": msg.content}`; `end_turn` → done; `pause_turn` → continue; `tool_use` → run every `tool_use` block via `call_tool`, append all results in one user message; other stop reasons → stop with the reason. Final text = text blocks of the last message joined. Enforce `agent_timeout` with a deadline checked before each call (the call itself uses the SDK `timeout` = remaining seconds). `run()` keeps its signature and catches `anthropic.APIError` → retry message.
- [ ] **Step 4:** New tests and the whole bot suite pass (existing tests use FakeAgent and must not change).
- [ ] **Step 5:** Commit `feat(bot): run agent flows as a direct Messages API tool loop`.

### Task 5: Remove the Agent SDK and update docs

**Files:**
- Modify: `bot/requirements.txt` (drop `claude-agent-sdk`), `deploy/Dockerfile` (drop the CLI comments and `ripgrep`), `bot/config.py` (keep `ANTHROPIC_API_KEY` warning; `SECRET_ENV` stays only if still used), `bot/agent.py` module docstring, `docs/design.md` (agent row and diagram text: "Messages API tool loop", not "Agent SDK"), `README.md` FAQ/cost lines that mention the SDK or Claude Code CLI inside the bot, `docs/ledger.md` log line.
- Test: `bot/tests/test_no_agent_sdk.py`

- [ ] **Step 1: Write failing test** `test_no_agent_sdk_import`: walk `bot/**/*.py`, assert no line matches `claude_agent_sdk`; and `test_requirements_pin_anthropic`: `bot/requirements.txt` has `anthropic==` and no `claude-agent-sdk`.
- [ ] **Step 2:** Run — fails.
- [ ] **Step 3:** Make the edits above.
- [ ] **Step 4:** All four checks pass; `docker build -f deploy/Dockerfile .` succeeds if Docker is available (skip and say so if not).
- [ ] **Step 5:** Commit `refactor(bot)!: drop claude-agent-sdk; the bot calls the Messages API directly`, push, open the PR into `develop` (body: what changed, how to verify, "Live check pending: one receipt and one question with a real API key"), wait for checks, squash-merge.
