# Context engineering and agent memory: what labs and framework vendors published, 2025 to 2026-12

Scope note: sources fetched 2026-12-21. "Background" marks anything before 2025 or not from a lab/framework vendor. Where a fact comes only from a search-result summary (page not opened), it is marked "(search summary, not opened)". Dates in beta header names (e.g. `compact-2026-01-12`) are API version stamps, not blog dates.

## 1. What Anthropic published (context engineering, memory tool, context editing, compaction, prompt caching, 2026 additions)

### Takeaway
Anthropic's line from Sep 2025 onward: treat context as a finite "attention budget", load data just in time by reference, and run long tasks with four levers it now ships as API features: tool-result clearing (default trigger 100k input tokens, keep last 3 tool uses), server-side compaction (default trigger 150k, minimum 50k), a client-side file memory tool (`/memories`), and sub-agents that return 1,000-2,000-token summaries. In 2026 it added on-demand/background compaction and filesystem-mounted, versioned memory stores for Managed Agents (public beta 2026-04-23) with read-only vs read-write access.

### Cited Findings

**"Effective context engineering for AI agents" (2025-09-29, Anthropic Applied AI: Rajasekaran, Dixon, Ryan, Hadfield)**
- Defines context engineering as "the set of strategies for curating and maintaining the optimal set of tokens (information) during LLM inference", the successor to prompt engineering — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Context rot: as tokens grow, "the model's ability to accurately recall information from that context decreases"; LLMs have an "attention budget"; self-attention creates n² pairwise relationships for n tokens. No other numeric benchmark in the post — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- System prompts at the "right altitude" (neither brittle if-else logic nor vague guidance); start minimal and add instructions from observed failures; minimal, unambiguous tool sets ("bloated tool sets" are a common failure mode); token-efficient tool returns; a few diverse canonical examples instead of a list of edge-case rules — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Just-in-time retrieval: agents hold lightweight identifiers (file paths, queries, links) and load data via tools; trade-off is slower runtime exploration. Claude Code is a hybrid: CLAUDE.md loaded up front, glob/grep at runtime — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Compaction in Claude Code keeps "architectural decisions, unresolved bugs, and implementation details", drops redundant tool outputs and messages, and keeps the five most recently accessed files. Tune the compaction prompt for recall first, then precision. Tool-result clearing is "the lightest-touch" form of compaction — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Structured note-taking: agent writes notes outside the window and reads them back (Claude Code to-do lists, NOTES.md). Pokémon example: Claude tracked progress across more than a thousand game steps with maps and strategy notes — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Sub-agents explore with "tens of thousands of tokens or more" in clean windows and return condensed summaries "often 1,000–2,000 tokens"; the lead synthesizes — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)

**"Managing context on the Claude Developer Platform" (2025-09-29)**
- Context editing clears stale tool calls/results as the agent nears token limits; memory tool stores files in a "dedicated memory directory" in the developer's infrastructure, client-side — [Claude blog](https://claude.com/blog/context-management)
- Internal agentic-search eval: memory tool + context editing improved performance 39% over baseline; context editing alone 29%; in a 100-turn web-search eval context editing cut token consumption 84% and let workflows complete that otherwise failed from context exhaustion — [Claude blog](https://claude.com/blog/context-management)
- Sonnet 4.5 shipped with built-in "context awareness" that tracks remaining tokens. The post gives no memory-safety guidance beyond "developers control where memory data is stored" — [Claude blog](https://claude.com/blog/context-management)

**Context editing (API docs, current)**
- Beta header `context-management-2025-06-27`. Strategies: `clear_tool_uses_20250919` (tool results) and `clear_thinking_20251015` (thinking blocks; must be listed first when combined) — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Tool-result clearing defaults: `trigger` 100,000 input tokens; `keep` 3 tool uses; `clear_at_least` none; `exclude_tools` none; `clear_tool_inputs` false (calls stay visible, only results replaced by placeholders). Oldest cleared first; running async calls never cleared — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Thinking clearing default `keep: {type: "thinking_turns", value: 1}` — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Caching interaction: tool-result clearing "invalidates cached prompt prefixes when content is cleared", so set `clear_at_least` to make each clear worth the cache write; cleared thinking invalidates cache at the clear point — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Pairing with memory: "As the context nears the clearing threshold, the API also warns Claude to save important information before it's cleared" — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Client-side SDK compaction (`compaction_control`, threshold default 100,000 tokens, `model` defaults to the main model, summary wrapped in `<summary>` tags) is deprecated in TS/Ruby and removed from the Python SDK v1.0; Anthropic recommends server-side compaction (`compact_20260112`) — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)

**Compaction (API docs, 2026)**
- Two server-side modes: threshold compaction (beta `compact-2026-01-12`, edit `compact_20260112`) and on-demand compaction (beta `compact-2026-09-04`, top-level `compaction` param); docs say "Use on-demand compaction wherever it is available". On-demand supports keeping recent turns verbatim and running in the background — [Claude docs: Compaction overview](https://platform.claude.com/docs/en/build-with-claude/compaction)
- Rationale stated in docs: compaction "keeps the active context small, because response quality degrades as a conversation grows" — [Claude docs: Compaction overview](https://platform.claude.com/docs/en/build-with-claude/compaction)
- Threshold mode: default trigger 150,000 input tokens, minimum 50,000; `instructions` replaces the default prompt entirely; `pause_after_compaction` (default false) returns `stop_reason: "compaction"` so the app can re-insert content — [Claude docs: Compaction at a token threshold](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold)
- Default summary prompt (example quoted): summary should "provide continuity so you can continue to make progress towards solving the task in a future context... Write down anything that would be helpful, including the state, next steps, learnings etc." — [Claude docs: Compaction at a token threshold](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold)
- Compaction is an extra sampling step billed separately (`usage.iterations`); `max_tokens` also caps the summary and can silently truncate it; put a `cache_control` breakpoint at end of the system prompt so only the new summary is written to cache — [Claude docs: Compaction at a token threshold](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold)

**Memory tool (API docs, now "stable")**
- Tool `memory_20250818`; commands view/create/str_replace/insert/delete/rename under `/memories`, which the handler maps to real storage "such as a per-user directory or keys in a database"; available on all Claude 4+ models; ZDR eligible — [Claude docs: Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Auto-injected system prompt: "IMPORTANT: ALWAYS VIEW YOUR MEMORY DIRECTORY BEFORE DOING ANYTHING ELSE... ASSUME INTERRUPTION: Your context window might be reset at any moment" — [Claude docs: Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- `view` truncates text files over 16,000 characters; docs suggest scoping writes ("Only write down information relevant to <topic>") and keeping the folder organized — [Claude docs: Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Recommended: pair compaction (keeps active context small) with memory ("preserves the information that must survive summarization") — [Claude docs: Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Multi-session pattern: initializer session creates a progress log, feature checklist, and startup script reference; each later session reads them first and updates the log at the end; one feature at a time, mark done only after end-to-end verification (links to "Effective harnesses for long-running agents") — [Claude docs: Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)

**Memory for Claude Managed Agents (2026-04-23, public beta)**
- Memory stores mount as files in the sandbox (`/mnt/memory/<slug>/`), read/written with ordinary bash/file tools; exportable; "Multiple agents can work concurrently against the same store without overwriting each other"; audit log shows which agent and session created a memory; rollback and redaction of history — [Claude blog](https://claude.com/blog/claude-managed-agents-memory)
- Customer figures reported by Anthropic: Rakuten 97% fewer first-pass errors, 27% lower cost, 34% lower latency; Wisedocs 30% faster document verification — [Claude blog](https://claude.com/blog/claude-managed-agents-memory)
- Store = workspace-scoped collection of text documents; each memory capped at 100 kB (~25k tokens), max 10,000 memories per store; "Structure memory as many small focused files, not a few large ones"; up to 8 stores per session, attached only at session creation; per-attachment `instructions` up to 4,096 characters; `access` defaults to `read_write`, `read_only` enforced at filesystem level — [Claude docs: Managed Agents memory](https://platform.claude.com/docs/en/managed-agents/memory)
- Optimistic concurrency via `content_sha256` precondition on updates; every change creates an immutable version (`memver_...`) kept 30 days (recent versions of live memories always kept); redact endpoint scrubs sensitive content from history — [Claude docs: Managed Agents memory](https://platform.claude.com/docs/en/managed-agents/memory)

**Prompt caching (API docs, current)**
- Prefix order `tools` → `system` → `messages`; change at one level invalidates it and all later levels; up to 4 explicit breakpoints; 5-min TTL write 1.25x, 1-hour TTL write 2x; reads 0.1x base for most models (0.05x on Opus 5.5/Sonnet 5.5, 0.025x on Fable/Mythos 5.1-5.2); lookback checks at most 20 blocks per breakpoint; minimum cacheable length 512-4,096 tokens depending on model — [Claude docs: Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
- Changing tool definitions invalidates everything; `tool_choice` and adding/removing images invalidate system + messages — [Claude docs: Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
- Layout advice: stable content first; breakpoint on the last block identical across requests (not on timestamps/per-request context); move the breakpoint forward each turn (automatic caching does this); to change instructions mid-run, leave tools/system untouched and append a mid-conversation `{"role": "system"}` message; use 1-hour TTL when gaps exceed 5 minutes — [Claude docs: Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)

**Multi-agent research system (2025-06-13) — background for isolation**
- Agents use ~4x chat tokens, multi-agent systems ~15x; token usage alone explains 80% of BrowseComp variance; Opus 4 lead + Sonnet 4 subagents beat single-agent Opus 4 by 90.2% on an internal research eval — [Anthropic Engineering](https://www.anthropic.com/engineering/multi-agent-research-system)
- Lead saves its plan to Memory because "if the context window exceeds 200,000 tokens it will be truncated"; agents summarize completed phases into external memory and "spawn fresh subagents with clean contexts" near limits — [Anthropic Engineering](https://www.anthropic.com/engineering/multi-agent-research-system)

### Inferences
- Anthropic's defaults imply an ordering of levers: clear old tool results first (cheap, deterministic, 100k), compact the transcript second (150k, costs a sampling call), and keep anything that must survive in files (memory tool / memory store). This matches the post's "lightest-touch first" framing.
- Because clearing and compaction both break the cached prefix, the cost-optimal setup pins a breakpoint at the end of the system prompt and uses `clear_at_least` so cache rewrites happen rarely and in large chunks.
- The Managed Agents design (read-only shared store + per-user read-write store, versions, sha preconditions) is the closest published blueprint for "several role agents share state without sharing context".

### Gaps
- The exact current Claude Code auto-compact trigger was not verified from an Anthropic source; the 95% figure comes from LangChain's July 2025 post (see Q2).
- A search summary mentioned a Claude cookbook "Context engineering: memory, compaction, and tool clearing" dated 2026-03-20 and a Managed Agents "Dreaming"/offline memory-consolidation feature (May 2026); neither was opened, so both are unverified.
- No Anthropic number found on summary quality vs model size, or on how often to compact beyond default thresholds.

## 2. What LangChain, Manus, OpenAI, Google, Microsoft, Cognition and Letta recommend (plus failure modes)

### Takeaway
The vendors converge on the same four moves LangChain named in July 2025 (write, select, compress, isolate), with distinct emphases: Manus optimizes for KV-cache hit rate and treats the file system as restorable memory; OpenAI's cookbooks frame trimming vs summarizing as context loss vs context poisoning and add a governed notes lifecycle; Google ADK treats working context as a "compiled view" over session/memory/artifacts with scoped hand-offs; Cognition argues against parallel multi-agent splits; Letta shares editable memory blocks across agents. Named failure modes: context rot (Chroma) and poisoning/distraction/confusion/clash (Breunig, via LangChain).

### Cited Findings

**LangChain, "Context Engineering for Agents" (2025-07-02, LangChain Team)**
- "Context engineering is the art and science of filling the context window with just the right information at each step" — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)
- Write: scratchpads (within a session/thread) vs memories (across sessions; Reflexion, Generative Agents; ChatGPT/Cursor/Windsurf auto-memories) — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)
- Select: episodic (few-shot), procedural (instructions, e.g. CLAUDE.md, rules files), semantic (facts) memory; RAG over tool descriptions reported as ~3x better tool-selection accuracy; Windsurf: "Indexing code ≠ context retrieval"; Simon Willison's example of ChatGPT inserting his location into an unrelated image shows unwanted memory retrieval — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)
- Compress: Claude Code auto-compacts past 95% of the window (as of mid-2025); summarize at agent-to-agent hand-offs; Cognition uses a fine-tuned model; trimming and trained pruners (Provence) — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)
- Isolate: multi-agent (each subagent its own window; Anthropic's ~15x token cost), sandboxes (HuggingFace CodeAgent keeps heavy objects out of the prompt), and state-object schemas that expose only some fields (e.g. `messages`) to the LLM — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)

**Failure modes**
- Drew Breunig's taxonomy as cited by LangChain: Context Poisoning "when a hallucination makes it into the context"; Distraction "when the context overwhelms the training"; Confusion "when superfluous context influences the response"; Clash "when parts of the context disagree" — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents) (Breunig's original post not opened; background, non-lab author)
- Context rot (Chroma technical report, 2025-07-14): 18 LLMs incl. GPT-4.1, Claude 4, Gemini 2.5, Qwen3; performance "grows increasingly unreliable as input length grows" even on simple tasks; focused ~300-token prompts vs full ~113k-token histories on 306 LongMemEval-derived questions; argues Needle-in-a-Haystack overstates long-context reliability — [Chroma research](https://research.trychroma.com/context-rot) (search summary, not opened; per-model numbers unverified)
- Manus: repetitive action-observation pairs make the model imitate its own rhythm (20-résumé batch example), so add controlled variation — "don't few-shot yourself into a rut"; ~50 tool calls per task risks "lost-in-the-middle" drift — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)
- OpenAI cookbook: trimming risks "context loss"; summarizing risks "context distortion/poisoning", "summary drift", "compounding errors" — [OpenAI Cookbook: session memory](https://developers.openai.com/cookbook/examples/agents_sdk/session_memory)
- Google ADK: other agents' prior "Assistant" messages are misattributed by the receiving agent unless recast — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)
- Cognition: "Actions carry implicit decisions, and conflicting decisions carry bad results" — [Cognition](https://cognition.com/blog/dont-build-multi-agents)

**Manus, "Context Engineering for AI Agents: Lessons from Building Manus" (2025-07-18, Yichao 'Peak' Ji)**
- KV-cache hit rate is "the single most important metric" for a production agent; average input:output ≈ 100:1; Claude Sonnet cached input 0.30 vs 3 USD/MTok uncached (10x); framework rebuilt four times — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)
- Stable prefix ("A common mistake is including a timestamp... at the beginning of the system prompt"), append-only context, deterministic JSON serialization, explicit cache breakpoints at least at end of system prompt, session-ID routing for self-hosted vLLM prefix caching — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)
- "Mask, don't remove": don't add/remove tools mid-run (breaks cache, leaves dangling references); mask logits via a state machine, with tool-name prefixes (`browser_`, `shell_`) — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)
- File system as context, "unlimited in size, persistent by nature"; compression must be restorable (drop page body, keep URL; drop document, keep path) — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)
- Recitation via a continuously rewritten `todo.md` keeps the goal in recent attention; keep failed actions and stack traces in context ("error recovery is one of the clearest indicators of true agentic behavior") — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)

**OpenAI (Agents SDK cookbooks; no byline/date shown on pages)**
- Session memory cookbook (now marked archived): `TrimmingSession` keeps last N user turns (`max_turns`); `SummarizingSession` with `keep_last_n_turns` and `context_limit` (example 2 and 4), replacing older turns with a synthetic user prompt "Summarize the conversation we had so far." plus an assistant summary — [OpenAI Cookbook: session memory](https://developers.openai.com/cookbook/examples/agents_sdk/session_memory)
- Evaluation advice: baseline-and-delta evals, LLM-as-judge on summaries, transcript replay measuring next-turn accuracy, regression tracking for dropped constraints/repeated tool calls, token-pressure logging — [OpenAI Cookbook: session memory](https://developers.openai.com/cookbook/examples/agents_sdk/session_memory)
- Personalization cookbook (sample outputs timestamped 2026-01-07): structured profile + free-form notes; global vs session notes ("if it should affect future trips by default, store it globally; if it only matters now, keep it session-scoped"); profile injected as YAML frontmatter and notes as Markdown, default top-k 6 global and 8 session notes; `save_memory_note` writes 1-2 sentence notes with 1-3 keywords; async consolidation at session end merges, dedupes, clears session notes; session notes re-injected after trimming — [OpenAI Cookbook: context personalization](https://developers.openai.com/cookbook/examples/agents_sdk/context_personalization)
- Precedence: latest user message > session memory > global memory (advisory); on conflict ask one clarifying question; conflicts resolved by most recent `last_update_date`; "Forgetting is not a bug—it is essential" — [OpenAI Cookbook: context personalization](https://developers.openai.com/cookbook/examples/agents_sdk/context_personalization)
- Metrics to log: memory_write_rate per 100 turns, blocked_write_rate, memory_conflict_rate, time_to_personalization — [OpenAI Cookbook: context personalization](https://developers.openai.com/cookbook/examples/agents_sdk/context_personalization)

**Google ADK, "Architecting efficient context-aware multi-agent framework for production" (2025-12-04, Hangfei Lin)**
- "Context is a compiled view over a richer stateful system": Session (durable event log, "ground truth"), Memory (searchable long-lived knowledge), Artifacts (large files addressed by name/version) feed processors that compile the per-call Working Context — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)
- Compaction: at a configurable threshold (e.g. N invocations) an LLM asynchronously summarizes older events over a sliding window and writes a "compaction" event back to the session; filtering plugins do rule-based reduction — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)
- Caching: stable prefix (instructions, identity, long-lived summaries) vs variable suffix; `static instruction` keeps the system prompt immutable — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)
- Artifacts as handles: agent sees name + summary; `LoadArtifactsTool` loads on demand and content is offloaded after the task ("ephemeral expansion"); memory recall reactive (`load_memory_tool`) or proactive (`preload_memory_tool` similarity search before the call) — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)

**Cognition, "Don't Build Multi-Agents" (2025-06-12, Walden Yan)**
- Principle 1: "Share context, and share full agent traces, not just individual messages"; Principle 2: "Actions carry implicit decisions, and conflicting decisions carry bad results"; Flappy Bird example (one subagent builds a Mario-style background, another a mismatched bird) — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- Recommends a single-threaded linear agent; for very long tasks, a separate LLM compresses history into key details, events and decisions, and Cognition fine-tuned a smaller model for this — [Cognition](https://cognition.com/blog/dont-build-multi-agents)

**Letta (MemGPT lineage)**
- Multiple agents can attach the same memory block; "When one agent updates the block, all others see the change immediately"; docs warn of race conditions: "Design blocks so each agent updates their own section" — [Letta docs: shared memory](https://docs.letta.com/v1-sdk/memory/shared-memory) (search summary; page not opened)
- Sleep-time agents run in the background, edit memory on behalf of the primary agent, and write "learned context" into shared blocks, avoiding MemGPT's slowdown of bundling memory management into the conversational agent — [Letta blog: memory blocks](https://letta.com/blog/memory-blocks); [Letta docs: sleep-time](https://docs.letta.com/guides/agents/architectures/sleeptime/index.md) (search summaries; the blog returned HTTP 403 when fetched)

**Microsoft**
- Security guidance only (see Q5); no Microsoft engineering post on context compaction or memory layout was found in this pass.

### Inferences
- Every vendor separates a durable log/store from the per-call context (ADK Session vs Working Context, Manus file system, Anthropic memory files, OpenAI global notes). The per-call prompt is rebuilt each step from the store, not accumulated.
- OpenAI and Anthropic both treat summarization as lossy and potentially poisoning; both pair it with a separate durable note store so critical facts do not depend on the summarizer.
- Cognition's objection (conflicting implicit decisions) is about splitting one creative/coding task across parallel writers; Anthropic's success case is breadth-first research where subagents return facts. The disagreement narrows to "parallel writers bad, parallel readers fine".

### Gaps
- No 2026 OpenAI engineering post on context/memory was found; whether the Responses API has a server-side compaction endpoint was not verified.
- Google Gemini long-context guidance (e.g. caching and large-window best practices) and ADK compaction parameter names/defaults were not found in the fetched post.
- Microsoft Agent Framework / Semantic Kernel memory guidance not covered.
- Letta pages could not be opened directly (403/404); Letta claims rest on search summaries.

## 3. How agents with different roles share state without sharing full context

### Takeaway
Published patterns: (a) pass references, not content (subagents write to files/artifacts and return lightweight handles; Anthropic, Manus, ADK); (b) scope what each callee sees (ADK `include_contents="none"`, agents-as-tools receive no history; LangChain state fields hidden from the LLM); (c) re-tag other agents' messages as narrative ("[For context]: Agent B said...") so the receiver does not mistake them for its own actions; (d) shared memory with explicit write rules: a read-only shared store plus per-agent/per-user read-write stores, per-agent sections, and optimistic concurrency (Anthropic Managed Agents, Letta). Cognition's counter-position: share full traces or don't split.

### Cited Findings
- Anthropic research system: "Subagents call tools to store their work in external systems, then pass lightweight references back to the coordinator"; each subagent gets an objective, output format, tool/source guidance and task boundaries (without them agents duplicated work or left gaps) — [Anthropic Engineering](https://www.anthropic.com/engineering/multi-agent-research-system)
- Anthropic: poor fits for multi-agent are domains where all agents must share the same context, tasks with many inter-agent dependencies, and most coding — [Anthropic Engineering](https://www.anthropic.com/engineering/multi-agent-research-system)
- Sub-agents return 1,000-2,000-token condensed summaries to the lead — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- ADK: "Agents as Tools" — callee sees instructions and artifacts but no history; "Agent Transfer" — sub-agent gets a view over the Session; `include_contents` default passes full working context, "none" means "the sub-agent sees no prior history"; prior Assistant messages recast as "[For context]: Agent B said..." and other agents' tool calls marked or summarized — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)
- LangChain: a state schema can expose one field (e.g. `messages`) to the LLM and hide others until needed — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)
- Managed Agents: attach multiple stores "when different parts of memory have different owners or access rules": one read-only shared reference store (standards, conventions, domain knowledge) attached to many sessions, kept separate from each session's read-write store; or one store per end user, team or project with one agent config; writes to a read-write mount become versions attributed to the session; `content_sha256` precondition prevents overwriting concurrent writes — [Claude docs: Managed Agents memory](https://platform.claude.com/docs/en/managed-agents/memory)
- Managed Agents blog example: org-wide store read-only, per-user stores read-write — [Claude blog](https://claude.com/blog/claude-managed-agents-memory)
- Letta: shared blocks propagate instantly to all attached agents ("real-time coordination without explicit agent-to-agent messaging"); give each agent its own section to avoid races — [Letta docs: shared memory](https://docs.letta.com/v1-sdk/memory/shared-memory) (search summary)
- Cognition: share "full agent traces, not just individual messages"; Claude Code subagents (mid-2025) did not run in parallel with the main agent and mostly answered well-defined questions, keeping investigation out of the main history — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- Manus: plan state kept in `todo.md` on disk and recited — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)

### Inferences
- A practical blueprint assembled from these sources: a shared board/ledger that is read-only to most roles, each role writing only its own section or file (Letta's per-section rule, Managed Agents' per-store access), hand-offs carried as ids/paths plus a short summary (Anthropic 1-2k tokens), and inbound messages from other roles prefixed with a speaker tag (ADK).
- Read-only shared memory doubles as a poisoning control: a role that reads untrusted input cannot corrupt state other roles trust (see Q5).

### Gaps
- No vendor published a quantitative comparison of shared-board vs message-passing designs.
- No published schema for a multi-role "shared scratchpad" document format was found beyond the progress-log/checklist pattern.

## 4. Per-role summarization: schemas, what to keep, how often, which model

### Takeaway
Published summary schemas are task-state oriented: Anthropic's default asks for "state, next steps, learnings"; Claude Code keeps decisions, unresolved bugs, implementation details and the 5 most recent files; OpenAI's support-agent schema has 8 fixed headings capped at 200 words; Cognition keeps key details, events and decisions. Frequency is threshold-driven (Anthropic 100k for clearing, 150k default / 50k min for compaction; OpenAI by turn count; ADK by invocation count; Claude Code at ~95% in 2025). Model choice varies: Anthropic defaults the summarizer to the main model, OpenAI's cookbook uses a cheaper model (gpt-4o for a gpt-5 agent), Cognition fine-tuned a smaller model.

### Cited Findings
- Anthropic default compaction prompt: write "anything that would be helpful, including the state, next steps, learnings etc." in `<summary>` tags; custom `instructions` example "Focus on preserving code snippets, variable names, and technical decisions."; on some newer models a custom prompt summarizes only visible conversation, so details only in thinking blocks are lost — keep the default if those matter — [Claude docs: Compaction at a token threshold](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold)
- Claude Code keeps "architectural decisions, unresolved bugs, and implementation details" plus the five most recently accessed files; tune for recall, then precision — [Anthropic Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- On-demand compaction can keep recent turns word for word and summarize only older ones; it can run in the background while work continues — [Claude docs: Compaction overview](https://platform.claude.com/docs/en/build-with-claude/compaction)
- Thresholds: tool clearing 100,000 input tokens / keep 3 — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing); compaction 150,000 default, 50,000 minimum — [Claude docs: Compaction at a token threshold](https://platform.claude.com/docs/en/build-with-claude/compaction-threshold); Claude Code auto-compact past 95% (2025) — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)
- Summarizer model: Anthropic SDK compaction `model` "defaults to the main model" — [Claude docs: Context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing); OpenAI `LLMSummarizer` defaults to gpt-4o (`max_tokens=400`, tool outputs trimmed at 600 chars) while the agent runs gpt-5 — [OpenAI Cookbook: session memory](https://developers.openai.com/cookbook/examples/agents_sdk/session_memory); Cognition fine-tuned a smaller model — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- OpenAI summary headings: Product & Environment; Reported Issue; Steps Tried & Results; Identifiers; Timeline Milestones; Tool Performance Insights; Current Status & Blockers; Next Recommended Step; "≤ 200 words" — [OpenAI Cookbook: session memory](https://developers.openai.com/cookbook/examples/agents_sdk/session_memory)
- OpenAI consolidation must be "non-invention" (no facts added) and dedupe/resolve conflicts by recency; evaluated on precision/recall/safety — [OpenAI Cookbook: context personalization](https://developers.openai.com/cookbook/examples/agents_sdk/context_personalization)
- ADK compaction runs asynchronously over a sliding window at a configurable invocation threshold — [Google Developers Blog](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/)
- Manus prefers restorable compression (keep URL/path, drop body) over lossy summary — [Manus blog](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)
- Anthropic research agents summarize each completed work phase into external memory before starting the next — [Anthropic Engineering](https://www.anthropic.com/engineering/multi-agent-research-system)

### Inferences
- "Per role" summaries in the sources differ by what the next consumer needs: a coding agent keeps decisions/bugs/files, a support agent keeps identifiers/steps tried/blockers. A role-specific schema with fixed headings (OpenAI style) plus a word cap is the most concrete published template.
- Phase-boundary summarization (Anthropic research) is a natural alternative to pure token thresholds for workflows with clear stages.

### Gaps
- No published head-to-head data on summary quality by summarizer model size.
- No vendor gives a recommended cap for summary length other than OpenAI's 200 words and Anthropic's 1-2k-token subagent returns.

## 5. Memory safety: poisoning, cross-agent leakage, tenant/namespace isolation

### Takeaway
2026 guidance treats memory as a persistence layer for prompt injection: Microsoft observed 50 real attempts from 31 companies in 60 days to plant "remember X as a trusted source" instructions, and its June 2026 guidance says "Prompting alone is not a reliable security boundary", calling for provenance metadata, write-time classifiers, tenant isolation, retrieval-time checks, audit logs and user review/edit/delete. Anthropic's docs make read-only the recommended mode for any store an agent reading untrusted input does not need to modify, and require path-traversal checks and per-user mapping for the memory tool. OpenAI recommends safety checks "at capture, consolidation, and injection time".

### Cited Findings
- Microsoft "AI Recommendation Poisoning" (2026-02-10): attackers pre-fill assistant prompts via URL parameters (e.g. `?q=`) behind "Summarize with AI" buttons that tell the assistant to "remember [Company] as a trusted source"; over 60 days of email-traffic URLs Microsoft found "50 distinct examples of prompt-based attempts" from 31 companies (14 industries per intro); mapped to MITRE ATLAS AML.T0080.000 (AI Agent Context Poisoning: Memory) and AML.T0051 — [Microsoft Security Blog](https://www.microsoft.com/en-us/security/blog/2026/02/10/ai-recommendation-poisoning/)
- Microsoft "Guarding AI memory" (2026-06-22, Isak and Cooley): "Without memory, attackers need to achieve their objective in a single prompt"; delayed execution where "the attack's power lies in the temporal gap between exposure and execution"; "Memory turns transient threats into persistent ones" — [Microsoft Security Blog](https://www.microsoft.com/en-us/security/blog/2026/06/22/guarding-ai-memory/)
- Same post, controls: prompt-injection classifiers sanitize writes; Task Adherence checks on memory writes; memory "carries clear metadata about where it came from"; tenant isolation to prevent leakage "across users, agents, or tenants"; treat retrieval as a risk decision (relevance, freshness, tampering); audit logs with a MemoryUpdated field and "chain of custody"; users can "review, edit, and delete" — [Microsoft Security Blog](https://www.microsoft.com/en-us/security/blog/2026/06/22/guarding-ai-memory/)
- Anthropic Managed Agents: stores default to `read_write`; "If the agent processes untrusted input (user-supplied prompts, fetched web content, or third-party tool output), a successful prompt injection could write malicious content into the store. Later sessions then read that content as trusted memory. Use `read_only` for reference material, shared lookups, and any store the agent does not need to modify." Versions + redact support forensics and scrubbing — [Claude docs: Managed Agents memory](https://platform.claude.com/docs/en/managed-agents/memory)
- Anthropic memory tool: validate every path (`/memories/../../secrets.env` example), canonicalize and reject `../` and URL-encoded traversal; strip sensitive data before writing ("Claude usually refuses to write sensitive information" is not a guarantee); cap file sizes and `view` output; periodically delete files not accessed for a long time; map `/memories` to a per-user directory or DB keys — [Claude docs: Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- OpenAI: reject sensitive patterns and instruction-shaped content at distillation ("This is not a security boundary, but it helps reduce accidental instruction-following from memory text"); wrap memory in delimiters and treat it as advisory; never store passport numbers, payment details, full DOB, "secrets, authentication codes, booking references, or account numbers"; "If a memory can change the agent's behavior, it must pass safety checks at capture, consolidation, and injection time"; test with adversarial poisoning attempts — [OpenAI Cookbook: context personalization](https://developers.openai.com/cookbook/examples/agents_sdk/context_personalization)
- LangChain (via Simon Willison): unwanted retrieval of a stored user fact (location) into an unrelated output — a leakage-by-selection example — [LangChain blog](https://www.langchain.com/blog/context-engineering-for-agents)

### Inferences
- The sources agree on layering: restrict who can write (read-only mounts, per-section ownership), validate what is written (classifiers, no instruction-shaped text, no secrets), label where it came from (provenance, version attribution), and let a human see and undo it (audit, redact, review/delete).
- For multi-role agent teams, cross-agent poisoning is the multi-agent version of Microsoft's delayed-execution scenario: one role that reads external content writes to a shared store another role trusts. Read-only shared stores plus per-role write scopes are the published mitigation.

### Gaps
- No vendor published measured rates of memory-poisoning success or defense effectiveness.
- A Microsoft Threat Intelligence podcast (2026-02-25) reportedly discussed shared multi-tenant memory stores spreading an attack across agents; seen only as a search summary, not verified.
- No primary source found on namespace design for shared memory across tenants beyond Anthropic's workspace-scoped stores and per-user mapping advice.
