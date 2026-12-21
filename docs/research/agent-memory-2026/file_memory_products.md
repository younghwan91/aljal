# "Memory as files" in agent products (coding agents, Anthropic and OpenAI), as of December 2026

Scope note: Pages were fetched on 2026-12-21. Docs URLs that redirected are cited at their final location. Claims marked "(search snippet only)" come from search-result summaries, not from a page I fetched; check them before you quote them. Anything before 2025 is marked as background.

## Q1. For each product: memory files and scope, write path and human review, size limits, stale-memory handling

### Takeaway
Most products now run two layers. One is instruction files a person writes and checks in (CLAUDE.md, AGENTS.md, GEMINI.md, `.cursor/rules`, `.windsurf/rules`). The other is agent-written memory kept per user or per machine, outside git: Claude Code auto memory, Codex memories, Cascade memories, Copilot Memory. The agent-written layer usually needs no approval for each write. Gemini CLI Auto Memory (an inbox of diffs), Devin Knowledge suggestions, and Copilot Dreaming's PRs for checked-in files are the exceptions. Size control comes from load caps (200 lines/25KB, 32 KiB, 12,000 chars, 100 kB per memory), expiry (Copilot, 28 to 90 days), and consolidation passes ("dreaming").

### Cited Findings

#### Claude Code (CLI): CLAUDE.md hierarchy, rules, auto memory, subagent memory
- Two systems. CLAUDE.md is written by "You" and holds "Instructions and rules", scoped to "Project, user, or org". Auto memory is written by "Claude" and holds "Learnings and patterns", scoped "Per repository, shared across worktrees". It loads "up to the first 200 lines or 25KB of MEMORY.md" — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- CLAUDE.md locations, in load order:
  - Managed policy: `/Library/Application Support/ClaudeCode/CLAUDE.md`, `/etc/claude-code/CLAUDE.md`, or `C:\Program Files\ClaudeCode\CLAUDE.md`, shared with all users in the org.
  - User: `~/.claude/CLAUDE.md`.
  - Project: `./CLAUDE.md` or `./.claude/CLAUDE.md`, "Team members via source control".
  - Local: `./CLAUDE.local.md`, gitignored, "Only you (current project)".
  - Files are concatenated, not overridden. Subdirectory CLAUDE.md files load on demand. Managed content can also be set through the `claudeMd` key in `managed-settings.json` — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Imports use `@path`, resolved relative to the importing file, recursive to a "maximum depth of four hops". Imports "don't reduce its context cost". An import that resolves outside the working directory triggers a one-time approval dialog "to protect you from files other people commit to a shared project" — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- `.claude/rules/*.md` holds topic rules, scoped by optional `paths:` globs and loaded only when matching files are read or edited. User rules live in `~/.claude/rules/`. Claude Code reads AGENTS.md when no CLAUDE.md exists, from v2.1.277 — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Size guidance: "target under 200 lines per CLAUDE.md file. Longer files consume more context and reduce adherence". Claude Code skips a CLAUDE.md over 4 MiB. Block-level HTML comments are stripped before injection — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Auto memory lives at `~/.claude/projects/<project>/memory/`, one directory per git repo shared by all worktrees. It holds a `MEMORY.md` index ("one line per memory, loaded at session start") plus topic files that Claude reads on demand. The location can be moved with `autoMemoryDirectory`. Auto memory is on by default in local sessions and is disabled with `autoMemoryEnabled: false` or `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Auto memory types are stored in a frontmatter `type` field: `user`, `feedback`, `project`, `reference`. "Claude skips anything it can derive from the codebase, such as architecture, file paths, or debugging fixes. It also skips anything your CLAUDE.md files already say." Claude Code stamps a `modified` ISO 8601 field on each write so freshness is visible — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Write path: Claude writes with its normal file tools ("Saved 2 memories"). The docs describe no approval step for each write. Users audit and edit the files through `/memory`. Asking Claude to "remember" something saves it to auto memory. To change CLAUDE.md, ask "add this to CLAUDE.md" or edit the file — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Index size is enforced. After a write, Claude Code measures MEMORY.md. Near the limit it reminds Claude to "keep one line per entry, move detail into topic files, and merge or drop stale entries". Over the limit it returns an error: "Rewrite it to under 140 lines now". Before v2.1.210 an over-limit index was "silently truncated on the next load" — [Claude Code docs: errors](https://code.claude.com/docs/en/errors#memory-index-is-over-its-read-limit)
- Retention: the transcript sweep (`cleanupPeriodDays`, default 30) does not delete auto memory files. "MEMORY.md and topic files stay until you or Claude edits or deletes them." Before v2.1.228 the sweep could delete files inside the memory directory — [Claude Code docs: .claude directory](https://code.claude.com/docs/en/claude-directory#cleaned-up-automatically); [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Auto memory became shared across git worktrees in v2.1.63 (February 28, 2026) — [Claude Code changelog 2.1.63](https://code.claude.com/docs/en/changelog#2-1-63)
- Subagent memory is a `memory:` frontmatter field with three scopes:
  - `user`: `~/.claude/agent-memory/<name>/`
  - `project`: `.claude/agent-memory/<name>/`, "shareable via version control", the recommended default
  - `local`: `.claude/agent-memory-local/<name>/`, not checked in
  - The first 200 lines or 25KB of the subagent's MEMORY.md go into its system prompt. Read, Write and Edit tools are added. It depends on auto memory being on — [Claude Code docs: subagents](https://code.claude.com/docs/en/sub-agents#enable-persistent-memory)
- Cloud "Claude projects" have a separate project memory, "stored as files". Every cloud thread reads `MEMORY.md` at start. Users add or remove entries by asking Claude, and can read or delete files (except MEMORY.md) in Project settings > Memory. Project instructions are capped at 16,000 characters — [Claude Code docs: Claude projects](https://code.claude.com/docs/en/claude-projects#give-a-project-standing-context)
- Staleness tools:
  - `/doctor prompt-audit` looks for "instructions written for older models, references to files or commands that don't exist, and files that contradict each other". It proposes edits, and "nothing in your files changes until you ask" — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
  - `/doctor` also flags "checked-in CLAUDE.md content Claude can derive from the codebase" — [Claude Code docs: debug your config](https://code.claude.com/docs/en/debug-your-config#see-what-loaded-into-context)
- The `#` quick-memory shortcut is not in the current memory page. The page now says asking Claude to remember something saves it to auto memory — [Claude Code docs: memory](https://code.claude.com/docs/en/memory). (When `#` was removed is a gap; see below.)

#### Anthropic memory tool (Messages API, `memory_20250818`)
- Configuration is `{"type": "memory_20250818", "name": "memory"}`. Status is stable and the tool "doesn't require a beta header". It is available on "all Claude 4 and later models" and on Bedrock, Google Cloud and Foundry. It is eligible for ZDR and HIPAA — [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- It runs client-side. Claude requests `view`, `create`, `str_replace`, `insert`, `delete` and `rename` under `/memories`, and "your application runs them" against storage you control (a per-user directory or DB keys). The SDKs ship `BetaAbstractMemoryTool` and `BetaLocalFilesystemMemoryTool` helpers — [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- An instruction is injected automatically: "IMPORTANT: ALWAYS VIEW YOUR MEMORY DIRECTORY BEFORE DOING ANYTHING ELSE… ASSUME INTERRUPTION: Your context window might be reset at any moment". If memory gets cluttered, the suggested prompt is: "keep its content up-to-date, coherent and organized. You can rename or delete files that are no longer relevant. Do not create new files unless necessary." — [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Recommended guardrails, all the developer's job:
  - Strip sensitive info ("Claude usually refuses to write sensitive information").
  - Cap file sizes and the number of characters `view` returns.
  - "Memory expiration: Periodically delete memory files that haven't been accessed in a long time."
  - Path-traversal validation (`../`, `%2e%2e%2f`, canonicalize with `resolve()`/`relative_to()`).
  - The text view truncates past 16,000 characters.
  - [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Pairing advice: use it with context editing and server-side compaction ("compaction keeps the active context small… memory preserves the information that must survive summarization"). There is also a multi-session pattern: an initializer session sets up a progress log and a feature checklist, each later session reads them, and each session updates them at the end — [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)

#### Claude Managed Agents memory stores (beta) and Dreams (research preview)
- Beta header: memory store calls use `agent-memory-2026-07-22` on the Claude API, Claude Platform on AWS and Google Cloud (Anthropic managed). Amazon Bedrock uses `managed-agents-2026-04-01` instead. Sending both headers on a memory store call returns 400. This confirms the `agent-memory-2026-07-22` header the brief asked about — [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
- Launch: public beta announced April 23, 2026 — [Claude blog](https://claude.com/blog/claude-managed-agents-memory); [Claude changelog](https://claude.com/changelog/managed-agents-memory-beta) (search snippet only)
- Model:
  - A store is a "workspace-scoped collection of text documents", and each memory is addressed by a path.
  - Stores are attached at session creation only, at most 8 per session.
  - Each attachment has `access` `read_write` (default) or `read_only`, enforced at the filesystem level.
  - Optional per-session `instructions` are capped at 4,096 characters.
  - Each store mounts at `/mnt/memory/<slug>/`, and the agent uses its normal file tools on it.
  - [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
- Limits: "Individual memories within the store are capped at 100 kB (~25k tokens). A store holds a maximum of 10,000 memories. Structure memory as many small focused files, not a few large ones." At 10,000, new writes fail — [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
- Audit:
  - Every mutation creates an immutable version (`memver_...`) attributed to the session.
  - Versions are kept 30 days, though the recent versions of a live memory are always kept.
  - There is a `redact` for PII and secrets, and no restore endpoint: you roll back by writing an old version's content back.
  - `content_sha256` provides optimistic concurrency.
  - [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
- Sharing between agents: "A store can be shared by multiple agents, each with its own access scope… an org-wide store might be read-only, while per-user stores allow reads and writes". "Multiple agents can work on the same store at the same time without overwriting each other." — [Claude blog](https://claude.com/blog/claude-managed-agents-memory)
- Best practices: use focused stores (one per user, one for shared domain knowledge, one per project); "Condense or prune before the store fills up"; attach a fresh store and mount the old one `read_only` once a store outgrows its scope; limit write access — [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
- Dreams (research preview; headers `managed-agents-2026-04-01` and `dreaming-2026-04-21`):
  - An async job that reads one memory store plus 1–100 past session transcripts.
  - It writes a new output store: "duplicates merged, stale or contradicted entries replaced with the latest value, and new insights surfaced".
  - "The input store is never modified, so you can review the output and discard it."
  - It runs for "minutes to a few hours". Cost is standard token rates, scaling "roughly linearly with the number and length of input sessions".
  - Instructions steer the synthesis, but line-level edit commands "generally produce no change".
  - [Managed Agents Dreams docs](https://platform.claude.com/docs/en/managed-agents/dreams)

#### Claude.ai / Claude apps memory and Projects
- Rollout: Team/Enterprise on Sept 11, 2025; Pro/Max from Oct 23, 2025. Launched as "project-scoped": "Claude creates a separate memory for each project". Incognito chats are not saved to memory — [Claude blog: memory](https://claude.com/blog/memory)
- Current design:
  - Claude "saves individual topics during chats rather than summarizing conversations afterward", automatically or on "remember this".
  - Topics are viewable and editable under Settings > Your Claude.
  - Legacy memory was a summary regenerated every 24 hours.
  - [Claude Help Center](https://support.claude.com/en/articles/11817273)
- Background consolidation (Pro/Max/Ultra): "Claude periodically reviews memory in the background. It links related notes, merges duplicates, and moves outdated lines under a History heading. Removed lines are kept for up to 30 days." — [Claude Help Center](https://support.claude.com/en/articles/11817273)
- Projects: each project has its own memory. Claude uses that project's memory plus account memory, "but not memory from other projects". The "Use account memory" toggle isolates a project completely — [Claude Help Center](https://support.claude.com/en/articles/11817273)

#### OpenAI Codex: AGENTS.md and Codex memories
- AGENTS.md discovery:
  - Global level: `~/.codex/AGENTS.override.md` or `AGENTS.md`.
  - Then one file per directory from the git root down to the cwd (override, then AGENTS.md, then `project_doc_fallback_filenames`).
  - Files are concatenated, with closer files later. Total size stops at `project_doc_max_bytes`, "default is 32 KiB".
  - [Codex AGENTS.md docs](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
- Codex memories:
  - "off by default". Enable with Settings > Personalization > "Enable Codex memories" or `[features] memories = true`; `/memories` sets per-chat use and generation.
  - Stored under `$CODEX_HOME/memories_v2/` (legacy `memories/`).
  - Generated in the background from "eligible prior chats" after they have been idle "long enough". Active and short-lived sessions are skipped, and secrets are redacted.
  - Skipped when rate-limit headroom is below `memories.min_rate_limit_remaining_percent`.
  - Separate `memories.extract_model` and `memories.consolidation_model` settings.
  - [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app) (redirected from developers.openai.com/codex/memories)
- Control: don't rely on hand-editing memory files as "the primary control surface". Reset with "Delete Codex memories". Scope is "the machine and Codex home directory". `memories.disable_on_external_context = true` excludes chats that used MCP, web search or tool search from generation — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app)
- Chronicle: an opt-in macOS research preview announced April 20, 2026 that adds screen-captured context to memories; reported to consume rate limits quickly — [Neowin](https://www.neowin.net/amp/openai-introduces-chronicle-for-codex-a-recall-like-memory-feature-for-developers-on-macos/) (search snippet only). The current docs instead describe "Computer History", a macOS feature that turns activity across allowed apps into memories — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app)

#### ChatGPT memory (product-design background)
- Two sources:
  - "Saved memories", which you ask for or ChatGPT saves automatically. They are stored separately from chats, so deleting a chat doesn't delete the memory.
  - "Reference chat history", which is derived from past chats and "can change as ChatGPT updates what is most useful to remember". The article states "no separate storage limit" for it.
  - [OpenAI Help: Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq)
- "Improved memory continually updates a broader summary of relevant context", while legacy is "a more explicit list of individual memory items". Saved-memory controls can include search, sorting, "automatic prioritization" and version history. Temporary chats neither create nor update memories — [OpenAI Help: Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq)
- "Project-only memory limits context to one project… outside chats cannot reference it". Turning off chat-history reference deletes derived info "within 30 days" — [OpenAI Help: Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq)

#### Cursor (rules; Memories feature added and then removed)
- Memories shipped as a feature around v0.51 (2025) — [Cursor forum: "0.51: Memories feature"](https://forum.cursor.com/t/0-51-memories-feature/98509) (thread title seen in search only)
- Removal: Cursor staff on Nov 25, 2025 said Memories was "intentionally removed starting from version 2.1.x". Users can run "Export memories" to an `.mdc` file and add it as User or Project Rules. No reason was given — [Cursor forum](https://forum.cursor.com/t/are-my-memories-gone/144057)
- After removal, users reported memories that kept applying without a UI, and legacy User Rules that still inject but don't show in Customize — [Cursor forum search results](https://forum.cursor.com/t/legacy-user-rules-still-apply-to-every-chat-but-they-no-longer-appear-in-customize-rules/174724) (search snippet only)
- Rules today:
  - `.cursor/rules/*.mdc` is version-controlled, with frontmatter `description`, `globs` and `alwaysApply`. Activation modes: Always Apply, Apply Intelligently, Apply to Specific Files, Apply Manually.
  - Rules are created with `/create-rule` or by asking the agent.
  - Team Rules come from the dashboard and admins can enforce them. Precedence is Team, then Project, then User.
  - AGENTS.md is supported at the root and in nested folders.
  - "Keep rules under 500 lines."
  - [Rules docs](https://docs.grok.com/build/agents-window/rules). Note: cursor.com/docs/context/rules now 308-redirects there, the page calls the product "Grok Build", and the Cursor forum header reads "Grok - Community Forum". I did not research the corporate background.

#### Windsurf / Cascade (now hosted on docs.devin.ai)
- Memories: Cascade "can generate and store memories on its own", or you ask it to "create a memory of …". They are "tied to the workspace where they were created", not available in other workspaces, and "do NOT consume credits" — [Windsurf docs: Cascade memories](https://docs.devin.ai/windsurf/plugins/cascade/memories)
- Memories "are not committed to your repository". For team or persistent knowledge, the docs recommend having Cascade write a Rule in `.windsurf/rules/` or `AGENTS.md` — [docs.windsurf.com memories.md](https://docs.windsurf.com/windsurf/cascade/memories.md) (search snippet only)
- A setting controls auto-generation; when it is off, Cascade creates memories only on request — [Windsurf changelog](https://windsurf.com/changelog) (search snippet only)
- Rules: `global_rules.md` (all workspaces) and `.windsurf/rules` (workspace, glob or description activation). "Rules files are limited to 12000 characters each." Enterprise "System" rules live in `/etc/windsurf/rules/*.md` and equivalents, and end users can't delete them — [Windsurf docs: Cascade memories](https://docs.devin.ai/windsurf/plugins/cascade/memories)
- The successor "Devin Local/Desktop" rules use `.devin/rules/*.md` with `trigger: always_on | glob | model_decision | manual`, read `AGENTS.md`, `AGENTS.local.md` (personal, not versioned) and `AGENT.md`, and import legacy `.windsurf/rules` — [Devin Desktop rules docs](https://docs.devin.ai/desktop/cascade/memories)

#### Devin (Knowledge, now migrating to Skills)
- "Knowledge is deprecated and will be removed in a future update. Existing items are being migrated automatically to Skills in Plugins." — [Devin docs: Knowledge](https://docs.devin.ai/product-guides/knowledge)
- Item shape: a required "Trigger Description", short content ("a handful of sentences"), and an optional `!macro`. Scope is Organization (the default), Enterprise (promotable), or pinned to one repo or all repos — [Devin docs: Knowledge](https://docs.devin.ai/product-guides/knowledge)
- Write path with human approval: "Devin suggests Knowledge based on chat feedback, and can also suggest updates to existing items". A person must save, edit or dismiss the suggestion — [Devin docs: Knowledge](https://docs.devin.ai/product-guides/knowledge)

#### Cline Memory Bank
- A methodology, not a built-in feature. A `memory-bank/` folder holds `projectbrief.md`, `productContext.md`, `activeContext.md`, `systemPatterns.md`, `techContext.md` and `progress.md`. Cline writes them under custom instructions placed in `.clinerules/memory-bank.md`. Cline reads "all Memory Bank files at the start of every task". "update memory bank" forces a full review. No size limits are given — [Cline docs: Memory Bank](https://docs.cline.bot/prompting/cline-memory-bank)

#### GitHub Copilot: custom instructions, Copilot Memory, Dreaming
- Timeline:
  - Early access for Pro/Pro+ on 2025-12-19 — [GitHub changelog](https://github.blog/changelog/2025-12-19-copilot-memory-early-access-for-pro-and-pro) (title only)
  - Public preview for all paid plans on 2026-01-15 — [GitHub changelog](https://github.blog/changelog/2026-01-15-agentic-memory-for-github-copilot-is-in-public-preview/) (search snippet only)
  - Default-on for Pro/Pro+ on 2026-03-04, with "Memories expire automatically after 28 days" — [GitHub changelog](https://github.blog/changelog/2026-03-04-copilot-memory-now-on-by-default-for-pro-and-pro-users-in-public-preview/)
  - Generally available on paid plans on 2026-10-28 — [GitHub changelog](https://github.blog/changelog/2026-10-28-github-intelligence-puts-your-code-context-and-history-to-work)
- Two memory types. Repository facts are "shared with collaborators" and require write access. User preferences follow the user across repos. Copilot "creates memories itself"; users cannot create or edit individual memories on GitHub.com. "The Copilot app and CLI interactive sessions can ask the user to approve storing a memory. Cloud agent and code review do not." — [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory)
- Stale-memory handling:
  - Copilot checks a repository fact's citations "against the current branch" before using it ("a judgment, not a system-enforced guarantee").
  - Internal votes up or down. Downvoted memories past a threshold stop being used and are deleted after a period of disuse.
  - Default expiry is 90 days. Admins can set repository facts to 7–180 days. The clock resets on upvote, not on retrieval.
  - [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory)
  - The 28-day figure in March 2026 conflicts with the 90-day default in the current docs. It looks like a later change, but no changelog I read confirms when.
- Copilot Dreaming (public preview, opt-in):
  - "adds, updates, and deletes memories automatically, without approval for each change".
  - Changes to checked-in files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `REVIEW.md`, `.github/skills/**`) are "proposed in a pull request. Files remain unchanged until you merge".
  - "There is no option to undo a run". Every run uses AI credits. It requires GPT-6.1 Sol and is not available on Copilot Pro.
  - [GitHub docs: Copilot Dreaming](https://docs.github.com/en/copilot/concepts/prompting-and-context/copilot-dreaming)

#### Gemini CLI (GEMINI.md, memory tool, Auto Memory)
- Hierarchy: `~/.gemini/GEMINI.md` (global), `./GEMINI.md` (project), `./src/GEMINI.md` (subdirectory). `/memory show` prints exactly what the model receives and `/memory reload` refreshes it — [Gemini CLI docs: memory management](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/tutorials/memory-management.md)
- Memory tool: the agent "Edits Markdown files with `write_file` or `replace`" and routes by tier:
  - Shared project instructions go to the repo `GEMINI.md`.
  - Private project notes go to a "per-project private memory folder".
  - Personal preferences go to `~/.gemini/GEMINI.md`.
  - Don't duplicate a fact across tiers.
  - [Gemini CLI docs: memory tool](https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/memory.md)
- Auto Memory (experimental, `experimental.autoMemory`, off by default):
  - Mines sessions idle for 3 or more hours with 10 or more user messages.
  - Drafts memory `.patch` diffs and `SKILL.md` files into a project-local inbox.
  - "Nothing is applied automatically". Users approve with `/memory inbox`.
  - It "cannot directly edit active memory files, settings, credentials, or project GEMINI.md files", and "Shared project GEMINI.md instructions cannot be auto-extracted".
  - [Gemini CLI docs: Auto Memory](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/auto-memory.md)

#### OpenHands
- Skills (formerly microagents) live in `.agents/skills/`; the legacy `.openhands/skills/` and `.openhands/microagents/` still work. Precedence is project, then user, then public. CLAUDE.md and GEMINI.md are recognized as repository context — [OpenHands docs: skills](https://docs.openhands.dev/overview/skills) (search snippet only)
- In-session memory is a condenser. The default `LLMSummarizingCondenser` summarizes history past a size limit — [OpenHands SDK: condenser](https://docs.openhands.dev/sdk/guides/context-condenser) (search snippet only). There is no documented cross-session memory file beyond skills and AGENTS.md (see Gaps).

### Inferences
- Comparison grid, derived from the findings above:

| Product | Human-written, checked-in | Agent-written memory | Per-write human review | Size or expiry control |
|---|---|---|---|---|
| Claude Code | CLAUDE.md, `.claude/rules`, AGENTS.md | `~/.claude/projects/<repo>/memory/` (per user, outside git); subagent `project` memory can be checked in | No | MEMORY.md 200 lines/25KB, enforced on write |
| Anthropic memory tool | n/a | `/memories` (developer storage) | Developer's choice | Developer caps and expiry |
| Managed Agents | Seeded read-only stores | Memory stores, read_write | No (versions and redact after the fact) | 100 kB per memory, 10k per store; Dreams |
| Claude apps | Project instructions | Topics per account or project | No (editable) | Background merge, History heading |
| Codex | AGENTS.md (32 KiB) | `~/.codex/memories_v2/` per machine | No | Background consolidation model |
| Cursor | `.cursor/rules`, AGENTS.md, Team Rules | Memories (removed in 2.1.x) | n/a now | Rules under 500 lines |
| Windsurf | `.windsurf/rules`, global, System | Workspace memories (local) | No | 12,000 chars per rules file |
| Devin | Knowledge, now Skills | Suggestions only | Yes | n/a |
| Copilot | instructions files | Repo facts and user prefs (server-side) | Sometimes (app/CLI) | 90 days default, votes; Dreaming |
| Gemini CLI | GEMINI.md | Private project folder, global file | Yes for Auto Memory (inbox) | Manual review |

- Products have moved away from hidden, unreviewable memory (Cursor removed it, Devin deprecated Knowledge). Where memory remains, it is files you can inspect, with audit trails (Managed Agents versions) or reviewable diffs and PRs (Gemini inbox, Copilot Dreaming).
- For a repo like this one, where `records/memory.md` is changed only through person-clicked buttons, the closest vendor analogues are Devin suggest-then-approve, the Gemini CLI inbox, and Copilot Dreaming's "PR for checked-in files" rule. Fully automatic writes (Claude Code auto memory, Copilot cloud agent) are kept to per-user or server-side stores, not to checked-in team files.

### Gaps
- When Claude Code removed the `#` quick-memory shortcut, and in which version: the current docs don't mention it, and the changelog search found nothing.
- The Windsurf memory storage path and an official note on not committing memories: the official page I fetched doesn't state them, and the "not committed" claim is snippet-only.
- OpenHands cross-session memory beyond skills and condensation: I found no official page.
- Google Jules memory: not researched (time budget).
- Copilot memory expiry history (28 days, then 90 days): no changelog found for the change.
- Devin playbooks and how they relate to Skills: not on the fetched page.

## Q2. What vendors report about automatic memory quality: wrong or over-general memories, users turning it off, privacy controls, leakage across projects

### Takeaway
Vendors report few hard numbers. GitHub (93% better preference adherence) and Anthropic's Managed Agents customers (Rakuten: 97% fewer first-pass errors) give positive figures. Many more vendors document caveats:
- extraction quality varies (Gemini)
- memories are a "recall layer", not rules (Codex)
- validation is "a judgment, not a guarantee" (Copilot)
- prompt injection can poison shared stores (Anthropic)
- memory can worsen sycophancy (OpenAI)

Cross-project isolation is a deliberate design point: Claude projects, ChatGPT project-only memory, Windsurf per workspace, and Claude Code per repo, with a documented SDK multi-tenant leak path.

### Cited Findings
- Positive metrics:
  - Copilot CLI sessions that used memory: "93% showed better adherence to developer preferences" and "42% showed more efficient workflows". No sample size is given — [GitHub changelog, 2026-10-28](https://github.blog/changelog/2026-10-28-github-intelligence-puts-your-code-context-and-history-to-work)
  - Managed Agents customers: Rakuten reported 97% fewer first-pass errors, 27% lower cost and 34% lower latency; Wisedocs a 30% faster verification; Netflix gave no numbers — [Claude blog](https://claude.com/blog/claude-managed-agents-memory)
- Quality caveats:
  - Gemini Auto Memory: "Extraction runs on a preview Gemini Flash model, so quality varies in separating durable patterns from one-off incidents". It "creates nothing unless the evidence is strong" — [Gemini CLI: Auto Memory](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/auto-memory.md)
  - Copilot: checking citations before use "is a judgment, not a system-enforced guarantee". Repository facts can come from PRs closed without merging. Memories that Copilot learned not to use "are hidden but may remain stored until they expire" — [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory)
  - Copilot Dreaming: "AI-generated guidance can be incorrect. Review proposed file changes before merging." — [GitHub docs: Copilot Dreaming](https://docs.github.com/en/copilot/concepts/prompting-and-context/copilot-dreaming)
  - Codex: keep "required team guidance in AGENTS.md"; memories are "a helpful recall layer", not the only source for rules that must always apply — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app)
  - Claude Code: CLAUDE.md and auto memory "aren't enforced configuration"; to block actions use hooks. "If two instructions contradict each other, Claude may pick one arbitrarily." — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
  - Managed Dreams: line-level directives "generally produce no change", because the pipeline "is a synthesis pass… not an editor" — [Managed Agents Dreams](https://platform.claude.com/docs/en/managed-agents/dreams)
- Safety and behavior:
  - OpenAI's sycophancy postmortem (May 2, 2025): "in some cases, user memory contributes to exacerbating the effects of sycophancy, although we don't have evidence that it broadly increases it" — [OpenAI: Expanding on sycophancy](https://openai.com/index/expanding-on-sycophancy/) (quote seen via search summary)
  - Anthropic tested "memory reinforcing harmful patterns, over-accommodation, and attempts to bypass safeguards" before the Pro/Max rollout and "identified areas where Claude's responses needed refinement". No metrics were given — [Claude blog: memory](https://claude.com/blog/memory)
  - Prompt injection: "a successful prompt injection could write malicious content into the store. Later sessions then read that content as trusted memory. Use read_only for reference material" — [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
  - Codex offers `memories.disable_on_external_context` to keep MCP and web-search chats out of memory generation — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app)
- Privacy controls and defaults:
  - Claude apps: sensitive topics (health, religion, politics, gender identity) "aren't saved by default". Government IDs, criminal history and financial account numbers are never saved. Team/Enterprise owners can turn memory off org-wide but "can't view or edit individual users' memories". Orgs created on or after Oct 31, 2026 start with memory on — [Claude Help Center](https://support.claude.com/en/articles/11817273)
  - Copilot: user preferences are on by default for Pro/Pro+/Max, and off for Business/Enterprise until an owner enables them. Business/Enterprise admins "can view, export, and delete" user preferences — [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory)
  - ChatGPT: "Don't mention this again" reduces references but does not delete the source. Logs of deleted saved memories may be kept "for up to 30 days". Improved memory is off by default in Healthcare and Regulated Workspace and is not covered by the BAA — [OpenAI Help: Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq)
  - Codex memories and Gemini Auto Memory are both off by default — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app); [Gemini CLI: Auto Memory](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/auto-memory.md)
  - Claude Code auto memory is on by default locally, but off by default in self-hosted environments — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Leakage across projects or tenants:
  - Claude Agent SDK: "In a shared container that serves multiple tenants, those files can leak one tenant's context into another tenant's session". Auto memory "loads into the system prompt regardless of settingSources", so set `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` and per-tenant `CLAUDE_CONFIG_DIR` — [Claude Code docs: Agent SDK hosting](https://code.claude.com/docs/en/agent-sdk/hosting#multi-tenant-isolation)
  - Claude apps present project boundaries as a safety guardrail: "Claude creates a separate memory for each project" — [Claude blog: memory](https://claude.com/blog/memory). Claude projects still read account memory unless "Use account memory" is off — [Claude Help Center](https://support.claude.com/en/articles/11817273)
  - ChatGPT project-only memory: outside chats cannot reference it — [OpenAI Help: Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq)
  - Copilot user preferences "follow that user across repositories". Code review and Agentic Autofix "never apply stored user-level preferences" — [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory)
- Users turning it off or losing it: when Cursor removed Memories, users asked "are my memories gone?" and some reported they couldn't clear old ones — [Cursor forum](https://forum.cursor.com/t/are-my-memories-gone/144057); [Cursor forum: Can't clear memories](https://forum.cursor.com/t/cant-clear-memories/148254) (title seen in search only)

### Inferences
- The documented failures are mostly about trust and provenance (injection, wrong guidance, sycophancy), not storage. That is why vendors add attribution and versions (Managed Agents), citations and votes (Copilot), and human gates for checked-in or shared files (Copilot PRs, the Gemini inbox).
- Isolation by project or workspace is the common answer to cross-context leakage. Personal preferences are the scope deliberately allowed to cross projects, and even then Copilot keeps them out of code review.

### Gaps
- No vendor published numbers on wrong-memory rates or opt-out rates.
- Cursor gave no official reason for removing Memories.
- No Claude Code auto-memory quality metrics were found.

## Q3. Sharing memory across a team: checked-in files vs per-user files, and keeping personal and team memory apart

### Takeaway
Every coding agent shares team knowledge through instruction files checked into git, and keeps personal or agent-learned notes in gitignored or home-directory files. Some products add an admin-managed org layer: managed CLAUDE.md, Windsurf System rules, Cursor Team Rules, Devin Enterprise knowledge. Copilot is the main exception: repository memories are stored server-side and shared with everyone who has write access. Managed Agents does the split with separate stores and access modes.

### Cited Findings
- Claude Code tiers:
  - Project CLAUDE.md is shared "via source control" and should hold "project-level standards rather than personal preferences".
  - `CLAUDE.local.md` is personal and gitignored.
  - User `~/.claude/CLAUDE.md` is personal across projects.
  - Managed policy CLAUDE.md is org-wide and can't be excluded with `claudeMdExcludes`.
  - To share personal notes across worktrees, import a home-directory file.
  - [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Claude Code auto memory is per user and per repo, outside the repo (`~/.claude/projects/...`). Subagent `project` memory (`.claude/agent-memory/`) is "shareable via version control" and recommended; `local` is not — [Claude Code docs: memory](https://code.claude.com/docs/en/memory); [Claude Code docs: subagents](https://code.claude.com/docs/en/sub-agents#enable-persistent-memory)
- Claude Code reads a repository's `AGENTS.md`, or a CLAUDE.md can import it, so one file serves several tools — [Claude Code docs: memory](https://code.claude.com/docs/en/memory)
- Cloud Claude projects: "Put instructions about a repository in its CLAUDE.md, and notes about the project in project memory" — [Claude Code docs: Claude projects](https://code.claude.com/docs/en/claude-projects#give-a-project-standing-context)
- Codex: "Keep required team guidance in AGENTS.md or checked-in documentation". Memories are tied to one machine — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app). Third parties note that Codex memories don't pool across teammates — [Mem0](https://mem0.ai/library/coding-agents/how-memory-works-in-codex-cli) (search snippet only)
- Cursor: Team Rules (admin-enforced), then Project Rules (`.cursor/rules`, version-controlled), then User Rules (personal) — [Rules docs](https://docs.grok.com/build/agents-window/rules)
- Windsurf: memories are workspace-local. For team knowledge, write a Rule or AGENTS.md — [docs.windsurf.com memories.md](https://docs.windsurf.com/windsurf/cascade/memories.md) (search snippet only). System rules are deployed by IT via MDM — [Windsurf docs](https://docs.devin.ai/windsurf/plugins/cascade/memories). Devin Desktop adds `AGENTS.local.md` for personal rules kept out of version control — [Devin Desktop rules](https://docs.devin.ai/desktop/cascade/memories)
- Devin: Knowledge is org-scoped by default, visible to all members, promotable to Enterprise, and can be enabled or disabled per user — [Devin docs: Knowledge](https://docs.devin.ai/product-guides/knowledge)
- Copilot: repository facts are "shared with collaborators" and need write access to create or view; user preferences are personal — [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory). Dreaming writes checked-in guidance only through PRs, and "Personal Dreaming does not change personal instruction or skill files" — [GitHub docs: Copilot Dreaming](https://docs.github.com/en/copilot/concepts/prompting-and-context/copilot-dreaming)
- Gemini CLI separates three tiers explicitly: shared repo `GEMINI.md`, a private per-project folder, and global personal. Auto Memory may propose only private or global memory and never shared `GEMINI.md` — [Gemini CLI: memory tool](https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/memory.md); [Gemini CLI: Auto Memory](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/auto-memory.md)
- Cline: Memory Bank instructions in `.clinerules/` are "stored in the repo, and easy to share with collaborators" — [Cline docs](https://docs.cline.bot/prompting/cline-memory-bank)
- Managed Agents: separate stores by owner, for example "one store for each end user, team, or project". Shared reference material is a read-only store attached to many sessions — [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)

### Inferences
- The consistent rule is: what the team must follow is checked in and written (or approved) by people. What the agent learns stays personal, local or server-side until a person promotes it. Copilot Dreaming and Gemini Auto Memory make the promotion step explicit (a PR, or the inbox).
- Products that let agents write shared memory directly (Copilot repo facts, Managed Agents read_write stores) pair it with attribution, votes and expiry, or versioning and redaction.

### Gaps
- Claude Code has no documented team-shared auto memory; the docs search for "team memory" returned nothing.
- How Copilot handles conflicting repository facts written by different contributors is not documented.

## Q4. Guidance on memory consolidation ("compact", "dream", periodic cleanup) and its results

### Takeaway
Consolidation is now a named feature at Anthropic (Managed Agents Dreams), GitHub (Copilot Dreaming) and in Claude apps (background merging). Codex has a consolidation model setting. Claude Code enforces an index size and nudges Claude to "merge or drop stale entries". The common designs are:
- write the output to a new store, or route it through review (Anthropic, GitHub for files)
- set a cost per run (Dreams scale with transcripts; Dreaming always uses credits)
- keep a history window (Claude apps 30 days; Managed versions 30 days)

Published results are thin: no vendor reports before-and-after quality numbers for consolidation itself.

### Cited Findings
- Anthropic's problem statement: memory writes "are local and incremental: over many sessions a memory store accumulates duplicates, contradictions, and stale entries". Dreams produce a new store with merges, stale entries replaced, and insights surfaced. The input is never modified. Anthropic advises: "Start with a small batch of sessions and scale up once you're satisfied with the curation quality". The Cookbook shows a do-it-yourself version ("Dreaming with a dynamic workflow") — [Managed Agents Dreams](https://platform.claude.com/docs/en/managed-agents/dreams)
- Managed memory best practice: "Condense or prune before the store fills up… You can also run a dreaming session, which consolidates fragmented content into a separate new output store… Switch your sessions over to that output store, then archive or delete the original" — [Managed Agents memory docs](https://platform.claude.com/docs/en/managed-agents/memory)
- Claude apps: background review "links related notes, merges duplicates, and moves outdated lines under a History heading", and keeps removed lines 30 days — [Claude Help Center](https://support.claude.com/en/articles/11817273)
- Claude Code: write-time enforcement. When MEMORY.md nears or exceeds 200 lines or 25KB, Claude is told to "merge or drop stale entries" and rewrite to under 140 lines. Subagents are "instructed to curate" an over-limit MEMORY.md — [Claude Code docs: errors](https://code.claude.com/docs/en/errors#memory-index-is-over-its-read-limit); [Claude Code docs: subagents](https://code.claude.com/docs/en/sub-agents#enable-persistent-memory). Auto memory and project-root CLAUDE.md are "Reloaded from disk" after `/compact`, while instructions given only in conversation can be lost — [Claude Code docs: context window](https://code.claude.com/docs/en/context-window#what-survives-compaction)
- Claude Code "Auto Dream" / `/dream`: only third-party posts describe it. They report a trigger of 24 hours and 5 or more sessions, `.bak` backups, and an "Auto-dream: off" toggle that couldn't be switched on. I found no official Anthropic documentation — [finisky](https://finisky.github.io/en/claude-code-auto-dream); [dev.to](https://dev.to/akari_iku/does-claude-code-need-sleep-inside-the-unreleased-auto-dream-feature-2n7m) (search snippets only; unverified)
- Copilot Dreaming: background, opt-in. It reads sessions, PR review feedback and code; edits memories directly; and opens PRs for instructions and skills. "Not every run makes changes or opens a pull request." "Every Copilot Dreaming run uses AI credits, including runs with no changes." Turning it off "does not undo its changes" — [GitHub docs: Copilot Dreaming](https://docs.github.com/en/copilot/concepts/prompting-and-context/copilot-dreaming)
- Copilot Memory also has passive pruning: vote-based retirement, plus a default 90-day expiry (admin-set 7–180 days for repository facts) that resets on upvote — [GitHub docs: Copilot Memory](https://docs.github.com/en/copilot/concepts/agents/copilot-memory)
- Codex: separate `memories.consolidation_model` ("global consolidation") and `memories.extract_model` settings. Background passes are skipped when rate-limit headroom is low — [Codex memories docs](https://learn.chatgpt.com/docs/customization/memories?surface=app)
- Gemini CLI: extraction is throttled, a lock file allows one run at a time, and a state file tracks processed sessions. Output goes to review, not straight to memory — [Gemini CLI: Auto Memory](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/auto-memory.md)
- Anthropic memory tool: expiry is the developer's job ("Periodically delete memory files that haven't been accessed in a long time"). The prompt nudge is "rename or delete files that are no longer relevant" — [Memory tool docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Cline: "update memory bank" forces a full review of every file. Auto Compact handles routine context, and manual updates are for checkpoints — [Cline docs](https://docs.cline.bot/prompting/cline-memory-bank)
- In-session compaction results (adjacent to memory):
  - OpenHands' condenser blog (Apr 9, 2025, background) reports "up to 2x" lower per-turn cost, with about 54% vs 53% solved on a SWE-bench Verified subset — [OpenHands blog](https://openhands.dev/blog/openhands-context-condensensation-for-more-efficient-ai-agents) (search snippet only)
  - An independent paper finds that simple observation masking roughly halves cost while matching solve rates — [arXiv 2508.21433](https://arxiv.org/abs/2508.21433v3) (search snippet only)
- Instruction-file hygiene: Claude Code's `/doctor prompt-audit` reports outdated or contradictory instructions and changes nothing until you ask — [Claude Code docs: memory](https://code.claude.com/docs/en/memory). Gemini: "Review GEMINI.md files periodically and remove outdated rules" — [Gemini CLI: memory management](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/tutorials/memory-management.md)

### Inferences
- Vendors treat consolidation as a separate, reviewable job, not as silent in-place rewriting. Anthropic writes to a new store, GitHub uses PRs for files, Gemini uses an inbox, and Claude apps keep a History heading and 30-day retention. That is a reasonable template for any company-memory file that people need to trust.
- Consolidation has an explicit compute cost per run (Dreams billed by tokens, Copilot credits even for no-op runs, Codex skipping when low on rate limit). So consolidation works best as a scheduled or explicitly triggered batch, not on every write.

### Gaps
- No vendor published a measured quality gain from consolidation itself. GitHub's 93% and 42% figures cover memory use, not Dreaming, and Rakuten's figures cover Managed Agents memory, not Dreams.
- The status of Claude Code auto-dream is unconfirmed by official docs.
- No public data on how often Copilot Dreaming PRs are merged or rejected.
