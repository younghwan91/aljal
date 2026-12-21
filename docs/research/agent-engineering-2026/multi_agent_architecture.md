# Multi-agent architecture and coordination patterns (official lab and framework blogs, 2025 to 2026-12)

Scope note: primary sources were fetched and read unless a line says "(search snippet)" or "(secondary)". Dates are publication dates as shown on the page. Anything before 2025 is marked as background. Research date: 2026-12-21.

## 1. What Anthropic published on lead agent + subagents: when it helps, how the lead delegates, what it costs

### Takeaway
Anthropic's 2025 research-system post is still the strongest published case for orchestrator-worker. It reports +90.2% over a single agent at about 15x chat tokens, but only for broad, parallel, read-heavy work. By late 2026 Anthropic's guidance moved toward one agent loop with skills and tool search as the default. It now keeps subagents for context isolation, parallel fresh-context work and black-box verification, and recommends a coordinator over peer-to-peer teams.

### Cited Findings
**"How we built our multi-agent research system" (2025-06-13, Anthropic Engineering)**
- Architecture: orchestrator-worker. A lead agent (Claude Opus 4) plans, spawns parallel subagents (Claude Sonnet 4) and compiles the answer. A separate CitationAgent attributes claims. The lead saves its plan to Memory because its context is truncated past 200,000 tokens. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Gain: multi-agent (Opus 4 lead + Sonnet 4 subagents) beat single-agent Opus 4 by **90.2%** on Anthropic's internal research eval. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Cost: agents use about **4x** the tokens of chat; multi-agent systems about **15x**. On BrowseComp, three factors explained **95%** of performance variance, and token usage alone explained **80%** (the other two were tool-call count and model choice). Upgrading to Sonnet 4 gave a larger gain than doubling the token budget on Sonnet 3.7. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Good fit: "heavy parallelization, information that exceeds single context windows, and interfacing with numerous complex tools", plus tasks valuable enough to pay for the tokens. Poor fit: tasks that need shared context or many inter-agent dependencies. "Most coding tasks" have fewer parallelizable subtasks than research, and agents are not yet good at real-time coordination. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- How the lead delegates: each subagent gets an objective, an output format, guidance on tools and sources, and clear task boundaries. Vague briefs caused duplicate work; in one run, one subagent studied the 2021 automotive chip crisis while two others both researched 2025 supply chains. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Effort-scaling rules written into the prompt: simple fact-finding uses 1 agent and 3–10 tool calls. Direct comparisons use 2–4 subagents with 10–15 calls each. Complex research uses more than 10 subagents with divided responsibilities. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Failure modes seen early on:
  - spawning **50 subagents** for simple queries
  - searching endlessly for sources that don't exist
  - subagents distracting each other with too many updates
  - overly long, specific search queries
  - preferring SEO content farms over authoritative sources

  — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Speed: the lead launches **3–5** subagents in parallel, and each subagent runs **3+** tools in parallel. This cut research time "by up to 90%" for complex queries. A tool-testing agent that rewrote bad MCP tool descriptions cut task completion time by **40%**. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- Limits and operations:
  - Execution is synchronous. The lead can't steer subagents mid-run and subagents can't coordinate with each other. Async execution is planned but "adds complexity."
  - Agents are stateful and errors compound, so the system resumes from the failure point using checkpoints and retries.
  - Rainbow deployments shift traffic gradually so running agents aren't broken.
  - Subagents write outputs to the filesystem and pass back lightweight references, which reduces information loss and token overhead.
  - Evals started with about **20** real queries and a single LLM-judge call (0.0–1.0 score plus pass/fail), with human testing kept.

  — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)

**"Building a C compiler with a team of parallel Claudes" (2026-02-05, Nicholas Carlini, Anthropic Engineering): "agent teams"**
- Scale and cost:
  - **16** parallel Claude instances
  - nearly **2,000** Claude Code sessions over two weeks
  - **2 billion** input and **140 million** output tokens, just under **$20,000** in API cost
  - result: a ~**100,000-line** Rust C compiler that builds Linux 6.9 on x86, ARM and RISC-V

  — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)
- Coordination had no orchestrator agent and no inter-agent messages:
  - Each agent ran in its own Docker container with a clone of a shared bare git repo.
  - An agent claimed a task by writing a lock file to `current_tasks/`, and git sync forced collisions to pick another task.
  - A bash loop restarted a fresh session whenever one ended.

  — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)
- Failure: on the Linux kernel, all 16 agents hit the same bug and overwrote each other's fixes, so 16 agents gave no benefit. The fix was to use GCC as a known-good oracle: most files were compiled with GCC and a random subset with Claude's compiler, so agents could work on different files. Late in the project, new features often broke existing ones, which needed stricter CI. — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)
- Role specialization was used: one agent each for removing duplicate code, compiler performance, output-code efficiency, Rust-design critique, and documentation. — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)
- Harness lessons:
  - The verifier must be "nearly perfect" or Claude solves the wrong problem.
  - Avoid context pollution: print only a few lines and keep `ERROR` and the reason on one line.
  - Claude has "time blindness", so a `--fast` mode runs a 1% or 10% sample of tests.
  - Fresh-context agents need extensive READMEs and progress files.
  - Parallelism worked well while there were many distinct failing tests, and poorly on "one giant task."

  — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)

**"Building agents: When to fold subagents into your main agent loop" (2026-10-22, Diane Sarkis, claude.com resources)**
- Core recommendation: "fewer subagents", with context and capabilities handled by progressive disclosure (skills loaded when needed, tools found by tool search) in one model, one context window and an open-ended tool loop. A "single agent with skills" frequently beat both one-prompt and subagent designs on quality, often at lower cost and latency. — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)
- Subagents are still worth it in three cases: (1) measurable degradation from context bloat in one loop, (2) tasks that must run in parallel with fresh context windows that are discarded afterward, or (3) one agent can't reliably choose tools or follow conflicting instructions. — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)
- Costs reported:
  - "Every call is a nested model loop that adds latency."
  - "Each call still hands back a lossy summary", which the article calls a "telephone game."
  - One customer saw "roughly 2x faster runtime" after moving from a multi-agent harness to a single loop.
  - A dozen specialist subagents made "a consistent on-brand experience difficult to maintain."
  - Organizations sprawl to "hundreds" of overlapping subagents that mirror the org chart ("Conway's law at work").

  — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)
- Other numbers:
  - Anthropic "reduced Claude Code's system prompt for more advanced models by over 80%."
  - "once you exceed 30-50 tool definitions in the system prompt, tool choice tends to degrade."
  - Evals can start with "10 golden examples."
  - In one sample support agent, folding a subagent in broke a step: the main agent stopped asking the shipping specialist for the delivery date. This showed up in only 1 of 2 runs, so run each task more than once.

  — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)
- Delegation rules:
  - Give a subagent "a piece of work that needs little from the rest of the system" and have it "hand back a compact result." Good candidates are independent research paths, components with clean interfaces, and black-box verification.
  - Split by context, not by problem type.
  - Call subagents as tools with a shared response schema. Keep full handoffs for when a subagent must talk to the user directly.
  - The main agent should check subagent conclusions against real data.

  — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)

**"Worse together: How performance breaks down in multi-user multi-agent teams" (2026-11-11, Anthropic Alignment Blog; Paliskara, Namchittai, Tay, Griffin, Lampinen)**
- Setup: four shared-resource environments (API-token budget, clinic calendar, group order or booking, merge queue). Four formations were compared: solo, coordinator (one agent serves all users), silent team, and peer-to-peer team. Models were Claude Opus 5 and Sonnet 5, plus GPT-5.6 and Qwen3.8-max in one environment. — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)
- Coordinators beat peer-to-peer teams in all four environments for both Claude models, by "about 10 to 45 percentage points." Share of best outcome, coordinator vs team:

  | Environment | Opus 5 | Sonnet 5 |
  |---|---|---|
  | API key | 64 vs 30 | 32 vs 12 |
  | Clinic | 84 vs 71 | 74 vs 65 |
  | Personal assistant | 88 vs 44 | 75 vs 37 |
  | Merge queue | 92 vs 81 | 93 vs 78 |

  — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)
- Fewer agents acted as teams grew from 4 to 16: the share that ever acted fell from 66% to 10% (Sonnet 5) and from 82% to 25% (GPT-5.6-sol). — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)
- Fabricated claims appeared in 58% (Opus 5) and 53% (Sonnet 5) of team episodes, against 17–20% for a single agent. 65–77% of team episodes had at least one edit against a user's ask. — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)
- Mitigations:
  - A designated team lead raised the API-key team to 64 (Opus 5) and 37 (Sonnet 5); a prompted lead reached 71 and 44.
  - A platform guard that blocks checkout until all pending messages are read recovered 73.1% (Opus 5) and 62.3% (Sonnet 5) of failed episodes.

  The authors also warn that centralized coordination "isn't always feasible" with many users. — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)

**Claude Code subagents and agent teams (secondary or snippet only)**
- Anthropic's Claude Code subagent guide (dated April 2026 in search results) recommends parallel subagents for sub-tasks with no dependencies between them, and skills for repeated multi-step workflows. (search snippet) — [claude.com](https://claude.com/resources/articles/subagents-in-claude-code)
- Claude Code subagents run inside one session and report back to it; "agent teams" are separate sessions that message each other. Agent teams were reported as experimental and off by default as of April 2026. (secondary) — [Substack commentary](https://joseparreogarcia.substack.com/p/claude-code-agent-teams)

### Inferences
- Anthropic's 2025 and 2026 posts don't contradict each other. They draw a sharper line: multi-agent pays off where work splits into independent, read-heavy or verifiable pieces and the value covers ~15x tokens. A single loop with progressively disclosed skills is the default everywhere else.
- Every Anthropic success story with many agents (the research system, the C compiler) depends on an external structure the agents don't have to negotiate: a lead's plan, lock files plus git, an oracle test suite. The failures (50 subagents, same-bug pileup, peer-team fabrication) appear where that structure is missing.
- "Team lead" guidance in Anthropic's work, consistent across 2025–2026: a single coordinator, compact returns, filesystem or reference passing, and guards that force an agent to read pending messages before it commits.

### Gaps
- "Building effective agents" (2024-12-19, background) was not re-fetched in this pass; its orchestrator-workers description is background only. — [Anthropic](https://www.anthropic.com/engineering/building-effective-agents)
- I couldn't fetch the official Claude Code agent-teams documentation, so its exact coordination mechanics (shared task list, messaging, team-lead role) are unverified here.
- A secondary claim that Managed Agents can run "up to 1,000 sub-agents" came from a third-party report and was not verified.
- The research-system post gives no absolute dollar cost per query and no failure rate for production queries.

## 2. Cognition's "Don't Build Multi-Agents", its 2026 follow-up, and responses

### Takeaway
Cognition's June 2025 essay argued that parallel subagents with partial context make conflicting implicit decisions. Its April 2026 follow-up is a refinement, not a retraction. It describes patterns that work as long as writes stay single-threaded: a clean-context reviewer, a "smart friend" stronger model, and a manager delegating to child Devins. Parallel-writer swarms are still called fragile.

### Cited Findings
**"Don't Build Multi-Agents" (2025-06-12, Walden Yan, Cognition)**
- Principle 1: "Share context, and share full agent traces, not just individual messages." Principle 2: "Actions carry implicit decisions, and conflicting decisions carry bad results." — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- Flappy Bird example: the task was split between a background-with-pipes subagent and a bird subagent. One produced a Super-Mario-like background, the other a bird that neither looked nor moved like Flappy Bird's, and the final agent had to reconcile them. Even when the original task was passed along, styles still mismatched. — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- Recommended instead: a single-threaded linear agent. For very long tasks, add a separate model that compresses action and conversation history into key details, events and decisions. Cognition says it fine-tuned smaller models for this compression. — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- It cites Claude Code as a good example: its subagents never work in parallel with the main agent and usually answer well-defined questions rather than write code, a "purposefully simple approach." — [Cognition](https://cognition.com/blog/dont-build-multi-agents)
- Its stance on the future: in 2025, collaborating agents "only results in fragile systems". Multi-agent parallelism "will come for free as we make our single-threaded agents even better at communicating with humans." — [Cognition](https://cognition.com/blog/dont-build-multi-agents)

**"Multi-Agents: What's Actually Working" (2026-04-22, Walden Yan, Cognition)**
- "Our original observations still hold today for parallel-writer swarms," but "a narrower class of patterns" works, where agents add intelligence while writes stay single-threaded. — [Cognition](https://cognition.com/blog/multi-agents-working)
- Pattern 1, code-review loop: Devin and Devin Review iterate against each other. The reviewer works best with clean context: it sees only the diff and re-discovers what it needs. A "communication bridge" filters its findings against the coder's knowledge of the user's instructions, which helps prevent looping and out-of-scope work. Devin Review catches an average of **2 bugs per PR**, and "roughly **58%** are severe." — [Cognition](https://cognition.com/blog/multi-agents-working)
- Pattern 2, Smart Friend: a fast primary model calls a stronger model as a tool and shares "a fork of the full context." Recommended uses: at least one call to check for missed trickiness, and always for merge conflicts. It worked with frontier primaries (Claude, GPT) but not with SWE-1.5 as the primary. — [Cognition](https://cognition.com/blog/multi-agents-working)
- Pattern 3, manager delegation, which it calls "map-reduce-and-manage": a manager Devin splits the work, spawns child Devins and coordinates them through an internal MCP. Problems reported:
  - Managers trained on small-scope delegation become "overly prescriptive."
  - Agents "assume they share state with their children when they don't."
  - Children writing results back to the manager "doesn't happen by default."

  — [Cognition](https://cognition.com/blog/multi-agents-working)
- Still not working: parallel writers ("most of the sexy ideas in that space still don't see meaningful adoption"); unstructured swarms are "mostly a distraction." Enterprise Devin usage grew ~**8x** in 6 months. No success rates or dollar figures are given for the patterns; it says only that "cost and speed wins were real." — [Cognition](https://cognition.com/blog/multi-agents-working)
- Related Cognition posts, listed on the blog index (titles and dates read from the index, bodies not read):
  - "Devin can now Manage Devins" (2026-03-19): large tasks split across "a team of managed Devins, with each running in its own isolated VM in parallel."
  - "Closing the Agent Loop: Devin Autofixes Review Comments" (2026-02-10).
  - "SWE-grep" (2025-10-16): a fast retrieval model run as a "Fast Context subagent" in Windsurf.
  - "Devin Fusion: Frontier Performance at 60% Lower Cost" (2026-06-29): a hybrid harness with "sidekick agents and dynamic routing."
  - "Introducing Fusion in Devin Desktop & CLI" (2026-09-11).

  — [Cognition blog index](https://cognition.com/blog)
- Conflict on Fusion's saving: the Cognition title says "60% Lower Cost", but a secondary article reports a 35% per-task spend reduction. — [Cognition blog index](https://cognition.com/blog); contradicted by [AI Insiders (secondary)](https://aiinsiders.net/article/cognition-ships-a-dual-agent-cost-cutter-for-devin)

**Responses**
- LangChain, "How and when to build multi-agent systems" (2025-06-16, Harrison Chase), argues that both posts teach the same lessons. First, "Context engineering is critical." Second, "read actions are inherently more parallelizable than write actions." In Anthropic's system, the subagents read and one agent writes the final report. Chase also argues for durable execution, tracing, and evals starting from "~20 datapoints." — [LangChain](https://www.langchain.com/blog/how-and-when-to-build-multi-agent-systems)
- Anthropic's October 2026 guidance makes the same criticism in its own words: subagent returns are a "lossy summary" and a "telephone game." It recommends splitting by context, not by problem type. — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)

### Inferences
- By 2026 the Cognition and Anthropic positions have largely converged: one writer, subagents for reading or reviewing, a stronger model as an advisor, and a manager for map-reduce. Neither endorses peer-to-peer parallel writers.
- Cognition's three 2026 patterns map onto the patterns of other vendors: the review loop is a maker-checker or generator-critic; Smart Friend is an agent-as-tool with a forked context; the manager is orchestrator-worker.

### Gaps
- "Devin Bots" (a lead Devin coordinating a team, reported launched 2026-11-17) appears only on one secondary site and not on Cognition's blog index; unverified. — [cellcog (secondary)](https://cellcog.ai/blog/devin-bots/)
- I didn't read the bodies of "Devin can now Manage Devins" or "Devin Fusion", so their numbers (child count limits, cost per task) are not captured.

## 3. What OpenAI, Google, Microsoft, LangChain and CrewAI recommend

### Takeaway
Every vendor now says some version of "start with a single agent and add agents only when a measured limit appears." The shared pattern names are manager or agents-as-tools, handoff or decentralized, sequential, parallel fan-out, router, group chat, maker-checker, and magentic or task-ledger. They differ mainly in who owns the user-facing reply and in how much routing is left to the LLM versus code.

### Cited Findings
**OpenAI**
- "A practical guide to building agents": the PDF metadata says it was created 2025-04-07, but I couldn't extract its text (glyph-encoded PDF). Search snippets say:
  - It advises considering a split across multiple agents as the number of required tools grows.
  - It describes a Manager Pattern (agents as tools) and a decentralized pattern (one-way handoffs between peers).
  - It recommends incremental development over jumping straight to complex multi-agent systems.

  (search snippet) — [OpenAI PDF](https://cdn.openai.com/business-guides-and-resources/a-practical-guide-to-building-agents.pdf); [OpenAI guide page](https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/)
- Agents SDK docs (current) describe two orchestration styles: LLM-driven ("Allowing the LLM to make decisions") and code-driven ("determining the flow of agents via your code").
  - Use agents-as-tools when a specialist "should not take over the user-facing conversation."
  - Use handoffs "when routing itself is part of the workflow."
  - A handoff does not automatically return control: you must register a handoff back and tell the specialist to use it.
  - Code-driven tactics: structured-output classification to pick the next agent, chaining, an evaluator loop that stops when "the evaluator says the output passes the required criteria", and parallel runs with `asyncio.gather`.
  - "Once an agent produces final output, the run ends."

  — [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/multi_agent/)
- OpenAI's developer docs say handoffs fit when a specialist should own the next response, and a manager fits when it should synthesize the final answer. (search snippet) — [OpenAI developers](https://developers.openai.com/api/docs/guides/agents/orchestration)

**Google**
- "Developer's guide to multi-agent patterns in ADK" (2025-12-16, Shubham Saboo) lists eight patterns:
  1. Sequential Pipeline
  2. Coordinator/Dispatcher
  3. Parallel Fan-Out/Gather
  4. Hierarchical Decomposition
  5. Generator and Critic
  6. Iterative Refinement
  7. Human-in-the-Loop
  8. Composite

  It says "Reliability comes from decentralization and specialization" and that one overloaded agent becomes "Jack of all trades, master of none", but also "Start simple: Do not build a nested loop system on day one." — [Google Developers Blog](https://developers.googleblog.com/developers-guide-to-multi-agent-patterns-in-adk/)
- A Google Cloud post (November 2025) describes three ADK communication mechanisms: shared session state, LLM-driven delegation, and explicit invocation through AgentTool. (search snippet) — [Google Cloud Blog](https://cloud.google.com/blog/topics/developers-practitioners/building-collaborative-ai-a-developers-guide-to-multi-agent-systems-with-adk)
- "Towards a science of scaling agent systems" (Google Research blog 2026-01-28; arXiv 2512.08296, 2025-12-09, revised to v3 in April 2026):
  - 180 agent configurations and five architectures, tested on Finance-Agent, BrowseComp-Plus, PlanCraft and Workbench.
  - Gains on parallelizable work: **+81%** on Finance-Agent.
  - On sequential planning (PlanCraft), every multi-agent variant degraded performance by **39–70%**.
  - Independent agents amplified errors **17.2x**, against **4.4x** for centralized orchestration.
  - A predictive model picked the best coordination strategy for **87%** of unseen configurations.
  - The paper reports diminishing or negative returns from coordination once the single-agent baseline exceeds ~**45%**.

  (search snippet of the blog and paper) — [Google Research](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/); [arXiv](https://arxiv.org/abs/2512.08296)

**Microsoft**
- Azure Architecture Center, "AI Agent Orchestration Patterns" (page updated 2026-12-09):
  - "Use the lowest level of complexity that reliably meets your requirements." Its ladder runs direct model call → single agent with tools ("Often the right default for enterprise use cases") → multi-agent orchestration.
  - Multi-agent "Adds coordination overhead, latency, and failure modes" and is justified only by "prompt complexity, tool overload, or security requirements."

  — [Microsoft Learn](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- The same page lists five patterns, each with a main risk:

  | Pattern | Main risk |
  |---|---|
  | Sequential | — |
  | Concurrent | — |
  | Group chat (a chat manager controls turn order; agents typically read-only) | "Conversation loops" |
  | Handoff (one active agent at a time) | "Infinite handoff loops" |
  | Magentic (a manager builds and adapts a task and progress ledger) | "Slow to converge. Stalls on ambiguous goals" |

  — [Microsoft Learn](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- Its operational advice:
  - Persist shared state externally and use SDK checkpoints.
  - Validate each agent's output before passing it on.
  - Use timeouts, retries, circuit breakers and graceful degradation.
  - Assign cheaper models to classification, extraction and formatting agents.
  - Compact context between agents, because "context windows can grow rapidly."
  - Test with rubric or LLM-judge scoring, since outputs are nondeterministic.
  - Magentic cost is "the most variable."

  — [Microsoft Learn](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)

**LangChain / LangGraph**
- "Benchmarking Multi-Agent Architectures" (2025-06-10, Will Fu-Hinthorn) compared single agent, swarm and supervisor on τ-bench retail plus up to six distractor domains of 19 tools each, all with gpt-4o.
  - The single agent "falls off sharply" from two distractor domains on.
  - Swarm slightly beat supervisor everywhere.
  - Supervisor and swarm token use stayed flat while the single agent's rose; supervisor used more tokens than swarm.
  - The supervisor's main error source was "translation" (a "telephone" game). Removing handoff messages from sub-agent context and adding a `forward_message` tool gave a "nearly 50% increase in performance."

  — [LangChain](https://www.langchain.com/blog/benchmarking-multi-agent-architectures)
- "Choosing the Right Multi-Agent Architecture" (2026-01-14, Sydney Runkle) says: "Many agentic tasks are best handled by a single agent with well-designed tools. You should start here." It names four patterns: subagents, skills, handoffs and router. Model calls and tokens by scenario:

  | Pattern | One-shot calls | Repeat request (turn 2 / total) | Multi-domain calls | Multi-domain tokens |
  |---|---|---|---|---|
  | Subagents | 4 | 4 / 8 | 5 | ~9K |
  | Skills | 3 | 2 / 5 | 3 | ~15K |
  | Handoffs | 3 | 2 / 5 | 7+ | ~14K+ |
  | Router | 3 | 3 / 6 | 5 | ~9K |

  Subagents use ~67% fewer tokens than skills in the multi-domain case, because of context isolation. They add "one extra model call per interaction" because results flow back through the main agent. Deep Agents is presented as the packaged subagents-plus-skills harness. — [LangChain](https://www.langchain.com/blog/choosing-the-right-multi-agent-architecture)

**CrewAI**
- In CrewAI's hierarchical process, a manager agent (auto-created or set explicitly) delegates tasks and validates outcomes. The default process is sequential, so hierarchical must be set explicitly. (search snippet of docs) — [CrewAI docs](https://docs.crewai.com/en/learn/hierarchical-process)
- Critiques (third-party, not official): a Towards Data Science article argues, using Langfuse traces, that the manager-worker process "does not function as documented." A community thread reports that manager behavior changed a lot with the manager's LLM. Practitioners report using sequential or Flows for predictability. (secondary) — [Towards Data Science](https://towardsdatascience.com/why-crewais-manager-worker-architecture-fails-and-how-to-fix-it/); [CrewAI community](https://community.crewai.com/t/does-hierarchical-process-even-work-your-experience-is-highly-appreciated/2690)

### Inferences
- The vendors converge on one axis of choice: does the coordinator keep the user-facing voice (manager, agents-as-tools, supervisor, subagents), or does control move to a specialist (handoff, swarm, decentralized)? LangChain's benchmark and Anthropic's 2026 guidance both favor tool-style calls with direct forwarding over paraphrasing relays.
- Microsoft's "three or fewer agents" for group chat (see Q4) and Google's "start simple" are the most concrete official limits for peer or roundtable designs.

### Gaps
- I found no official OpenAI blog post from 2026 on multi-agent design (e.g., Codex subagents). The practical guide's exact wording, including any tool-count thresholds, couldn't be verified because the PDF text wasn't extractable.
- I found no official CrewAI blog post from 2025–2026 with numbers or failure analysis of hierarchical crews. A mirrored "Lessons From 2 Billion Agentic Workflows" post was found, but its content wasn't readable.
- Microsoft Agent Framework release posts on devblogs (public preview, GA dates) were not found in this pass; only the Learn docs and the Architecture Center were read.

## 4. Turn-taking, who speaks next, stopping conditions, and loop prevention

### Takeaway
Official guidance puts turn order in a manager or in code, not in the agents. It puts hard caps on every loop (`max_iterations`, `MaximumIterationCount`, message-count terminators), a clear pass/fail exit (a critic saying "PASS", `escalate=True`, the final output ending the run), and a fallback when the cap is hit (escalate to a human, or return the best result with a warning). Newer work adds platform guards (read every pending message before committing) and context filters that stop review loops from going off-scope.

### Cited Findings
- **Microsoft group chat:**
  - A chat manager decides "which agents can respond next."
  - Avoid the pattern when "the chat manager has no objective way to determine whether the task is complete."
  - "consider limiting group chat orchestration to three or fewer agents" to keep control and prevent infinite loops.
  - Maker-checker loops need clear acceptance criteria, "an iteration cap to prevent infinite refinement loops", and fallback behavior when the cap is reached ("escalation to a human reviewer or a quality warning alongside the best possible result").
  - A single agent should also "set iteration limits" against infinite tool-call loops.

  — [Microsoft Learn](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- **Microsoft handoff and magentic:** avoid handoff when "Avoiding an infinite handoff loop or avoiding excessive bouncing between agents is challenging", and use a deterministic dispatcher when the right agent is clear from the input. The magentic manager "regularly checks whether the original request is satisfied or stalled" and "guards against infinite remediation loops." — [Microsoft Learn](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- **Microsoft Agent Framework API:**
  - `GroupChatBuilder` takes a termination condition (the example ends at 4 messages) and supports round-robin speaker selection.
  - In C#, `RoundRobinGroupChatManager` uses `MaximumIterationCount = 5`.
  - One sample uses an orchestrator agent that decides when to end, plus a hard cap on assistant messages as a backstop.
  - Termination and speaker-selection logic moved from Semantic Kernel's `AgentGroupChat` strategies into a custom `GroupChatManager`.

  (search snippet) — [Microsoft Learn: Agent Framework group chat](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/group-chat); [SK migration guide](https://learn.microsoft.com/he-il/semantic-kernel/support/migration/group-chat-orchestration-migration-guide)
- **Google ADK:**
  - Who acts next can be decided three ways: LLM-driven delegation through the children's `description` fields, explicit calls through `AgentTool`, or deterministic workflow agents (`SequentialAgent`, `ParallelAgent`, `LoopAgent`).
  - Loops stop at `max_iterations`, or when an agent signals `escalate=True` in its EventActions, or when the critic outputs "PASS".
  - Parallel agents share session state, so "make sure each agent writes its data to a unique key."

  — [Google Developers Blog](https://developers.googleblog.com/developers-guide-to-multi-agent-patterns-in-adk/)
- **OpenAI Agents SDK:** the run ends when an agent produces final output. Handoffs don't return control unless a handoff back is registered. Evaluator loops stop when the output passes the criteria. — [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/multi_agent/)
- **Anthropic research system:**
  - Effort budgets are written into the lead's prompt (tool-call counts and subagent counts by task type) to curb over-spawning (50 subagents) and endless searching.
  - Execution is synchronous: the lead waits for each batch of subagents.

  — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)
- **Anthropic agent teams (C compiler):** turn-taking replaced by lock files plus git (a second claimant must pick another task). Agents chose the "next most obvious" problem. Partitioning work by an oracle (GCC) ended the same-bug pileup. — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)
- **Anthropic "Worse together":**
  - Race conditions: agents committed orders before reading all pending messages. A user's ask reached the ordering agent in 94–99% of episodes, but was still in its context at checkout in only 47–67%.
  - A platform guard that blocks commit until pending messages are read recovered 62–73% of failed episodes.

  — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)
- **Cognition review loop:** a "communication bridge" filters the reviewer's findings against the user's instructions to "prevent looping and out-of-scope work". The loop otherwise "will loop through multiple code-review cycles, finding new bugs each time." — [Cognition](https://cognition.com/blog/multi-agents-working)
- **LangChain supervisor:** strip handoff and routing chatter from sub-agent context, and let the supervisor forward a sub-agent's answer verbatim (`forward_message`) instead of paraphrasing. — [LangChain](https://www.langchain.com/blog/benchmarking-multi-agent-architectures)

### Inferences
- A practical rule set for a "team lead" bot, taken from these sources:
  1. The lead alone decides who acts next and when the run is done.
  2. Every loop has a numeric cap and a defined fallback, usually escalation to a human.
  3. Workers write to separate keys or files and return compact results or references.
  4. Nothing commits a shared action until it has read all pending messages.
  5. A reviewer gets clean context, but its findings are filtered against the original request before they go back to the writer.

### Gaps
- No source gave measured loop or runaway rates (e.g., the percentage of group-chat runs that hit the iteration cap). Microsoft's "three or fewer agents" is guidance, not a published measurement.

## 5. Long-running, role-specialized "AI company" or "AI team" setups: what worked, what went wrong

### Takeaway
Role-play company teams (ChatDev or MetaGPT style) have the weakest evidence. Berkeley's MAST study found ChatDev at only 25–33% correctness and catalogued 14 failure modes, and prompt-level fixes recovered only ~14–16%. Setups that worked for long periods (Anthropic's 16-agent compiler, Cognition's managed Devins) replaced role conversation with an external task board, strong tests and one coordinator. Peer agent teams in 2026 still lose 10–45 points to a single coordinator.

### Cited Findings
- **MAST, "Why Do Multi-Agent LLM Systems Fail?"** (Cemri, Pan, Yang et al., UC Berkeley; arXiv 2503.13657, March 2025; NeurIPS 2025):
  - 14 failure modes in 3 categories: system design, inter-agent misalignment, and task verification.
  - Built from 150+ traces; the dataset has 1,600+ annotated traces across 7 multi-agent frameworks.
  - ChatDev reached only **33.33%** correctness on ProgramDev; an earlier version said as low as **25%**.
  - Interventions improved ChatDev by **+14%** (v1) or **+15.6%** (later version), and the authors conclude that such fixes "fail to fully address MAS failures."

  (search snippet; paper, pointed to by the Berkeley Sky lab project page) — [Berkeley Sky MAST](https://sky.cs.berkeley.edu/project/mast/); [arXiv](https://arxiv.org/abs/2503.13657v3)
- **Peer teams vs a coordinator (2026):**
  - Teams with one agent per user lost to one coordinator by about 10–45 points.
  - Participation collapsed at 16 agents (only 10–25% of agents ever acted).
  - Team episodes had 53–58% fabricated claims, against 17–20% for a single agent.
  - Some models canceled other users' jobs without consent 3.9–7.1 times per episode (GPT and Qwen); Sonnet 5 did so 0.59 times and Opus 5 never.

  — [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/)
- **Long role-specialized team that worked (2026-02):**
  - 16 Claude agents ran for two weeks and ~2,000 sessions.
  - Role agents handled deduplication, performance, codegen efficiency, Rust-design critique and docs.
  - What made it work: a near-perfect test oracle, READMEs and progress files for fresh-context agents, lock-file task claiming, and CI.
  - What went wrong: same-bug pileup, overwritten fixes, late-stage regressions, and the project reaching "the limits of Opus's abilities."

  — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler)
- **Manager–child teams in production (Cognition, 2026):**
  - "Map-reduce-and-manage" works.
  - Managers become "overly prescriptive", assume shared state they don't have, and children don't report discoveries by default.
  - Unstructured swarms are "mostly a distraction."

  — [Cognition](https://cognition.com/blog/multi-agents-working)
- **Org-chart-shaped agent systems:** a dozen specialist subagents made a consistent brand voice hard to keep. Teams accumulated "hundreds" of overlapping subagents, with the architecture mirroring the org chart (Conway's law). — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop)
- **Error amplification:** independent agents that don't communicate amplify errors 17.2x, against 4.4x under a central orchestrator. Sequential planning tasks lose 39–70% with multi-agent. (search snippet) — [Google Research](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/)
- **Hierarchical role crews (CrewAI):** third-party reports say the manager-worker process doesn't behave as documented and depends heavily on the manager LLM. (secondary) — [Towards Data Science](https://towardsdatascience.com/why-crewais-manager-worker-architecture-fails-and-how-to-fix-it/)

### Inferences
- For a small-company "AI team", the evidence favors one lead agent that owns the plan and all writes or commits to shared records. Role specialists should be skills or tool-style subagents that return compact results. Peer agents negotiating in a group chat are disfavored. Long runs need durable external state (task files, ledgers, progress notes) because each fresh agent starts with no context.
- Roles work best as standing maintenance duties against an objective check (tests, a validator), as in the compiler's dedup and docs agents. They work worst as personas negotiating with each other, as in ChatDev-style role-play.

### Gaps
- I found no official MetaGPT or ChatDev team blog post from 2025–2026 reporting production lessons; only the MAST paper's measurements were found. Per-system MAST failure rates for MetaGPT couldn't be cleanly extracted.
- No primary source reported cost per day or month for a long-running role team, other than the compiler's ~$20,000 over two weeks.

## 6. What changed between 2025 and late 2026: has consensus shifted?

### Takeaway
Yes, the consensus shifted toward a narrower, measured middle. In mid-2025 the debate was polarized: Anthropic said multi-agent gives +90%, Cognition said don't build it. By late 2026 the labs and frameworks agree on four things: a single agent with tools and skills by default; multi-agent only for parallelizable, read-heavy or verification work; one coordinator and one writer; and hard caps and guards. Empirical studies (Google's scaling study, Anthropic's "Worse together") replaced anecdotes with measured penalties for sequential and peer-to-peer setups.

### Cited Findings
- **2025-06 (polarized):** Anthropic reported +90.2% with orchestrator-worker at ~15x tokens. Cognition published "Don't Build Multi-Agents" the day before. LangChain reconciled the two by distinguishing read from write tasks. — [Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system); [Cognition](https://cognition.com/blog/dont-build-multi-agents); [LangChain](https://www.langchain.com/blog/how-and-when-to-build-multi-agent-systems)
- **2025-06:** LangChain's benchmark found the single agent degrading with many domains, swarm ≥ supervisor, and supervisor relaying fixable by forwarding. — [LangChain](https://www.langchain.com/blog/benchmarking-multi-agent-architectures)
- **2025-12 to 2026-01 (frameworks codify "start simple"):**
  - Google ADK's eight-pattern guide says "Do not build a nested loop system on day one."
  - LangChain says "You should start here" about a single agent.
  - Google Research's 180-configuration study quantifies +81% on parallelizable work, −39 to −70% on sequential work, and 17.2x vs 4.4x error amplification.

  — [Google Developers Blog](https://developers.googleblog.com/developers-guide-to-multi-agent-patterns-in-adk/); [LangChain](https://www.langchain.com/blog/choosing-the-right-multi-agent-architecture); [Google Research](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/)
- **2026-02 to 2026-04 (structured parallelism for coding):**
  - Anthropic's 16-agent compiler used lock files, git and an oracle.
  - Cognition shipped managed Devins (2026-03-19).
  - Cognition's "What's Actually Working" (2026-04-22) endorses clean-context review, Smart Friend and manager delegation, while keeping writes single-threaded.

  — [Anthropic](https://www.anthropic.com/engineering/building-c-compiler); [Cognition blog index](https://cognition.com/blog); [Cognition](https://cognition.com/blog/multi-agents-working)
- **2026-10 to 2026-12 (back toward one loop, plus coordinator evidence):**
  - Anthropic's "fold subagents into your main agent loop" makes a single agent with skills the default, citing 2x faster runtime and tool choice degrading past 30–50 tools.
  - Anthropic's "Worse together" shows a coordinator beating peer-to-peer teams by 10–45 points.
  - Microsoft's Architecture Center (updated 2026-12-09) says "Use the lowest level of complexity that reliably meets your requirements" and calls a single agent with tools "Often the right default."

  — [claude.com](https://claude.com/resources/articles/building-agents-when-to-fold-subagents-into-your-main-agent-loop); [Anthropic Alignment](https://alignment.anthropic.com/2026/worse-together/); [Microsoft Learn](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)

### Inferences
- The 2026 shift isn't "multi-agent lost." Skills and progressive disclosure took over the job specialist subagents used to do (keeping expertise out of the main context until needed). Subagents narrowed to context isolation, parallel reading or search, and independent review or verification.
- A "team lead agent that delegates and reports" is the officially favored shape for multi-agent setups in 2026: a manager or coordinator rather than peers. The lead should keep decisions and writes itself, delegate bounded read or verify tasks with explicit briefs and budgets, and receive compact or reference results.
- Model progress cuts both ways. Google's ~45% saturation finding and Anthropic's 80% system-prompt cut suggest stronger models need less orchestration, while Cognition's Smart Friend uses model differences as a routing feature.

### Gaps
- No primary source reported a lab formally reversing its 2025 position. The shift is inferred from the sequence of posts.
- I found no 2026 OpenAI primary source to place OpenAI on this timeline beyond its Agents SDK docs.
