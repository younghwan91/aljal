# Dedicated agent-memory libraries and services (state as of 2026-12-21)

Scope: mem0, Letta (ex-MemGPT), Zep / Graphiti, Cognee, A-MEM, LangMem, MemOS, Memobase, Supermemory, plus projects that became popular in 2025-2026 (Hindsight, claude-mem, EverOS (ex-EverMemOS), memU, Memori, memvid, Basic Memory, MemMachine, MIRIX, LongMemory (ex-OpenMemory)). Anything before 2025 is marked "background".

Method notes for the report writer:
- Star counts, release dates, licenses and repo renames come from the GitHub REST API and PyPI JSON API, queried on 2026-12-21. They are primary data.
- `letta.com` blog pages returned HTTP 403 to automated fetches. Facts from Letta's blog (the filesystem-agent LoCoMo result) come only from search snippets and a secondary summary. They are flagged where used.
- Vendor benchmark numbers are self-reported unless stated otherwise. Several vendors quote other vendors' numbers without rerunning them. This is flagged where the numbers show it.

---

## Which projects are popular and active as of December 2026 (stars, latest releases)

### Takeaway
By stars, the largest "memory" repos in late 2026 are claude-mem (about 124k), Hindsight (about 76k), and mem0 (about 71k). Then come Cognee, Graphiti, and Supermemory at 32-34k each, and Letta at 26k. LangMem, Memobase, and A-MEM are small and have had little release activity in 2026. Two incumbents changed shape in 2026. Letta retired its V1 server repo in favor of `letta-code`. Zep's GitHub repo became an examples/integrations repo for an "enterprise context layer" product.

### Cited Findings
GitHub data via the API on 2026-12-21. "Latest" is the newest GitHub release unless noted.

| Repo | Stars | Created | Latest release (date) | License | Note |
|---|---|---|---|---|---|
| thedotmack/claude-mem | 123,688 | 2025-08-31 | v17.18.0 (2026-12-21) | Apache-2.0 | coding-agent session memory plugin — [GitHub](https://github.com/thedotmack/claude-mem) |
| hindsightai/hindsight (was vectorize-io/hindsight) | 75,585 | 2025-10-30 | v1.3.3 (2026-12-18) | MIT | [GitHub](https://github.com/hindsightai/hindsight) |
| mem0ai/mem0 | 70,788 | 2023-06-20 | Python v2.2.1 (2026-09-25); TS ts-v3.3.1 (2026-09-25) | Apache-2.0 | [GitHub](https://github.com/mem0ai/mem0), [PyPI mem0ai 2.2.1](https://pypi.org/project/mem0ai/) |
| topoteretes/cognee | 34,117 | 2023-08-16 | v1.6.17 (2026-12-18) | Apache-2.0 | [GitHub](https://github.com/topoteretes/cognee) |
| getzep/graphiti | 33,726 | 2024-08-08 | v1.0.1 (2026-12-17) | Apache-2.0 | [GitHub](https://github.com/getzep/graphiti) |
| supermemoryai/supermemory | 32,276 | 2024-02-27 | server-v0.0.9 (2026-10-12); PyPI `supermemory` 5.0.1 (2026-10-26) | MIT | [GitHub](https://github.com/supermemoryai/supermemory) |
| letta-ai/letta | 25,792 | 2023-10-11 | 0.16.8 (2026-05-14) | Apache-2.0 | V1 server retired; see letta-code — [GitHub](https://github.com/letta-ai/letta) |
| MemoriLabs/Memori (was GibsonAI/memori) | 18,785 | 2025-07-24 | v3.3.6 (2026-05-28) | NOASSERTION | [GitHub](https://github.com/MemoriLabs/Memori) |
| memvid/memvid | 17,462 | 2025-05-27 | v2.0.140 (2026-05-27) | Apache-2.0 | [GitHub](https://github.com/memvid/memvid) |
| NevaMind-AI/memU | 14,683 | 2025-07-29 | v3.0.0-beta.0 (2026-12-09) | NOASSERTION | [GitHub](https://github.com/NevaMind-AI/memU) |
| EverMind-AI/EverOS (was EverMemOS) | 14,125 | 2025-10-28 | v1.8.0 (2026-11-25) | Apache-2.0 | [GitHub](https://github.com/EverMind-AI/EverOS) |
| MemTensor/MemOS | 12,682 | 2025-07-06 | v2.0.36 (2026-11-09) | Apache-2.0 | [GitHub](https://github.com/MemTensor/MemOS) |
| getzep/zep | 5,052 | 2023-04-29 | zep-ingest-v0.4.1 (2026-11-17); PyPI `zep-cloud` 4.2.0 (2026-11-24) | Apache-2.0 | now examples/integrations only — [GitHub](https://github.com/getzep/zep) |
| basicmachines-co/basic-memory | 5,044 | 2024-12-02 | v1.1.0 (2026-12-06) | AGPL-3.0 | [GitHub](https://github.com/basicmachines-co/basic-memory) |
| CaviraOSS/LongMemory (was OpenMemory) | 4,649 | 2025-10-19 | V2.1.3 (2026-12-10) | Apache-2.0 | [GitHub](https://github.com/CaviraOSS/LongMemory) |
| letta-ai/letta-code | 4,049 | 2025-10-25 | v0.34.110 (2026-12-20) | Apache-2.0 | current Letta source — [GitHub](https://github.com/letta-ai/letta-code) |
| Mirix-AI/MIRIX | 3,535 | 2025-04-11 | no GitHub release | Apache-2.0 | [GitHub](https://github.com/Mirix-AI/MIRIX) |
| MemMachine/MemMachine | 3,099 | 2025-08-15 | v0.4.0 (2026-10-08) | Apache-2.0 | [GitHub](https://github.com/MemMachine/MemMachine) |
| memodb-io/memobase | 2,983 | 2024-09-03 | no GitHub release; PyPI `memobase` 0.0.27 (2025-11-08); last push 2026-01-11 | Apache-2.0 | looks dormant in 2026 — [GitHub](https://github.com/memodb-io/memobase) |
| langchain-ai/langmem | 1,826 | 2025-01-21 | no GitHub release; PyPI `langmem` 0.0.30 (2025-10-27) | MIT | [GitHub](https://github.com/langchain-ai/langmem) |
| agiresearch/A-mem | 1,244 | 2025-02-25 | no release; last push 2025-12-12 | MIT | eval code — [GitHub](https://github.com/agiresearch/A-mem) |
| WujiangXu/A-mem | 1,031 | 2025-01-30 | no release; PyPI `agentic-memory` 0.1.2 (2025-11-28) | MIT | [GitHub](https://github.com/WujiangXu/A-mem) |
| zjunlp/LightMem | 1,240 | 2025-06-11 | no release | MIT | [GitHub](https://github.com/zjunlp/LightMem) |
| campfirein/cipher → byterover-cli | 4,944 | 2025-06-19 | v3.16.1 (2026-05-27) | — | **archived** — [GitHub](https://github.com/campfirein/byterover-cli) |

- Letta's own README says Letta "is actively developed. The current source code lives in `letta-ai/letta-code`". The `archive` branch holds "the retired Letta V1 API server". — [letta-ai/letta README](https://github.com/letta-ai/letta)
- Letta Code is installed from npm (`@letta-ai/letta-code`). It ships a terminal UI, an App Server, Slack/Telegram/Discord channels, and a TypeScript Agent SDK. — [letta-ai/letta README](https://github.com/letta-ai/letta)
- Zep's repo now describes Zep as "the enterprise context layer for reliable agents" with two parts: "Context Lake" (governed Context Graphs over business data) and "Zep Agent Skills" (skills built from agent tasks). The repo "is **not** Zep's product or service" and contains examples, integrations, `zep-ingest`, and benchmarks. — [getzep/zep README](https://github.com/getzep/zep)
- Hindsight calls itself "the most popular open source agent memory by GitHub stars". The company renamed itself from Vectorize to Hindsight AI. — [Hindsight README](https://github.com/hindsightai/hindsight). This is contradicted by claude-mem's higher star count (123,688 vs 75,585 per GitHub API). Hindsight may not count claude-mem as "agent memory", since claude-mem is a coding-agent plugin.
- Cognee's README lists frequent late-2026 releases: v1.6.10 (2026-11-18) and v1.6.12 (2026-12-04, Azure Blob backend, Postgres graph migrations). — [Cognee README](https://github.com/topoteretes/cognee)
- A-MEM's authors released "FlexA-Mem: Budget-Adaptive Agentic Memory" in Oct 2026 as a stronger successor. — [WujiangXu/A-mem README](https://github.com/WujiangXu/A-mem)

### Inferences
- Popularity has shifted from SDK-style memory layers (mem0, LangMem) toward **plugins for coding and personal agents**: claude-mem, EverOS, memU, Memori, and the MemOS plugins all target Claude Code, Codex, OpenClaw, Hermes, and similar agents. Most 2026 READMEs lead with "install into your coding agent" instructions.
- The fastest growth is in projects created in the second half of 2025. claude-mem (Aug 2025) and Hindsight (Oct 2025) passed older projects within about 14 months.
- LangMem and Memobase show little 2026 release activity. Treat them as 2025-era references, not active contenders.

### Gaps
- PyPI package `letta` reports version 0.34.12 (2026-10-12) — [PyPI](https://pypi.org/project/letta/). The last GitHub release of `letta-ai/letta` is 0.16.8. I could not confirm what the PyPI `letta` package now contains (possibly letta-code-versioned tooling).
- The mem0 migration guide is titled "oss-v2-to-v3", but the Python package is at 2.2.1. The "v3" label may refer to the TS SDK (ts-v3.x) or to the algorithm. This was not resolved.
- Star counts can be inflated. I did not check star-farming for any repo.

---

## Memory taxonomy, storage backend and write path per project

### Takeaway
Most systems split memory into (a) an always-in-context "profile/core" layer and (b) a searchable store of extracted facts or episodes, built on vector search plus BM25, often with an entity graph. Systems differ mainly in **who writes**:
- An LLM extraction pipeline on every `add()`: mem0, Graphiti/Zep, Hindsight `retain`, Supermemory, Memori.
- The agent itself via tools: Letta/MemGPT, LangMem hot-path tools.
- Background or batch consolidation: Letta "dreaming" (formerly sleep-time), LangMem background manager, Memobase buffer flush, Cognee `improve`, Hindsight observations, claude-mem's observer agent, memU's skill-distillation job.

### Cited Findings

**mem0**
- 2025 paper design (arXiv 2504.19413, 28 Apr 2025). The extraction input is a conversation summary, the last m=10 messages, and the new message pair. For each candidate fact, the top s=10 similar memories are retrieved, and the LLM picks **ADD / UPDATE / DELETE / NOOP** via a tool call, with no separate classifier. — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413)
- 2025 graph variant "Mem0g". Memories are stored in **Neo4j** as a directed labeled graph of (source, relation, destination) triplets. New entities are matched to existing nodes by embedding similarity above a threshold. An LLM update resolver marks outdated relationships "as invalid rather than physically removing them". — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413)
- **New memory algorithm (April 2026)**: "Single-pass ADD-only extraction — one LLM call, no UPDATE/DELETE. Memories accumulate; nothing is overwritten." Also new: agent-generated facts are stored "with equal weight", entity linking, "multi-signal retrieval" (semantic + BM25 + entity, fused), and time-aware retrieval. — [mem0 README](https://github.com/mem0ai/mem0); the algorithm post is dated Apr 16, 2026 per [mem0.ai/research](https://mem0.ai/research)
- In OSS v3, graph memory (Neo4j/Memgraph) is **removed** from open source and is now "a Mem0 Platform feature, built in and always on". OSS entity matching uses a separate `{collection}_entities` collection, "unrelated to graph memory". `add()` "Returns `ADD` only". `custom_update_memory_prompt` is deprecated in favor of `custom_instructions`. — [Mem0 migration guide](https://docs.mem0.ai/migration/oss-v2-to-v3)
- Deployment options: library (`pip install mem0ai`, optional `mem0ai[nlp]` + spaCy for BM25/entity extraction), self-hosted server (docker compose, dashboard), and cloud platform. README: "Multi-Level Memory: Seamlessly retains User, Session, and Agent state". — [mem0 README](https://github.com/mem0ai/mem0)
- Agents can mint their own Mem0 API key (`mem0 init --agent`) "no email, no dashboard, no OTP". A human can claim the account later. — [mem0 README](https://github.com/mem0ai/mem0)

**Letta (formerly MemGPT)**
- Background (2023): MemGPT introduced OS-style "virtual context management", with the LLM paging between in-context and external memory via function calls — [MemGPT paper](https://arxiv.org/abs/2310.08560). The core/archival/recall terminology comes from this lineage. Not re-fetched this session; see Gaps.
- Legacy V1 memory blocks (code on the `archive` branch). A `Block` has `label` (e.g. "human", "persona"), `value`, `limit` ("Character limit of the block", default `CORE_MEMORY_BLOCK_CHAR_LIMIT` = 100000; persona/human defaults 20000), `read_only` ("Whether the agent has read-only access to the block"), and `description`. — [letta schemas/block.py (archive)](https://github.com/letta-ai/letta/blob/archive/letta/schemas/block.py), [letta constants.py (archive)](https://github.com/letta-ai/letta/blob/archive/letta/constants.py)
- **Letta Code (2026)**: "All context (including memory blocks) is tracked via git" in **MemFS**. Agents "programmatically rewrite their context", including system-prompt learning through memory blocks and skill learning. — [letta-code README](https://github.com/letta-ai/letta-code)
- MemFS layout: `$MEMORY_DIR` has a root `MEMORY.md` index, root files such as `persona.md` and `human.md`, `reference/` (its own `MEMORY.md`), and `skills/`. Each memory is **Markdown with YAML frontmatter** (`name`, `description`). Root files are "loaded into the agent's system prompt on every turn". Subdirectories stay out of context until needed. There is no vector index by default: agents use file-search and read tools, with optional keyword (MemFS Search mod) or semantic/hybrid (QMD) search. — [Letta MemFS docs](https://docs.letta.com/letta-code/memfs)
- Write path: the agent updates memory "when it learns something durable" and commits to MemFS. Users can direct it with `/remember`. **Dreaming** (the renamed sleep-time compute) runs background subagents that "review recent conversations, consolidate lessons, and update memory without interrupting your active work". It triggers after N completed agent steps or on context compaction. Memory subagents (dreaming, "memory doctor") use git worktrees so they don't block the main agent. — [Letta memory docs](https://docs.letta.com/letta-code/memory), [Letta MemFS docs](https://docs.letta.com/letta-code/memfs)
- Letta Code calls itself the work of "the creators of MemGPT and sleep-time compute (now called 'dreaming')". — [letta-code README](https://github.com/letta-ai/letta-code)
- Sleep-time compute paper (Lin, Snell, Wang, Packer, Wooders, Stoica, Gonzalez; 17 Apr 2025) — [arXiv 2504.13171](https://arxiv.org/abs/2504.13171):
  - about 5x less test-time compute for the same accuracy on Stateful GSM-Symbolic / Stateful AIME;
  - up to +13% / +18% accuracy;
  - 2.5x lower average cost per query when amortized across related queries.

**Zep / Graphiti**
- Graph structure (Zep paper, 20 Jan 2025) — [Zep paper (HTML)](https://arxiv.org/html/2501.13956):
  - an **episode subgraph** of raw messages/text/JSON, "a non-lossy data store";
  - a **semantic entity subgraph** of entities and relationship edges;
  - a **community subgraph** of clusters of entities with summaries.
- Graphiti's README defines a "context graph": each fact (an Entity→Relationship→Entity triplet) has a "validity window", and every derived fact "traces back" to its source episodes. Entity and edge types can be "prescribed" (Pydantic models) or "learned". Retrieval is hybrid (embeddings + BM25 + graph traversal) with "typically sub-second latency". — [Graphiti README](https://github.com/getzep/graphiti)
- Graph backends: bring-your-own Neo4j, FalkorDB, Amazon Neptune, or "Relate", or Zep's hosted graph DB service "Konig". — [Graphiti README](https://github.com/getzep/graphiti)
- Write path: `add_episode(...)` (text or JSON) runs LLM extraction of entities and edges, deduplication, and invalidation. Graphiti "depends on structured (JSON) output for entity/edge extraction and deduplication". — [Graphiti README](https://github.com/getzep/graphiti)
- The Graphiti MCP server warns: "The servers do not detect or block prompt injection." — [Graphiti README](https://github.com/getzep/graphiti)

**Cognee**
- API of four operations: `remember`, `recall`, `forget`, `improve`.
  - `remember` without a session goes to the permanent knowledge graph ("runs add + cognify + improve").
  - `remember` with `session_id` goes to "session memory (fast cache, syncs to graph in background)".
  - `recall` queries session memory first and falls through to the graph.
  - `forget(dataset=...)` deletes.
  — [Cognee README](https://github.com/topoteretes/cognee)
- Pipeline: ingestion turns text into entities, relationships, and chunks, and turns code into a symbol/dependency graph, "in one permanent memory per dataset". "When a session ends, `improve` reads what happened in it, the questions, answers and corrections, and writes the lessons into permanent memory." — [Cognee README](https://github.com/topoteretes/cognee)
- Storage: the README describes the traditional stack as graph DB + vector DB + Redis + relational DB. It offers "Run the whole memory layer on Postgres" (PGVector + graph in Postgres), but notes that Postgres-as-graph-store "is currently released as a demo feature. The production-ready version is available as a licensed product." It runs without an LLM key using a local GLiNER extractor plus local embeddings. — [Cognee README](https://github.com/topoteretes/cognee)

**A-MEM (Zettelkasten-style)**
- Xu et al., NeurIPS 2025 (arXiv 2502.12110; v1 17 Feb 2025, v11 8 Oct 2025). Each memory becomes a **note** with contextual description, keywords, and tags. The system creates links to similar historical notes ("Zettelkasten method"). **Memory evolution**: integrating a new note can update the context/keywords/tags of existing notes. — [A-MEM abstract](https://arxiv.org/abs/2502.12110)
- Evolution mechanics: retrieve nearest neighbors by embedding, then an LLM decides whether to evolve each one. "The evolved note replaces the original". The appendix prompt lists actions "strengthen, merge, prune", while the main text says "strengthen"/"update_neighbor", and the paper does not reconcile the two. Embeddings: all-minilm-l6-v2. — [A-MEM paper (HTML)](https://arxiv.org/html/2502.12110)

**LangMem (LangChain)**
- Taxonomy — [LangMem conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/):
  - **Semantic** memory is either *collections* (individual records) or *profiles*: "a single document that represents the current state", updated in place.
  - **Episodic** memory captures situation, reasoning, and outcome of successful interactions.
  - **Procedural** memory starts as system prompts and is refined by prompt optimizers.
- Write path. **Hot path**: the agent itself uses `create_manage_memory_tool` / `create_search_memory_tool`, which adds latency. **Background** ("subconscious"): memories are formed after a conversation or a period of inactivity by a memory manager. — [LangMem conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/), [LangMem README](https://github.com/langchain-ai/langmem)
- Storage: the core API is storage-agnostic. The stateful layer uses LangGraph `BaseStore` (get, semantic search, metadata filter). `InMemoryStore` is lost on restart. — [LangMem README](https://github.com/langchain-ai/langmem)

**MemOS (MemTensor)**
- The paper (arXiv 2507.03724, v1 4 Jul 2025, v4 3 Dec 2025) unifies **plaintext, activation-based (KV-cache) and parameter-level memory**. The unit is a **MemCube** "encapsulat[ing] both memory content and metadata such as provenance and versioning"; cubes can be composed, migrated, and fused. — [MemOS paper](https://arxiv.org/abs/2507.03724)
- Product: a "Unified Memory API" to add/retrieve/edit/delete memory "structured as a graph, inspectable and editable by design". Other features:
  - asynchronous ingestion via **MemScheduler**;
  - "Memory Feedback & Correction" in natural language;
  - self-host on **Neo4j + Qdrant**, or a local plugin on **SQLite**;
  - local plugins with "Hybrid retrieval (FTS5 + vector), smart dedup, tiered skill evolution". A 2026 local plugin covers "L1 traces, L2 policies, L3 world models, and crystallized Skills".
  — [MemOS README](https://github.com/MemTensor/MemOS)

**Memobase**
- A "user profile-based memory system". Each user has a structured **profile** (`topic`, `sub_topic`, `content`) plus an **event timeline** with "event gist". The README says it "works similarly to the memory system behind ChatGPT". Built on FastAPI + **Postgres + Redis**. — [Memobase README](https://github.com/memodb-io/memobase)
- Write path, explicitly not hot path: "we don't memoize users in hot path… We use buffer zones". The buffer flushes when it grows too large (e.g. 1024 tokens), after idleness (e.g. 1 hour), or on manual `flush()`. v0.0.40 fixed the LLM calls per run at 3 (previously 3-10). — [Memobase README](https://github.com/memodb-io/memobase)

**Supermemory**
- Claims to extract facts, build user profiles, handle "knowledge updates and contradictions", and forget "expired information". A user profile has a `static` part (long-term facts) and a `dynamic` part (recent context), returned in "~50ms". MCP tools: `memory` (save/forget), `recall`, `context`. — [Supermemory README](https://github.com/supermemoryai/supermemory)
- Storage: a "temporal vector-graph engine… Fact-based temporal graph that has Vector, FTS, and graph built in". Memories form in a second phase called **"dreaming"**. A separate learning model decides "what and how to learn, what is important, when to forget, creating relations". — [Supermemory docs: how it works](https://supermemory.ai/docs/concepts/how-it-works)
- It also ships a local single binary ("One binary. Zero config", runs offline with Ollama) and the "Supermemory Filesystem (SMFS)". — [Supermemory README](https://github.com/supermemoryai/supermemory)

**Hindsight (2025-2026)**
- Memory types — [Hindsight README](https://github.com/hindsightai/hindsight):
  - **world facts**;
  - **experiences** (the agent's own);
  - **observations**: "consolidated, evidence-backed beliefs";
  - **mental models**: standing answers to defined questions, rewritten in the background;
  - **pages**: wiki-like living documents "projectable onto disk as ordinary markdown".
- Operations: **retain** (LLM extracts facts, temporal data, entities, relations, then normalization), **recall** (4 parallel strategies: semantic, BM25, graph, temporal, merged with RRF plus a cross-encoder reranker), and **reflect** (deeper reasoning over the bank). — [Hindsight README](https://github.com/hindsightai/hindsight)
- Storage is PostgreSQL, with Oracle AI Database for enterprise. Optional small "decision models" (`hs-decide-1-flash` 0.8B, `hs-rerank-1`, `hs-embed-1`) replace many LLM calls inside recall, consolidation, and reflect. — [Hindsight README](https://github.com/hindsightai/hindsight)
- Paper (arXiv 2512.12818, 14 Dec 2025): "four logical networks" for world facts, agent experiences, synthesized entity summaries, and "evolving beliefs". — [Hindsight paper](https://arxiv.org/abs/2512.12818)

**claude-mem (coding-agent memory, 2025-2026)**
- Hooks in the agent "hand each tool call (what it reads, edits and runs) to a small local worker". "A second agent turns that activity into short observations, and writes a summary when the session ends". Storage is **SQLite + FTS5**. Each new session opens with "a compact index of past observations". Three-step retrieval: `search` (~50-100 tokens/result) → timeline → `get_observations` (~500-1,000 tokens/result). — [claude-mem README](https://github.com/thedotmack/claude-mem)

**EverOS (formerly EverMemOS)**
- "Every memory is stored as readable `.md` files in `~/.everos/`… while local SQLite and LanceDB stay in sync automatically". The files are an evolving `user.md` profile, daily `episode-YYYY-MM-DD.md` files, per-agent `skill_<name>/SKILL.md`, and shared `knowledge/`. The `.index/` holds "derived SQLite + LanceDB (rebuildable)". — [EverOS README](https://github.com/EverMind-AI/EverOS)

**memU**
- "A lightweight, agent-driven memory system that gives users a shared LLM wiki across sessions, agents, and devices". A scheduled job slices sessions into jobs. "The agent reads related existing skills, then chooses to do nothing, patch an existing skill, or create a new one". The result is readable skill Markdown, committed and embedded under a `skill` track. — [memU README](https://github.com/NevaMind-AI/memU)

**Memori**
- Paper (arXiv 2603.19935, 20 Mar 2026): an "Advanced Augmentation" pipeline converts dialogue into "compact semantic triples and conversation summaries". — [Memori paper](https://arxiv.org/abs/2603.19935)
- README: it captures structured memory "after each turn" in the background ("Augmentation occurs in the background incurring no latency"). It requires attribution to an `entity_id` and a `process_id`: "If you do not provide any attribution, Memori cannot make memories for you." — [Memori README](https://github.com/MemoriLabs/Memori)

**Basic Memory**
- Knowledge "lives as Markdown files that both you and your AI can read, write". "AI and humans write to the same files". It builds a knowledge graph from "observations and wikilinks". — [Basic Memory README](https://github.com/basicmachines-co/basic-memory)

### Inferences
- Over 2025-2026 the field converged on a **hybrid retrieval stack**: dense vectors + BM25/FTS + entity/graph links + temporal filtering, fused by rank fusion and/or a reranker. mem0 v3, Hindsight, Graphiti, Supermemory, and the MemOS local plugin all describe this.
- Pure "graph DB" architectures are being de-emphasized in OSS. mem0 moved graph memory to its paid platform. Cognee's production Postgres-graph is a licensed product. Hindsight and EverOS use Postgres or SQLite + LanceDB.
- 2026 coding-agent plugins (Letta MemFS, EverOS, memU, claude-mem, Hindsight "pages") increasingly store memory as **files** (Markdown + frontmatter, git), with indexes as derived, rebuildable artifacts.

### Gaps
- I did not re-fetch the MemGPT paper. The exact "core / archival / recall memory" definitions are background knowledge, cited only to the paper's arXiv page.
- Letta's legacy archival memory backend (vector store) and recall (conversation search) implementation details were not verified this session.
- Supermemory's relationship types ("updates / extends / derives") and `isLatest` versioning were not found in the fetched docs page.
- Cognee's default local backends (historically graph + vector + relational) were not confirmed from the current README beyond the Postgres option.
- MIRIX (six memory types), MemMachine, LightMem, and LongMemory (OpenMemory) were not examined beyond repo metadata.

---

## How they handle conflicting or stale facts (update vs append, timestamps, invalidation, decay, dedup)

### Takeaway
There are three strategies:
1. **LLM-decided in-place mutation**: mem0 2025 (ADD/UPDATE/DELETE/NOOP), LangMem profiles, A-MEM neighbor evolution.
2. **Append plus temporal invalidation**: Graphiti/Zep bi-temporal edges, Mem0g "mark invalid".
3. **Append-only with retrieval-time ranking**: mem0's April 2026 algorithm, which dropped UPDATE/DELETE entirely and relies on time-aware reranking.

Consolidation into higher-level "beliefs" that are refined rather than overwritten (Hindsight observations) and expiry or "forgetting" (Supermemory) are newer additions. Few systems document TTL/decay mechanics precisely.

### Cited Findings
- **mem0 2025**: DELETE "removes memories contradicted by new information"; UPDATE "augments an existing memory with complementary information". — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413)
- **mem0 2026**: "no UPDATE/DELETE. Memories accumulate; nothing is overwritten". "Newer facts are stored alongside older ones, and retrieval handles ranking". "Time-aware retrieval that ranks the right dated instance for queries about current state, past events, and upcoming plans". — [mem0 README](https://github.com/mem0ai/mem0), [Mem0 migration guide](https://docs.mem0.ai/migration/oss-v2-to-v3)
- mem0's research page says there is no overwrite or delete step so "history stays intact". Temporal classification happens at write time. A recency ranking ("memory decay") runs "fire-and-forget". It does not say further how stale facts are deprioritized. — [mem0.ai/research](https://mem0.ai/research)
- **Graphiti bi-temporal model** — [Zep paper (HTML)](https://arxiv.org/html/2501.13956):
  - timeline T holds real-world validity (`t_valid`, `t_invalid`); timeline T' holds ingestion/audit (`t'_created`, `t'_expired`);
  - an LLM compares a new edge against semantically related edges, and "if a contradiction overlaps in time, the existing edge's t_invalid is set to the new edge's t_valid";
  - under T' new information is prioritized;
  - entity resolution: name embedding (1024-d) cosine similarity + full-text search, then an LLM decides on duplicates and merges the summary;
  - edge dedup: hybrid search restricted to the same entity pair, then an LLM check.
- Graphiti README: "When information changes, old facts are invalidated — not deleted. Query what's true now, or what was true at any point in time". It contrasts "Explicit bi-temporal tracking with automatic fact invalidation" against GraphRAG's "LLM-driven summarization judgments". — [Graphiti README](https://github.com/getzep/graphiti)
- **Mem0g (2025)** marks outdated relationships invalid instead of deleting them "to enable temporal reasoning". — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413)
- **LangMem**: collections need reconciliation "by deleting or invalidating… or by updating or consolidating". Profiles update in place. Recall should weigh "similarity, importance, and strength", where strength reflects recency and frequency of use. The guide warns that over-extraction hurts precision and under-extraction hurts recall. — [LangMem conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/)
- **A-MEM**: neighbor notes are rewritten in place ("The evolved note replaces the original"). — [A-MEM paper (HTML)](https://arxiv.org/html/2502.12110)
- **Hindsight**: background consolidation into observations, "deduplicated beliefs… Each observation keeps its supporting evidence with exact quotes and a proof count, and is *refined* rather than overwritten when new evidence arrives". — [Hindsight README](https://github.com/hindsightai/hindsight)
- **Supermemory**: "handles knowledge updates and contradictions, forgets expired information" — [Supermemory README](https://github.com/supermemoryai/supermemory). The learning model decides "when to forget". No mechanics are given on the fetched docs page — [Supermemory docs](https://supermemory.ai/docs/concepts/how-it-works).
- **MemOS**: natural-language "feedback… correcting, supplementing, or replacing existing memories". Local plugins advertise "smart dedup". MemCubes carry "provenance and versioning" metadata. — [MemOS README](https://github.com/MemTensor/MemOS), [MemOS paper](https://arxiv.org/abs/2507.03724)
- **Letta Code**: every memory edit is a git commit, which gives "version history, conflict resolution, and a boundary between saved and uncommitted changes". Dreaming consolidates lessons in the background. — [Letta MemFS docs](https://docs.letta.com/letta-code/memfs), [Letta memory docs](https://docs.letta.com/letta-code/memory)
- **Memobase**: the profile is a structured topic/sub_topic store updated on buffer flush. The event timeline keeps dated events for temporal questions. — [Memobase README](https://github.com/memodb-io/memobase)
- **Cognee**: explicit `forget` (by dataset or `--all`). `improve` writes "questions, answers and corrections" into permanent memory. — [Cognee README](https://github.com/topoteretes/cognee)
- On the benchmark side, Zep criticized LoCoMo for having "no questions on knowledge updates (such as a user changing jobs)" — [Zep rebuttal](https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/). LongMemEval includes "knowledge updates" as one of five abilities — [LongMemEval](https://arxiv.org/abs/2410.10813).
- In Zep's own LongMemEval run, Zep *lowered* knowledge-update accuracy with gpt-4o-mini (76.9% → 74.4%) but raised it with gpt-4o (78.2% → 83.3%). — [Zep paper (HTML)](https://arxiv.org/html/2501.13956)

### Inferences
- mem0's 2026 move to ADD-only is a notable reversal: the LLM-driven UPDATE/DELETE design from its own 2025 paper was abandoned for append plus temporal ranking. Combined with Graphiti's "invalidate, don't delete" and Hindsight's "refine, don't overwrite", the 2026 consensus favors **preserving history and resolving at read time**, not destructive updates.
- Destructive LLM-decided deletes (mem0 2025 DELETE, A-MEM "prune/merge") risk silent loss of a correct fact when the extractor misjudges a contradiction. No surveyed system offers a human review of such deletes.

### Gaps
- No project documented a concrete TTL or decay formula that I could verify (mem0's "memory decay" and Supermemory's "forgetting" are named but not specified).
- I did not find a source quantifying how often LLM-decided UPDATE/DELETE operations are wrong in any of these systems.

---

## How they scope memory for multiple agents (private vs shared, access control)

### Takeaway
Every system scopes memory by some ID tuple: user/agent/session in mem0; namespaces in LangMem and Supermemory; banks in Hindsight; cubes in MemOS; entity/process in Memori; user/app/project in EverOS. "Sharing" between agents usually means two agents using the same scope ID. **Letta is the only project with a first-class shared-memory object across agents**: legacy shared memory blocks, and in 2026 org-owned git repositories attached to multiple agents. Fine-grained ACLs (read-only per agent, role-based) are rare. Letta's legacy `read_only` block flag and Supermemory's namespace-scoped API keys are the clearest examples.

### Cited Findings
- **mem0**: identifiers `user_id`, `agent_id`, `run_id`. In v3, `search()` and `get_all()` require them inside a `filters` dict; passing them as top-level kwargs raises `ValueError`. Empty IDs are rejected. — [Mem0 migration guide](https://docs.mem0.ai/migration/oss-v2-to-v3). The README describes "User, Session, and Agent state" — [mem0 README](https://github.com/mem0ai/mem0).
- **Letta (legacy V1)**: a memory block has `read_only` ("Whether the agent has read-only access to the block") plus project/template fields. — [letta block.py (archive)](https://github.com/letta-ai/letta/blob/archive/letta/schemas/block.py). Legacy "shared memory blocks" (one in-context block attached to several agents) are "still supported" by the legacy API, but the docs recommend migrating. — [Letta shared memory docs](https://docs.letta.com/concepts/shared-memory)
- **Letta (2026)** — [Letta MemFS docs](https://docs.letta.com/letta-code/memfs), [Letta shared memory docs](https://docs.letta.com/concepts/shared-memory):
  - "Each agent has its own MemFS".
  - **Shared memory** is "a Git repository hosted in Letta Cloud and owned by your organization", attached per agent (`letta shared-memory create --name team-memory`, `letta shared-memory attach team-memory --agent <id>`).
  - It is cloned next to the agent's MemFS. Agents must "commit and push their changes so other agents can pull them", and syncs fast-forward.
  - It can carry skills (`skills/<name>/SKILL.md`). Suggested uses are "team conventions, product knowledge, research, plans".
  - It requires cloud-hosted agents.
- Letta Code agents can call any other agent "(including themselves) as subagents". — [letta-code README](https://github.com/letta-ai/letta-code)
- **LangMem**: hierarchical namespaces such as `("acme_corp", "{user_id}", "code_assistant")`, filled at runtime from `RunnableConfig`. Shared namespaces are not discussed. — [LangMem conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/)
- **Supermemory**: a `namespace` is a "hard isolation boundary (user, tenant, project), carried in the URL". Metadata gives "soft dimensions inside a namespace". "Scoped API keys cannot cross a namespace" — [Supermemory docs](https://supermemory.ai/docs/concepts/how-it-works). Projects/container tags separate work and personal context — [Supermemory README](https://github.com/supermemoryai/supermemory).
- **Hindsight**: "A bank is an isolated memory store — one 'brain' for one user, agent, or project. Isolation is strict: no cross-bank leakage." Banks carry "disposition traits (skepticism, literalism, empathy)". Per-user restriction inside a bank uses metadata. There is one MCP endpoint per bank (`/mcp/{bank_id}/`). — [Hindsight README](https://github.com/hindsightai/hindsight)
- **MemOS**: "Multi-Cube Knowledge Base Management… enabling isolation, controlled sharing, and dynamic composition across users, projects, and agents". The cloud OpenClaw plugin advertises "multi-agent memory sharing", and the Hermes plugin "multi-agent collaboration". — [MemOS README](https://github.com/MemTensor/MemOS)
- **EverOS**: "Shared across agents — scoped cleanly by `user_id`, `app_id`, and `project_id`, separating user preferences from agent skills". The layout has `agents/<agent_id>/` for skills and `knowledge/` for shared wiki. The pitch is cross-tool: "Claude Code remembers what you decided in Codex." — [EverOS README](https://github.com/EverMind-AI/EverOS)
- **Memori**: `attribution(entity_id, process_id)` (user × agent/process) plus sessions grouping multi-step runs. — [Memori README](https://github.com/MemoriLabs/Memori)
- **memU**: "shared LLM wiki across sessions, agents, and devices". — [memU README](https://github.com/NevaMind-AI/memU)
- **Cognee**: one permanent memory "per dataset" plus `session_id` session memory. — [Cognee README](https://github.com/topoteretes/cognee)
- **Basic Memory Cloud**: multi-member plans ("Cloud includes 2 members, Pro includes 10"), with real-time co-editing between humans and agents. — [Basic Memory README](https://github.com/basicmachines-co/basic-memory)

### Inferences
- For team or multi-agent setups, the 2026 pattern is to **share a scope (namespace, bank, repo) and rely on the storage layer for consistency**. Letta uses git push/pull; others use a shared DB. Per-agent write permissions on shared memory are mostly undocumented. A shared scope means any attached agent can write to it unless the integrator adds a gate.
- Letta's 2026 shared memory turns multi-agent memory into a version-control problem (commit, push, fast-forward). This gives auditability for free but leaves merge-conflict semantics to git and the agents.

### Gaps
- Letta's docs pages did not state whether a shared-memory repository can be attached read-only to some agents, or how push conflicts are handled.
- Zep/Graphiti graph partitioning (e.g. `group_id`) and Zep's enterprise "governed access" ACLs were not verified this session.
- I found no system with per-memory ACLs (e.g. "agent A may read but not write fact X").

---

## Is memory human-readable and human-editable, and does any system require human approval of writes?

### Takeaway
Human-readable, file-based memory became mainstream in 2026 coding/personal-agent tools: Letta MemFS (Markdown + YAML frontmatter, git), EverOS (`~/.everos/*.md`), Basic Memory (two-way Markdown), memU skill Markdown, and Hindsight "pages" projectable to Markdown. Service-style layers (mem0, Zep, Supermemory, Memori) expose memory through APIs and dashboards. **None of the surveyed systems requires human approval before a memory write.** The closest are an optional *agent* self-review in Letta (explicitly "does not ask you for approval"), opt-in secret/PII filters (Hindsight Memory Defense, claude-mem `<private>` tags), and manual `/remember`-style commands.

### Cited Findings
- **Letta MemFS**: Markdown with YAML frontmatter under `$MEMORY_DIR`, every edit committed to git. In the web app you can "browse and edit MemFS files, review Git history and diffs, and change memory policy settings"; in the CLI, `/memory` or inspect `$MEMORY_DIR`. Memory can sync to a user GitHub repo (`/memory-repository set git@github.com:...`). — [Letta MemFS docs](https://docs.letta.com/letta-code/memfs), [Letta memory docs](https://docs.letta.com/letta-code/memory), [letta-code README](https://github.com/letta-ai/letta-code)
- **Letta dreaming approval**: the optional "Agent reviews before applying" setting revises proposed updates in "a second background conversation". This "uses more model tokens and does not ask you for approval". — [Letta memory docs](https://docs.letta.com/letta-code/memory)
- **EverOS**: "inspect in your editor, browse in Obsidian, or version with Git". The derived SQLite/LanceDB index is "rebuildable". — [EverOS README](https://github.com/EverMind-AI/EverOS)
- **Basic Memory**: "AI and humans write to the same files; sync keeps them in step". Plain Markdown with wikilinks, exportable "any time". — [Basic Memory README](https://github.com/basicmachines-co/basic-memory)
- **memU**: skills are written as readable Markdown (name, description, workflow, edge cases, pitfalls). The *agent* decides whether to patch or create a skill. — [memU README](https://github.com/NevaMind-AI/memU)
- **Hindsight**: pages are "living documents a bank writes about itself, organized in folders like a wiki… projectable onto disk as ordinary markdown". **Memory Defense** is "an opt-in, per-bank policy that scans every retain for secrets and PII against 45 patterns and either redacts… or blocks the item before it reaches storage". — [Hindsight README](https://github.com/hindsightai/hindsight)
- **claude-mem**: `<private>` blocks in prompts, tool inputs, and tool results "are removed before storage, search and Cloud Sync". A local web viewer and a "My Work" page let users browse memory, and every observation has a citable ID. — [claude-mem README](https://github.com/thedotmack/claude-mem)
- **MemOS**: memory is "inspectable and editable by design, not a black-box embedding store". It supports natural-language correction. — [MemOS README](https://github.com/MemTensor/MemOS)
- **Supermemory**: the MCP `memory` tool is called by the AI "automatically when you share something worth remembering". — [Supermemory README](https://github.com/supermemoryai/supermemory)
- **mem0**: the self-hosted server and the cloud have dashboards; the library has none. — [mem0 README](https://github.com/mem0ai/mem0)
- **Cognee**: its README demo shows "the ontology editor" applying a rule surfaced from a colleague's conflicting change. — [Cognee README](https://github.com/topoteretes/cognee)
- **Graphiti MCP** "do[es] not detect or block prompt injection" in episode content. — [Graphiti README](https://github.com/getzep/graphiti)

### Inferences
- The gap the market leaves open is a **human-in-the-loop write gate**: a proposed memory is visible but not active until a person approves it. Every surveyed system writes automatically, via an LLM extractor, the agent's own tool calls, or background consolidation. Human control comes only after the fact (edit files, view diffs, delete) or via pre-filters for secrets.
- Git-backed Markdown (Letta MemFS, EverOS) gives most of an approval workflow's raw material (diffs, history, revert). Neither project documents a pending/approve state, though.
- Because writes are automatic and Graphiti's MCP warns about prompt injection, memory poisoning through ingested content is a structural risk across these designs. This is my inference; dedicated safety research is covered elsewhere in this research set.

### Gaps
- I did not verify whether Zep Cloud or the mem0 Platform offer moderation or approval queues for memories in their enterprise tiers.

---

## What benchmarks report, and which claims are disputed

### Takeaway
LoCoMo and LongMemEval-S scores rose from the 50-75% range in 2025 to self-reported 88-95% in 2026: mem0 92.5/94.4, EverOS 94.61/94.00, Supermemory 93.0/94.0, MemOS 88.83/89.20, Hindsight 89.61/91.4. The numbers are hard to compare across vendors, for five reasons:
- different answer and judge models;
- retrieval budgets (mem0 top_200);
- best-of-N runs (EverOS "best of three");
- excluded categories (LoCoMo category 5);
- vendors citing rivals' old numbers instead of rerunning them.

The 2025 Mem0-vs-Zep-vs-Letta dispute established that **how a competitor is run** can swing its LoCoMo score by about 10 points. It also established that a plain filesystem agent (Letta, 74.0%) beat Mem0's reported best (68.44%). Vendors have since begun moving to larger benchmarks (BEAM 1M/10M) because LoCoMo and LongMemEval-S fit in modern context windows.

### Cited Findings

**Benchmark definitions**
- **LoCoMo** (Maharana et al., arXiv 2402.17753, Feb 2024; background): about 300 turns and 9K tokens per conversation on average, up to 35 sessions. Tasks are QA, event summarization, and multimodal dialogue generation. — [LoCoMo](https://arxiv.org/abs/2402.17753)
- In vendor evals, LoCoMo means 10 conversations with 1,540 questions across categories 1-4. — [mem0.ai/research](https://mem0.ai/research), [True Memory paper](https://arxiv.org/abs/2605.04897)
- Conflict on LoCoMo length: Zep says conversations average 16,000-26,000 tokens — [Zep rebuttal](https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/). Mem0's full-context baseline used 26,031 tokens per query — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413). memvid describes "10 × ~26K-token conversations" — [memvid README](https://github.com/memvid/memvid). Both figures contradict the paper's "9K tokens on avg".
- **LongMemEval** (Wu et al., ICLR 2025, arXiv 2410.10813): 500 curated questions testing five abilities (information extraction, multi-session reasoning, temporal reasoning, knowledge updates, abstention). It found "a 30% accuracy drop" for commercial assistants and long-context LLMs over sustained interactions. — [LongMemEval](https://arxiv.org/abs/2410.10813)
- LongMemEval_S averages about 115k tokens of context. — [Zep paper (HTML)](https://arxiv.org/html/2501.13956)

**The 2025 dispute (Mem0 vs Zep vs Letta)**
- Mem0 paper (28 Apr 2025), LoCoMo LLM-as-judge J score:

  | System | J score |
  |---|---|
  | Full-context | 72.90 ± 0.19 |
  | Mem0g | 68.44 ± 0.17 |
  | Mem0 | 66.88 ± 0.15 |
  | Zep | 65.99 ± 0.16 |
  | Best RAG | 60.97 |
  | LangMem | 58.10 |
  | OpenAI memory | 52.90 |
  | A-Mem | 48.38 |

  MemGPT has only F1/BLEU from "previously benchmarked methods", with no J score. — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413)
- The abstract claims: "26% relative improvements in the LLM-as-a-Judge metric over OpenAI", graph variant about 2% higher, "91% lower p95 latency" and ">90%" token savings vs full context. — [Mem0 abstract](https://arxiv.org/abs/2504.19413)
- Note: **full-context beat every memory system** in Mem0's own table (72.90 vs 68.44). Zep's rebuttal points this out. — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413), [Zep rebuttal](https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/)
- **Zep rebuttal** ("Lies, Damn Lies, & Statistics: Is Mem0 Really SOTA in Agent Memory?", dated May 6, 2025 in metadata) — [Zep rebuttal](https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/):
  - Zep says Mem0 assigned the user role to both speakers.
  - It says Mem0 put timestamps in message text instead of Zep's `created_at`.
  - It says Mem0 ran searches sequentially, inflating latency.
  - Zep's corrected score is **75.14% ± 0.17** J, about 10% relative above Mem0g. The page's meta description says 24%, an internal inconsistency.
  - A later, undated banner claims "80% at <200ms latency" on LoCoMo.
  - Zep called LoCoMo flawed: too short, no knowledge-update questions, category 5 lacks ground truth, some speaker misattributions and ambiguous questions. It recommended LongMemEval.
- Memobase republished Zep's corrected numbers as "Zep*" (74.11 single-hop / 66.04 multi-hop / 67.71 open / 79.79 temporal / 75.14 overall), citing a Zep-team issue. — [Memobase LoCoMo doc](https://github.com/memodb-io/memobase/blob/main/docs/experiments/locomo-benchmark/README.md)
- **Letta "Benchmarking AI Agent Memory: Is a Filesystem All You Need?" (Aug 12, 2025)**: a Letta agent on gpt-4o-mini with only file tools (grep, search_files, open, close) scored **74.0%** on LoCoMo, above Mem0's best reported 68.5% (Mem0g). Letta also said Mem0 did not answer its requests about how the MemGPT numbers were computed. **Snippet-only**: letta.com returned 403. Sources are [Letta blog (search snippet)](https://www.letta.com/blog/benchmarking-ai-agent-memory) and a secondary summary at [aktagon signals](https://signals.aktagon.com/articles/2026/02/benchmarking-ai-agent-memory-is-a-filesystem-all-you-need/). The Mem0 paper's own table confirms MemGPT had no J score — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413).
- Search-result commentary says Letta has not rerun the filesystem experiment against mem0's 2026 algorithm. Snippet-only, not verified. — [search results incl. towardsai](https://pub.towardsai.net/mem0-vs-zep-vs-letta-a-folder-of-text-files-shouldnt-beat-the-61k-star-memory-layer-9d7e65c5799c)

**Zep paper (Jan 2025)**
- DMR: Zep 94.8% vs MemGPT 93.4% (gpt-4-turbo). Full conversation got 94.4%, so the margin is tiny, and the paper itself calls DMR limited (about 60-message conversations). — [Zep paper (HTML)](https://arxiv.org/html/2501.13956)
- LongMemEval_S:

  | Model | Full context | Zep | Latency (full → Zep) | Context tokens (full → Zep) |
  |---|---|---|---|---|
  | gpt-4o-mini | 55.4% | 63.8% | — | 115k → about 1.6k |
  | gpt-4o | 60.2% | 71.2% | 28.9 s → 2.58 s | 115k → about 1.6k |

  — [Zep paper (HTML)](https://arxiv.org/html/2501.13956)
- Per-type drops: single-session-assistant fell 94.6% → 80.4% (gpt-4o). — [Zep paper (HTML)](https://arxiv.org/html/2501.13956)

**2026 self-reported results**

| System | LoCoMo | LongMemEval | Other | Caveats | Source |
|---|---|---|---|---|---|
| mem0 (Apr 2026 algorithm) | 92.5 (old 71.4) | 94.4 (old 67.8; 98.2 on assistant recall) | BEAM 1M 64.1, BEAM 10M 48.6 | "Single-pass retrieval… at a top_200 retrieval budget". "Scores reflect Mem0's managed platform, which includes proprietary optimizations not available in the open-source SDK". Eval framework open-sourced at `mem0ai/memory-benchmarks`. | [mem0 README](https://github.com/mem0ai/mem0) |
| EverOS | 94.61% | 94.00% | EverMemBench 66.67%; a subtle-memory set 71.75% | LoCoMo is the "best of three `agentic` runs on `gpt-4.1-mini` (up to 95.78% across configs)" | [EverOS README](https://github.com/EverMind-AI/EverOS) |
| MemOS (2026-07-02 news) | 88.83 | 89.20 | Claims to lead "OmniMemEval… 14 commercial memory products across ten datasets". With MemOS, OpenClaw task completion went 36.63% → 50.87% | — | [MemOS README](https://github.com/MemTensor/MemOS) |
| Hindsight (paper, Dec 2025) | up to 89.61% | 91.4% (larger backbone) | 20B open backbone: 39% → 83.6% vs full context with same backbone | "independently reproduced by research collaborators at the Virginia Tech Sanghani Center… and The Washington Post. Other scores are self-reported by software vendors." | [Hindsight paper](https://arxiv.org/abs/2512.12818), [Hindsight README](https://github.com/hindsightai/hindsight) |
| Supermemory | 93.0% | LongMemEval-S 94.0% (Nov 2026 cloud run) | BEAM 10M 0.705, ATM-Bench 0.768, DolphinBench 83.0% | The same chart appears to list Mem0 v3 93.4%, Honcho 90.4%, Zep 71.2%, full context 60.2%, but the page does not label bars, so this mapping is by list order and uncertain. README claims "#1 on… LongMemEval, LoCoMo, and ConvoMem" | [Supermemory research](https://supermemory.ai/research), [Supermemory README](https://github.com/supermemoryai/supermemory) |
| Memobase v0.0.37 (2025) | 75.78 overall (temporal 85.05) | — | — | Ran its own numbers but pasted competitors' numbers from the Mem0 paper | [Memobase LoCoMo doc](https://github.com/memodb-io/memobase/blob/main/docs/experiments/locomo-benchmark/README.md) |
| Memori | 81.95%, 1,294 tokens/query (paper, Mar 2026); "87% overall accuracy" at "721 tokens per query" (README, later) | — | — | Two different figures from the same vendor | [Memori paper](https://arxiv.org/abs/2603.19935), [Memori README](https://github.com/MemoriLabs/Memori) |
| Cognee | — | — | BEAM 0.79 at 100K tokens (four rounds over **20 questions from one held-out conversation**); 0.67 at 10M ("exploratory", routing selected and scored on the same question set) | Small sample, flagged by Cognee itself | [Cognee README](https://github.com/topoteretes/cognee) |
| memvid | "+35% SOTA on LoCoMo" | — | — | No absolute number in the README snippet | [memvid README](https://github.com/memvid/memvid) |

- Supermemory's README LongMemEval claim, "95% Recall@15 while adding only ~720 tokens of context", is a **retrieval-recall** metric, not end-to-end QA accuracy. — [Supermemory README](https://github.com/supermemoryai/supermemory)
- Supermemory's BEAM 10M comparison: Supermemory 0.705 (Dec 2026), Hindsight 0.641 (Apr 2026), Zep/Graphiti 0.561 ("OmniMemEval snapshot", self-hosted, different judge), Mem0 0.486 (Apr 2026). Supermemory says it "audited BEAM, applied corrections to supermemory's scores, and used evaluation questions to refine retrieval and prompting", and that three comparison runs predate an August 2026 evaluator fix. — [Supermemory research](https://supermemory.ai/research)

**Third-party / non-vendor evaluation**
- "Storage Is Not Memory" (Adler & Zehavi, arXiv 2605.04897, May 2026), with a matched gpt-4.1-mini answer model on LoCoMo:

  | System | LoCoMo |
  |---|---|
  | EverMemOS | 94.5% |
  | True Memory Pro (the authors' system) | 93.0% (3-run mean) |
  | Zep | "approximately 71%" |
  | Supermemory | 65.4% |
  | Mem0 | 61.4% |

  It also reports LongMemEval 87.8% and BEAM-1M 76.6% for True Memory Pro vs Hindsight's published 73.9%. The abstract does not say whether competitors were rerun. — [True Memory paper](https://arxiv.org/abs/2605.04897)
- A-MEM (NeurIPS 2025) LoCoMo, gpt-4o-mini, F1:
  - multi-hop 27.02 vs MemGPT 26.65 (so the claimed "at least two times better" multi-hop gain does not hold on F1; it appears only in ROUGE-L);
  - temporal 45.85 vs 25.52;
  - single-hop 44.65 vs 41.04.
  — [A-MEM paper (HTML)](https://arxiv.org/html/2502.12110)

### Inferences
- **Score inflation and saturation**: full context with gpt-4o-mini scored 72.90 on LoCoMo in 2025. Several 2026 systems claim 92-95%. Answer models changed in that time (gpt-4.1-mini, newer frontier models), and so did retrieval budgets (mem0's top_200 and about 7K tokens) and run selection (EverOS best-of-3). Much of the jump is likely due to setup rather than memory architecture. This is an inference; no source isolates the factors.
- **Rival numbers are often stale**: Supermemory's Zep 71.2% equals Zep's own Jan-2025 gpt-4o LongMemEval number. Its Mem0 BEAM-10M 0.486 equals Mem0's self-reported 48.6. Memobase's competitor rows are copied from the Mem0 paper. This suggests copying rather than reruns.
- **Large disagreement on Mem0**: Mem0 self-reports 92.5 (managed platform, Apr 2026), while the May 2026 "Storage Is Not Memory" paper lists Mem0 at 61.4% with gpt-4.1-mini. The likely explanations are OSS vs platform, old vs new algorithm, or different settings. The sources do not resolve it.
- **Letta's filesystem result still stands as the key negative finding**: on LoCoMo-scale data, an agent with grep/open tools over raw transcripts matched or beat specialized memory layers in 2025. This supports the 2026 trend toward file-based memory, including Letta's own MemFS without a vector index by default.
- Benchmarks reward recall of conversational facts. None of the headline benchmarks measures write correctness (wrong or poisoned memories), multi-agent sharing, or human-governed memory.

### Gaps
- I could not read Letta's benchmark post directly (403), so the 74.0% figure and its exact protocol rely on snippets.
- I found no fully independent, multi-vendor rerun with published code that covers mem0 v3, Zep, Supermemory, Hindsight, and EverOS under one protocol. MemOS's "OmniMemEval" and Supermemory's "MemoryBench" exist but are vendor-run.
- Zep's own 2026 numbers: its `benchmarks/` directory has LoCoMo/LongMemEval harnesses, but the README shows only example config/output, with no headline 2026 score I could confirm.

---

## Cost and latency trade-offs they report (tokens per turn, p95 latency)

### Takeaway
Memory layers trade a write-time LLM cost for much smaller read-time context. Reported read-time contexts are about 0.7K-7K tokens versus 26K (LoCoMo) or 115K (LongMemEval_S) for full context, with retrieval latencies in the 50 ms to about 1 s range. Agentic or LLM-heavy retrieval costs seconds: LangMem p95 about 60 s in Mem0's run, EverOS agentic 6.7 s median. Write-side costs (LLM calls per ingested turn) are reported far less often than read-side costs.

### Cited Findings
- **Mem0 paper (2025)**: total p95 1.440 s (Mem0), 2.590 s (Mem0g), 2.926 s (Zep as run by Mem0), 60.40 s (LangMem), 17.117 s (full context).
  - Search p95: 0.200 s (Mem0) and 0.778 s (Zep).
  - Tokens per query: Mem0 1,764; Mem0g 3,616; Zep 3,911; LangMem 127; A-Mem 2,520; OpenAI 4,437; full context 26,031.
  - Stored memory per conversation: Mem0 about 7k tokens, Mem0g about 14k, and Zep's graph "in excess of 600k tokens".
  — [Mem0 paper (HTML)](https://arxiv.org/html/2504.19413)
- **Zep rebuttal**: corrected p95 search 0.632 s (from AWS us-west-2 via NAT) vs Mem0g 0.657 s. Mem0 Base was 0.200 s, but Zep says it is "not apples-to-apples". — [Zep rebuttal](https://www.getzep.com/blog/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/)
- **Zep paper**: LongMemEval_S latency 28.9 s → 2.58 s (gpt-4o) and context 115k → about 1.6k tokens. — [Zep paper (HTML)](https://arxiv.org/html/2501.13956)
- **mem0 2026**: LoCoMo about 7.0K tokens, p50 0.88 s; LongMemEval 6.8K, p50 1.09 s; BEAM 1M/10M about 6.7-6.9K tokens, about 1.0 s — [mem0 README](https://github.com/mem0ai/mem0). About 6,900 tokens per retrieval vs "25,000+" for full context, and "about 2x faster extraction" from ADD-only — [mem0.ai/research](https://mem0.ai/research).
- **Supermemory**: LongMemEval-S 488 ms with 5.0K tokens; ATM-Bench 188 ms with 5.3K; BEAM 10M 265 ms with 14K tokens, vs Zep at about 176K tokens/question — [Supermemory research](https://supermemory.ai/research). Profiles in "~50ms". The SMFS filesystem uses "3.0× fewer tokens on Claude (24M vs 72M)" on a 110-question xAFS benchmark — [Supermemory README](https://github.com/supermemoryai/supermemory).
- **EverOS**: local search median latency 0.27 s (hybrid) and 6.7 s (agentic). — [EverOS README](https://github.com/EverMind-AI/EverOS)
- **Memori**: 1,294 tokens/query, "about 5% of the full context", "67% fewer tokens" than competitors, ">20x" savings vs full context (paper) — [Memori paper](https://arxiv.org/abs/2603.19935). 721 tokens/query, "2.8% of the full-context footprint" (README) — [Memori README](https://github.com/MemoriLabs/Memori).
- **A-MEM**: "approximately 1,200 tokens per memory operation" (85-93% less than 16,900 for LoCoMo/MemGPT baselines), but Table 1 lists 2,520. Cost "less than $0.0003" per operation (no calculation shown). About 5.4 s per operation with gpt-4o-mini, 1.1 s with local Llama 3.2 1B. — [A-MEM paper (HTML)](https://arxiv.org/html/2502.12110)
- **Memobase**: per-user buffer batch-processing "distribute[s]" LLM overhead. v0.0.40 cut LLM calls per run to a fixed 3, about 40-50% fewer tokens. `context` API search takes 500-1000 ms. — [Memobase README](https://github.com/memodb-io/memobase)
- **MemOS**: the cloud OpenClaw plugin claims "72% lower token usage"; MemScheduler claims "millisecond-level latency". — [MemOS README](https://github.com/MemTensor/MemOS)
- **Letta dreaming / sleep-time**: the review option "uses more model tokens" — [Letta memory docs](https://docs.letta.com/letta-code/memory). The sleep-time paper reports about 5x less test-time compute and 2.5x lower per-query cost when amortized — [arXiv 2504.13171](https://arxiv.org/abs/2504.13171).
- **claude-mem**: index rows are about 50-100 tokens vs about 500-1,000 for full records. The README itself says "The ratio is not a measured recall or end[-to-end]…" result. — [claude-mem README](https://github.com/thedotmack/claude-mem)
- **Hindsight**: small local decision/rerank/embed models (0.8B / 114M / 112M) mean "Hindsight sends far fewer [judgments] to your LLM". Mental models are read as "a database read — no retrieval, no LLM call". The live benchmark site publishes per-model accuracy, latency, and cost. — [Hindsight README](https://github.com/hindsightai/hindsight)
- **memvid**: "0.025ms P50 and 0.075ms P99" (retrieval only, not end-to-end). — [memvid README](https://github.com/memvid/memvid)

### Inferences
- Read-side token savings of 10-100x versus full context are consistent across vendors. Write-side cost (extraction LLM calls on every turn, background consolidation, graph-building tokens, e.g. Zep's 600k-token graph per LoCoMo conversation in Mem0's measurement) is the under-reported half of the trade-off.
- Batch or background writing (Memobase buffers, LangMem background manager, Letta dreaming, Cognee `improve`, Hindsight consolidation) keeps write cost off the user-facing path but adds staleness: a fact is not retrievable until the batch runs.

### Gaps
- No vendor in this set published a per-turn **write** cost in tokens for its current (2026) version, except Memobase's "fixed 3 LLM calls per run" and A-MEM's per-operation tokens.
- Latency numbers come from different regions, hardware, and models, and are not comparable across vendors.
