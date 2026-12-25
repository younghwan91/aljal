# AI team phases 2 and 3: staff who work with each other — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. One task is one PR into `develop`.

**Goal:** In Discord team mode, staff work with each other: a lead hands work to a member and gets the result back, asks another team's lead, holds a discussion with other leads (with members who hold the context), keeps a project record and reports to the person. Three things that fail today must work on Haiku 5.5: "have Nora do it", "ask Casey in Marketing", and "@Jordan @Casey discuss and give me the conclusion".

**Architecture:** No new transport. Collaboration is rows in the bot's state db next to the turn queue: a **hand-off** is one piece of work one staff member owes another, a **discussion** is a fixed speaking order. Model tools only write those rows. One idempotent function, `Collab.settle()`, run after every turn ends and at start, turns rows into queued turns and returns results, so a restart needs no second code path. Every turn carries a **job** (the conversation where the person asked); caps and project budgets count per job, across threads. Discord only shows what happened. Facts that must not depend on a small model (who was asked, what came back, what the conclusion was, whether a cap was hit) are written by code.

**Done when:** all eleven PRs (S1–S5, then Tasks 1–6) are merged into `develop` with checks green; the three phrases above pass as `bot.bench.team_eval --mode team` cases run by hand with `ALJALTTAK_ONLY_MODEL=claude-haiku-5-5`, with results and cost in `docs/ledger.md`; and the spec's completion criterion 1 test (`bot/tests/test_team_collab_e2e.py`) passes in CI.

**Spec:** `docs/superpowers/specs/2026-12-21-ai-company-design.md` phases 2 and 3 (§2.1, §4, §5, §6, §8, §11, §12, completion criterion 1). Built on `2026-12-21-ai-team-phase1.md`. Where this plan departs from the spec, see "Calls made".

**Guardrails:** `docs/superpowers/specs/2026-12-23-team-guardrails-design.md` (G1–G8, with the threats and what stays open). S1–S5 and the guardrail parts of each task below are its implementation; a PR that changes one changes the other.

## Global Constraints

- Limits, all enforced in code: depth 1 (no `ask_team` or `discuss` while working on a request or in a discussion); 30 staff-made turns per job without a person; team day budget and job budget checked before each turn; same tool with the same input 3 times ends the turn; 3 failed tool calls in a row; one running turn per member, 2 per team; discussion: 3 rounds, 4 leads, 3 members, 12 speaking turns plus 1 closing turn; $1 per turn and `[company] budget_usd_per_day` (default $10) across teams (S5).
- One history has web tools or company records, never both (Task 1). Chosen per hand-off, not per role.
- Money and people records (approval, expense, onboarding, offboarding) come only from a turn made directly by a person's message; a staff-made turn may only make an approval `draft` (S4). The outside-text mark labels cards and blocks nothing new.
- A staff turn's requester is inherited from its parent by code; no tool takes it.
- A client tool a turn kind may not use is refused in `call_tool`; tool definitions differ by turn kind only in leaving out the web server tools.
- Only a person's button sets `reviewed_by`, `decided_by` or a final status. `[[team]]` absent: nothing changes. No new dependencies.
- Kept from today's code: what a member heard from colleagues in a thread (`staff_memory.said`/`unheard`) and web taint following those lines; other teams' notes hidden (`deny_for`); uploads and web pages untrusted (`textguard.py`, tool guards); side effects and interrupted turns (`turn_records`, `recover`); API failure messages (`llm.py`); `놓친 거` listing staff turns; commands said to the bot in staff threads stay with code (`router.code_command`).
- Small model: tool arguments are flat strings and enums (arrays only for lists of handles or options); every enum lists only what exists now; every refusal says what to call instead; a tool that queues work says the result is **not** available yet and to end the turn.
- Every new tool is a write: not in `SIDE_EFFECT_FREE`, so `mark_side_effect` runs before it.
- Text that leaves a team (request, answer, discussion speech, conclusion, project lines) has verbatim team-note lines removed. Staff text relayed to another member is quoted line by line, so it cannot look like a `[@x · 사람]` line.
- AGENTS.md is in every staff prompt: each task updates its "Team mode" paragraph to what is true after that PR. Schema changes ship with template, examples and tests (AGENTS.md).
- Checks per PR: `ruff check .`, `python3 scripts/validate.py`, `python3 -m unittest discover -s tests`, `python3 -m unittest discover -s bot/tests -t .`, `python -m bot.bench.perf`.

---

## Standalone security PRs (before Task 1)

Each is one PR into `develop`, in this order. They close what is open today or would open the first time a member runs.

### S1: nothing leaves through link previews or tool-result URLs (G1)

**Files:** `bot/discord_adapter.py`, `bot/staff.py`, `bot/tests/test_discord.py`, `bot/tests/test_staff.py`

- Text sends pass `suppress_embeds=True`: `_send_now` (not cards) and the webhook send in `_post_as_now`. Edits keep the flag (`PartialMessage.edit` has no argument for it; not verified against live Discord).
- The `web_fetch` definition sets `url_sources.client_tool_results` to `none` (from the tool's documentation; not verified with a live call).
- Tests: `test_model_text_is_sent_without_link_previews`, `test_web_fetch_takes_no_url_from_tool_results`.

### S2: team notes stay out of ordinary chat (G7)

**Files:** `bot/agent.py`, `bot/tests/test_team_notes.py`, `AGENTS.md`

- Ordinary and routine runs (`AgentRunner._run`) deny `records/teams/` to `read_file`, `grep` and `glob`. `노트 목록` is unchanged.
- Test: `test_ordinary_runs_cannot_read_team_notes`.

### S3: a refused answer is dropped, and the admin learns the key is rejected (G8)

**Files:** `bot/agent.py` (`loop`), `bot/llm.py`, `bot/main.py`, `bot/tests/test_agent_loop.py`, `bot/tests/test_api_failures.py`

- `stop_reason="refusal"`: the partial answer is not shown, stored or heard; only the reason is said.
- An auth, billing, permission or spend-limit rejection sends the admin one DM a day. A 400 of a single request does not.
- Tests: `test_a_refused_answer_is_neither_shown_nor_kept`, `test_the_admin_is_told_once_a_day_when_the_key_is_rejected`.

### S4: what a staff turn may write (G2, G3)

**Files:** `bot/agent.py`, `bot/cards.py`, `policy.yaml`, `AGENTS.md`, `bot/tests/test_tool_guards.py`

- `source="staff"`: no create or update of expense, onboarding or offboarding. Approval only as `draft`: create defaults to `draft` (today `requested`), an update keeps a draft a draft, a `requested` one cannot be touched.
- Every team turn: a new approval's `owner` is `turn.requester`, and only that owner's `source="person"` turn can set `requested`. An expense's `owner` is never overwritten. `requested_by` is set to `turn.requester` on `source="staff"` turns only.
- A record made after web use, or after reading `attachments/` or `drafts/`, gets the body line `바깥 자료를 읽고 만든 초안`, and its card shows it. Nothing is refused for it.
- Tests (each names the turn's source): `test_a_staff_turn_writes_no_expense_or_people_records`, `test_a_staff_turn_makes_an_approval_only_as_a_draft`, `test_the_owners_turn_raises_the_draft`, `test_an_approval_is_always_in_the_requesters_name`, `test_requested_by_is_the_requester_on_a_staff_turn`, `test_an_outside_draft_is_labelled_not_refused`.

### S5: turn merging, speaker lines, record status, cost caps (G3, G4, G5)

**Files:** `bot/dispatcher.py`, `bot/staff_memory.py`, `bot/team_flow.py`, `bot/agent.py` (`loop`), `scripts/org.py`, `aljal.toml`, `bot/tests/test_dispatcher.py`, `bot/tests/test_staff_memory.py`, `bot/tests/test_staff_runner.py`, `bot/tests/test_team_mode.py`

- `claim` merges queued turns only when staff, conversation, source and requester match.
- A pause is judged by the turn's `source` alone, not by who spoke its inputs. `test_a_person_message_merged_into_a_staff_turn_runs_despite_a_pause` changes: the person's message is its own turn and runs.
- `tag()` prefixes every line after the first with `> `.
- `TeamDesk.post`, the one place staff text is posted, appends the current status to every record id in the text (`없는 기록` when there is none). It is the only status rule: conclusions and reports go through it.
- A turn past $1 ends (`agent.loop`, counting calls without tools too). `_over_budget` also checks `[company] budget_usd_per_day`.
- Tests: `test_turns_of_different_people_or_sources_are_not_merged`, `test_a_later_line_cannot_look_like_a_speaker`, `test_every_record_id_a_staff_member_posts_carries_its_status`, `test_a_turn_stops_at_its_cost_limit`, `test_the_company_day_budget_stops_every_team`, `test_a_dm_never_makes_a_staff_turn`.

---

## Task 1: `assign`, results, `forward`, a person naming a member

After this PR "have Nora do it" works inside a team: the lead hands the work over, Nora answers in the team's thread, the lead gets the result and tells the person.

**Files**
- Create: `bot/collab.py` (hand-offs, work threads, `settle`), `bot/collab_tools.py`, `bot/tests/test_collab_assign.py`
- Modify: `bot/dispatcher.py`, `bot/staff_runner.py`, `bot/team_flow.py`, `bot/staff.py`, `bot/agent.py` (`RunContext`, `call_tool`), `bot/main.py` (`_team_mode` wiring), `bot/catchup.py`, `scripts/org.py` (warning), `schemas/role.schema.json`, `roles/lead/role.toml`, `roles/lead/role.md`, `policy.yaml` (`staff-collab`), `AGENTS.md`, `bot/bench/team_eval.py`, `bot/bench/team_cases.json`

**Interfaces**

Turn queue (columns added with `ALTER TABLE`, as `team_memory.Proposals` does):

```python
Turn: job: str = ""      # root conversation; "" means `conversation` (also for old rows)
      kind: str = "ask"  # ask | assign | result | request | discuss
      memory: str = ""   # history key (StaffTurns, pins, web reads); "" means `conversation`; "web:<job>" = web turn
      ref: str = ""      # the hand-off or discussion this turn works on
Said: web: bool = False

TurnQueue.job_of(conversation: str) -> str
TurnQueue.spent_in(job) / count_staff_turn(job) / pause(job, reason) / paused(job) / person_said(job)
Dispatcher.settle: Callable[[], None]   # called after a turn closes (before it leaves `_running`, so
                                        # wait_idle sees the follow-up) and in start() after recover()
```

`claim` merges queued turns only when staff, conversation, memory, kind, source and requester all match and the kind is `ask` or `result`. An `ask` never merges with a `result`.

State:

```
handoffs(id INTEGER PK, job, kind, from_turn, from_staff, to_staff, back, task, deliver, materials, bounds,
         browse INTEGER, web INTEGER, state, turn, outcome, answer, outputs)
                 -- kind assign; browse: run as a web turn; web: outside-text mark; state new|running|done|delivered
job_threads(job, team, channel, thread, PRIMARY KEY(job, team))
job_words(id INTEGER PK, job, staff, line, given)              -- a person's words for a member, verbatim
```

```python
class Collab(StateDB):
    def hand_off(self, turn: Turn, to: Staff, *, kind: str = "assign", task: str, deliver: str,
                 materials: str = "", bounds: str = "", browse: bool = False, web: bool = False) -> int
    def answered(self, turn: Turn, text: str, outputs: list[str], web: bool) -> None
    def settle(self) -> None
    def made_by(self, turn_id: str) -> list[Handoff]
    def keep_words(self, job: str, staff: str, line: str) -> None
    def latest_answer(self, job: str, staff: str) -> Handoff | None
    def lead_of(self, conversation: str) -> str | None
    def thread_of(self, job: str, team: str) -> tuple[str, str | None] | None
    def set_thread(self, job: str, team: str, channel: str, thread: str | None) -> None

TeamDesk.work_thread(job: str, team: Team) -> tuple[str, str | None]
    # the job's own thread when it is in that team's channel, else a root line in the team channel with a thread
    # on it (no Create Public Threads: the channel itself, conversation "job:<job>:<team>")
tool_defs_for(member: Staff, org: Org) -> list[dict]     # assign/forward only when the team has members
RunContext.collab: CollabTools | None
```

`settle()` (one lock; turn ids are deterministic so running it twice adds nothing):
1. `new` hand-off whose `from_turn` is terminal and job not paused → submit turn `H<id>` (`kind="assign"`, `source="staff"`, the work thread), reset the member's failure count, state `running`. Ungiven `job_words` go first as `kind="person"` inputs; the turn is still `source="staff"`, and pause and permissions follow that. `job`, `requester` and `requester_user` come from `from_turn` (the requester must still be an owner).
2. `running` hand-off whose turn (or the turn it was merged into) is terminal → `done`, with `outcome` = the turn status. A turn that never answered gets a code-written answer saying why (failed, over budget, capped, interrupted).
3. All of one lead's hand-offs made for one requester in a job and `back` conversation are `done` → one turn `X<highest id of that group>` for that lead (`kind="result"`), one quoted input per hand-off, state `delivered`. Two people's hand-offs never share a result turn. Paused job: stays `done`. A result turn refused by a cap or budget puts its hand-offs back to `done` and pauses the job, so it is not resubmitted until a person writes.
4. A lead's `ask` turn ended `done` with ungiven words for a member of its team and no hand-off to them → code makes the hand-off itself (task = the person's words, `web=아니오`) and posts the announcement.

A member's result is built by code, not by a tool: 한 일 = its final reply, 산출물 = records and drafts the turn made (`turn_records`, `ctx.drafts`) or `없음`, plus the turn status. The input to the member says: task, result format, materials, bounds, and that the answer goes to the lead — do not ask the person; write what is missing.

Tools (lead only):

```
assign(member: enum[own team's non-lead handles], task: str, deliver: str, web: enum[예, 아니오], materials?: str, bounds?: str)
forward(member: enum[same])   # posts that member's latest answer of this job here, word for word, under their name
```

`assign` posts the announcement in the work thread under the lead's name and returns: queued, starts after your turn, you do not have the result, end with one short line. Refusals: member of another team (name the team; say to have the person call that lead — Task 2 changes this to `ask_team`); a team turned off; an open hand-off to that member in this job (wait for it); two earlier hand-offs to them in this job that did not finish (do it yourself or tell the person); `web=예` for a member whose role lists no web tool (assign with `web=아니오`, or another member).

Web and records are separated per history (G1):
- `web=예` makes a web turn: history key `web:<job>`, new, so no earlier history comes with it. It gets the assignment and the person's kept words for that member, nothing else: no team memory or notes, no heard lines, no pinned original request, no project block.
- In a web turn `call_tool` refuses every client tool except `write_draft` and `team_note`, so the record tools and any tool added later are refused.
- Every other turn's definitions leave out `web_search` and `web_fetch` (server tools, `call_tool` never sees them), a lead given them by `[[team]] tools` included. No allowlist in `org.py`; no role loses a tool.
- A web turn's `web_fetch` has `url_sources.user_input = all` only when every URL in every user message of the request (history included) appears in a person's message of this job, else `none`.
- Code appends the turn's search queries to the member's reply.

Routing and prompts:
- `claims`/`take`: `@member` from an owner goes to that member's lead (the first named lead wins if one is named), and the words are kept with `keep_words`. `LEADS_ONLY` goes away. A member of a team that is off gets one notice saying so (`Org.off_staff` keeps names, handles and teams of staff whose team is off).
- `_target` asks `collab.lead_of` before `queue.owner_of`, so a person writing in a work thread reaches the lead.
- A person's turn gets `job = queue.job_of(conversation) or conversation`.
- Team info lists other teams with their lead, and turned-off teams with names. `STAFF_RULES` and `roles/lead/role.md`: asking someone means calling a tool; if you did not call it, do not say you asked (the "지금은 팀원을 부르거나 일을 넘길 수 없다" line goes).
- After a lead's reply, code appends one line: who this turn handed work to; or, when the reply names a colleague and nothing was handed over, that nothing was handed over.
- Member replies in hand-off turns are stored with `said(..., heard=<lead>)` so the lead does not read them twice.
- Three failed tool calls in a row end a hand-off turn and it goes back to the lead as failed; unlike today, the job is not paused. A lead's own three still pause it and tell the person.
- Web taint: a hand-off made by a turn with `web_read` has `web=1`; any input with `web` marks the reader's conversation. The mark labels cards (S4) and keeps today's note cards and the `agree` rule; it blocks nothing else.
- `org.check` warns when a team has members and its lead role lists no `assign` (an older copy of `roles/`).
- `놓친 거`: a result turn is listed as the lead collecting results, not with the member's text as the request.
- `team_eval`: mode `team`; a case may set `teams_on: [...]` and `expect.staff: [...]` (handles that must have a `done` turn). Case `collab-assign`.

**Tests** (`test_collab_assign.py`)
- `test_assign_runs_the_member_and_returns_the_result_to_the_lead` — order of turns, the member's thread, the lead's result input holds the reply and the record ids.
- `test_the_member_turn_starts_after_the_lead_turn_ends`
- `test_results_of_two_members_arrive_as_one_lead_turn`
- `test_assign_result_says_the_answer_is_not_available_yet`
- `test_a_reply_naming_a_colleague_without_a_hand_off_says_nothing_was_handed_over` and `..._with_a_hand_off_lists_it`
- `test_a_persons_words_reach_the_member_verbatim` — the member's input equals the message, whatever the lead wrote in `task`.
- `test_a_named_member_is_assigned_by_code_when_the_lead_does_not`
- `test_members_have_no_assign_tool` (depth) and `test_assign_refuses_another_teams_member_and_names_the_team`
- `test_a_second_assign_to_a_busy_member_is_refused`; `test_two_unfinished_hand_offs_stop_a_third`
- `test_thirty_staff_turns_per_job_across_both_threads` — a lead and member that keep re-assigning stop at 30, one notice.
- `test_the_job_budget_counts_member_turns_in_the_team_thread`
- `test_a_refused_result_turn_is_not_resubmitted`
- `test_an_api_failure_in_a_member_turn_reaches_the_lead_once` — no third turn.
- `test_a_members_three_failures_go_to_the_lead_without_pausing_the_job`
- `test_restart_after_assign_runs_the_member_once` — the lead turn cut off after the tool ran is `interrupted`; the hand-off still runs, once.
- `test_restart_between_member_answer_and_lead_delivers_once`; `test_settle_twice_adds_no_turns`
- `test_a_member_answer_cannot_forge_a_person_line`
- `test_web_read_follows_a_hand_off_both_ways`
- `test_forward_posts_the_answer_word_for_word`
- `test_a_web_turn_has_no_records_and_a_records_turn_no_web`; `test_a_web_turn_starts_with_no_earlier_history`
- `test_a_url_the_lead_wrote_cannot_be_fetched` — a staff-written URL in `assign` gives `user_input: none`; only the person's URLs give `all`.
- `test_a_persons_words_do_not_carry_a_hand_off_past_a_pause` (`source="staff"`)
- `test_results_for_two_people_arrive_as_two_turns`
- `test_a_person_in_the_work_thread_reaches_the_lead`; `test_a_command_to_the_bot_in_a_work_thread_stays_with_code`

**Deferred:** other teams (Task 2); project record and board (Task 4); per-turn budget argument.

---

## Task 2: `ask_team` — one team asks another

After this PR "ask Casey in Marketing" works, and "have Nora do it" works when Nora is on another team.

**Files**
- Modify: `bot/collab.py`, `bot/collab_tools.py`, `bot/team_flow.py`, `bot/staff_runner.py`, `scripts/org.py`, `schemas/role.schema.json` (`decline_request` in `x-lead-only`), `roles/lead/role.toml`, `roles/lead/role.md`, `policy.yaml` (new `leads-coordination`), `AGENTS.md`, `bot/bench/team_cases.json`
- Create: `bot/tests/test_collab_requests.py`

**Interfaces**

```
ask_team(team: enum[other active teams], kind: enum[요청, 알림, 결정 필요], outcome: str, request: str, due?: str)
decline_request(kind: enum[거절, 입력 필요], reason: str)   # only while working on a request
Collab.request_of(turn: Turn) -> Handoff | None            # the request this turn works under, result turns included
Collab.scrub(team: str, text: str) -> str                  # verbatim team-note lines removed
```

A request is a hand-off with `kind="request"` to the other team's lead; `outcome` holds 접수 (new), 진행 (running), 완료, 거절, 입력 필요.
- `요청`: the asker's name posts "A → B" with kind and wanted outcome in the leads channel, with a thread (the request thread). The receiving lead's turn (`kind="request"`, `ref` = the request) runs in its team's work thread; its input carries the request and the person's original message, quoted. It may `assign`; results come back with the same `ref`.
- The request closes when no turn with its `ref` is queued or running and no hand-off made by such a turn is open. The answer is the receiving lead's last reply: posted in the request thread and delivered to the asking lead like any result, after `scrub`.
- `알림`: posted, no turn. `결정 필요`: no turn to the other lead; a post in the leads channel mentions the asking team's sponsor with both teams' names and the question.
- Refusals: a team that is off (name the setting); your own team (use `assign`); under a request (depth 1: answer with what you have, or `decline_request`); a team that declined or needs input in this job (do not ask again: tell the person).
- `assign` to another team's handle now says to call `ask_team` with that team's name.
- A person message naming two or more leads: the first one's turn gets a note naming the others and their teams, and code posts under each other lead `주관: {name}({team}). {other team} 몫은 요청이 오면 맡습니다`.
- Request turns and their cost count in the receiving team and in the job.
- A request turn is `source="staff"` under the asker's `requester` (S4 applies: it can draft an approval, not request it).

**Tests** (`test_collab_requests.py`)
- `test_ask_team_runs_the_other_lead_and_returns_the_answer`
- `test_the_receiving_lead_assigns_and_the_request_closes_after_its_members` — one answer, after the member's result.
- `test_no_ask_team_while_working_on_a_request` (depth, also from its result turn)
- `test_a_declined_request_is_not_asked_again`
- `test_fyi_and_needs_decision_start_no_turn`
- `test_an_off_team_is_refused_with_the_reason`
- `test_the_other_team_never_sees_notes_through_a_request_or_answer` — neither lead's prompt, inputs, search or tool results hold the other team's note or role.md text, also when a reply quotes a note line.
- `test_co_named_leads_leave_one_line_each`
- `test_request_turns_count_in_the_receiving_teams_budget`
- `test_a_request_runs_under_the_person_who_asked`
- `test_restart_with_an_open_request_closes_it_once`

**Deferred:** request lines on a project board (Task 4); the sponsor's answer as a button (the sponsor replies in the thread).

---

## Task 3: `discuss`, `bring`, `conclude`

After this PR "@Jordan @Casey discuss and give me the conclusion" works: both speak, and the conclusion comes back to the person's thread.

**Files**
- Create: `bot/discussion.py`, `bot/tests/test_collab_discuss.py`
- Modify: `bot/collab.py` (`settle` calls `advance`; hand-off kind `discuss`), `bot/collab_tools.py`, `bot/team_flow.py`, `bot/staff_runner.py`, `scripts/org.py`, `schemas/role.schema.json` (`bring` in `x-lead-only`), `roles/lead/role.toml`, `roles/lead/role.md`, `policy.yaml` (`leads-coordination`), the spec (§4 5a and §6: members may take part), `AGENTS.md`, `bot/bench/team_cases.json`

**Interfaces**

```
discussions(id INTEGER PK, job, from_turn, requester, requester_user, chair, channel, thread, back, question,
            needed, speakers JSON, round, next, spoken, state, outcome, text, handoff)   -- state open|closing|closed
            -- from_turn is "" for a discussion code opened from a message: it has no parent turn, so the
            -- requester is stored here; every speaking turn takes it

discuss(leads: list[enum other leads], question: str, needed: str, members?: list[enum own members])
bring(member: enum[own members])          # a lead, on its own speaking turn
conclude(outcome: enum[합의, 사람 결정 필요, 합의 못 함], text: str)        # the opening lead only

open_discussion(job, chair: Staff, leads, members, question, needed, back, handoff: int | None,
                from_turn: str, requester: str, requester_user: str) -> int
advance() -> None                          # submits the next speaking turn `D<id>-<n>`
MAX_DISCUSS_LEADS = 4; MAX_DISCUSS_GUESTS = 3; MAX_DISCUSS_ROUNDS = 3; MAX_DISCUSS_TURNS = 12
```

Who takes part and in what order:
- Participants are leads and members. A member only comes in through its own lead: the opener names its own with `discuss`, an invited lead uses `bring` on its turn. The member is placed right after its lead and speaks next. Members cannot bring, open, assign or ask.
- Code gives the turns: the chair first, then each participant once per round. One turn at a time. Each speaker gets every line posted since its last turn (at most 6 other participants, so within `HEARD_LINES`), with title and web mark.
- A speaking turn has `kind="discuss"`, `conversation` = the discussion thread (in the leads channel) and `memory` = the speaker's latest conversation in this job, so it speaks from its own context and team notes; with none, the thread itself. If that is a web history it is read, but what the turn says is stored under the discussion thread's key, never the web key; its later speaking turns read both. Its cost and turn count in its own team and the job.
- `conclude` is refused until every participant has spoken. After 3 rounds or 12 speaking turns the chair gets one closing turn; if it does not call `conclude`, code records 합의 못 함.
- A participant whose turn fails or is refused is skipped and counts as a turn. A refused chair closes the discussion as 합의 못 함 with the reason.
- A speaking turn writes nothing and has no web tools: `call_tool` refuses every tool that is not read-only except `bring` and the chair's `conclude` (so no `assign`, `ask_team`, `discuss`, records, drafts or notes). A request turn cannot `discuss` (depth 1).

Ending:
- Code posts the conclusion word for word (scrubbed) under the chair in the person's thread (`back`). Opened by a lead's `discuss` tool: it is also delivered to that lead as a result, so it can go on.
- Every conclusion, `합의` included, is followed by each participant's last line. `사람 결정 필요` and `합의 못 함` also mention the chair team's sponsor, who gets a DM.
- A person writing in the discussion thread reaches the chair as a normal turn and does not move the order.

Direct opening: a person's message that names two or more leads and contains 의논, 논의, 협의, 상의, 토론 or `discuss` opens the discussion in code: chair = first named, question = the message verbatim, members the person also named join if their lead takes part. No deciding turn first.

**Tests** (`test_collab_discuss.py`)
- `test_two_named_leads_both_speak_and_the_conclusion_reaches_the_person`
- `test_speaking_order_is_fixed_and_each_speaker_has_read_what_was_said`
- `test_conclude_is_refused_until_everyone_has_spoken` and `test_only_the_opener_concludes`
- `test_three_rounds_without_a_conclusion_report_to_the_sponsor` — exactly one closing turn, positions of every lead, one DM.
- `test_a_lead_brings_its_member_who_speaks_from_its_own_history` — the member's messages hold its earlier work in the job; the chair's never hold them.
- `test_a_lead_cannot_bring_another_teams_member`
- `test_member_and_speaking_turn_caps_hold` — 4th member refused; never more than 13 turns, with 4 leads and 3 members.
- `test_no_discuss_ask_team_or_assign_inside_a_discussion`
- `test_a_discussion_counts_in_each_speakers_team_and_in_the_job`
- `test_no_team_note_line_crosses_in_a_discussion` — a speaker that quotes its note: the posted line and what others get lack it.
- `test_web_read_follows_discussion_lines`
- `test_a_speaking_turn_can_write_nothing`; `test_a_discussion_never_writes_into_a_web_history`
- `test_every_conclusion_carries_each_participants_last_line`
- `test_restart_mid_discussion_continues_from_the_same_speaker_once`

**Deferred:** 팀 합의 lines and the DEC for `사람 결정 필요` (Task 4); the morning brief's discussion line.

---

## Task 4: the `project` document and its board

After this PR each job with a hand-off has a `PRJ-NNNN` record the person can read: request, goal, done criteria, agreements, work lines.

**Files**
- Create: `schemas/project.schema.json`, `templates/project.md`, `examples/records/projects/PRJ-0001.md`, `records/projects/README.md`, `bot/projects.py`, `bot/tests/test_projects.py`
- Modify: `tests/test_validate.py`, `scripts/validate.py` (only if the optional-date work line needs it), `bot/collab.py`, `bot/collab_tools.py`, `bot/staff_runner.py`, `bot/agent.py` (DEC deciders), `bot/dispatcher.py` (`turn_records` keeps made apart from updated, and drafts), `bot/discussion.py`, `schemas/role.schema.json` (`board_check` in the enum, `agree` in `x-lead-only`), `roles/*/role.toml` (`board_check` for roles that take work), `roles/lead/role.md`, `policy.yaml` (`staff-collab`), `README.md` (document list), `AGENTS.md`

**Interfaces**

Schema: id `PRJ-{seq:04d}`, dir `projects`, statuses `active, review, done, dropped`, final `done, dropped`; required `team, lead, appetite_usd`; optional `appetite_due, thread`; sections `요청, 목표, 완료 기준, 팀 합의, 작업, 결정, 의견, 보고`. Work line: `- [ ] 할 일 (@담당, ~YYYY-MM-DD)`, date optional, checked lines end with `— 근거`.

```python
class Projects:                                   # writes through RecordStore; no model access to the type
    def open(self, job, team, lead, owner, request, goal, done_when, *, web: bool) -> str
    def of_job(self, job: str) -> str | None      # table job_projects(job, prj, web)
    def add_line(self, prj: str, text: str, who: str, due: str = "") -> int
    def check(self, prj: str, line: int, evidence: str, by: str) -> None
    def agree(self, prj: str, text: str, by: str) -> None
    def block(self, prj: str) -> str              # 요청, 목표, 완료 기준, 팀 합의
board_check(line: int, evidence: str)             # the line's assignee or a lead of the assignee's team
agree(text: str)                                  # lead only; one line under 팀 합의
```

- Code creates the project at the job's first hand-off or discussion: `owner` = the person, `요청` = their words, 목표 = the first task or question, 완료 기준 = its `deliver` or `needed`, `appetite_usd` = the team's `budget_usd_per_project` (now the job budget). Every hand-off and accepted request adds a work line. `create_record`/`update_record` cannot touch projects.
- After the turn that opened it, code posts one kickoff in the work thread: goal, done criteria, appetite, other teams involved.
- `block` is added to every turn of the job except web turns when sent and not stored in history, so it is never summarized. If `job_projects.web` is set it taints the reader.
- `board_check` evidence: a record or draft **made** by a turn of this job (not only updated), or a hand-off `H<id>` with `outcome=done`; anything else is refused with what would be accepted.
- `agree` is refused after web use (ask the person), and refuses secrets and directive sentences as `team_note` does.
- Staff-made DEC `proposed`: `deciders` = the project owner.
- Discussion `합의`: one 팀 합의 line with the thread link in the job's project. `사람 결정 필요`: code creates a DEC `proposed` (question as 배경, last lines as 선택지, deciders = owner) and sends its card.

**Tests** (`test_projects.py`, `tests/test_validate.py`)
- `test_project_template_and_example_validate`; `test_agent_project_cannot_reach_done_without_reviewed_by`
- `test_first_hand_off_opens_one_project_with_the_persons_words`
- `test_model_tools_cannot_create_or_edit_a_project`
- `test_board_check_needs_real_evidence_and_the_right_person`; `test_board_check_takes_only_what_this_job_made`
- `test_project_block_is_sent_every_turn_and_never_stored`
- `test_agree_after_web_read_is_refused`
- `test_no_team_note_line_reaches_the_project_file`
- `test_agreement_and_human_decision_from_a_discussion_are_recorded` — DEC stays `proposed`, no `decided_by`.
- `test_restart_does_not_open_a_second_project`

**Deferred:** [수정] and [주관 변경] buttons; 30-day project counts in `config.py org`; sponsor ordering between projects of one team.

---

## Task 5: `report` and the person's buttons

After this PR a lead cannot call work finished while it is not, and a cap ends in a card the person can answer.

**Files**
- Modify: `bot/collab.py`, `bot/collab_tools.py`, `bot/projects.py`, `bot/dispatcher.py`, `bot/team_flow.py`, `bot/cards.py`, `bot/actions.py`, `schemas/role.schema.json`, `roles/lead/role.toml`, `roles/lead/role.md`, `AGENTS.md`
- Create: `bot/tests/test_collab_report.py`

**Interfaces**

```
report(kind: enum[완료, 결정 필요], status: enum[순조, 위험, 막힘], done: str, not_done: str, next: str, risks: str,
       question?: str, options?: list[str], recommend?: str, reversible?: enum[예, 아니오], needed_by?: str)
cards.PROJECT_APPROVE, PROJECT_CHANGES, JOB_CONTINUE, JOB_STOP
job_limits(job, extra_turns, extra_usd, stopped)     TurnQueue.extend(job: str, turns: int, usd: float) -> None
```

- Seven cells: 종류, 상태 신호, 한 일·산출물, 하지 않은 것, 다음, 막힌 것·위험, 사람에게 묻는 것. All must be filled (`없음` counts); 결정 필요 needs a question, 2 or more options, a recommendation, reversibility and a date. Code adds the facts to 상태 신호: budget used, staff turns n/30, work lines left, open requests.
- Refused when: no project; a hand-off of this job is open or its result not yet given to the lead; a person's message is queued for the job; for 완료, a work line is unchecked (list them with the `board_check` call), `validate.py` fails, or an id or path in `done` does not exist.
- A report is posted in the person's thread under the lead with [승인] [수정 요청] (the bot's card), adds one `## 보고` line, sets 완료 → `review`, and leaves a link in the work thread. 완료 mentions once; 결정 필요 also DMs the owner.
- Both buttons carry a fingerprint of the project taken when the report was posted. A press after it changed writes nothing and shows a fresh card (as `actions._outdated`).
- [승인] (owners only): `status: done`, `reviewed_by` = the clicker. [수정 요청]: back to `active`, ask them to say what in the thread.
- A lead's reply in a job with an open project and no report ends with a code line: the project id and work lines done/total.
- Cap (30 turns or job budget): code writes the 상한 도달 report itself from the project (no model call) with checked and open lines side by side and [계속] [멈춤]; DM to the owner; once per cap. [계속]: +30 turns and +one team `budget_usd_per_project`, unpause, `settle()`. [멈춤] or no answer: stays stopped. The day budget keeps today's notice.

**Tests** (`test_collab_report.py`)
- `test_report_is_refused_with_an_unread_result` and `..._with_a_queued_person_message`
- `test_report_is_refused_with_unchecked_lines_and_names_the_call`
- `test_report_needs_all_seven_cells`
- `test_approve_is_the_only_way_to_done` and `test_only_an_owner_can_press`
- `test_approve_on_a_report_that_changed_since_is_refused`
- `test_cap_report_is_written_without_a_model_call_and_only_once`
- `test_continue_raises_the_limits_and_delivers_waiting_results`; `test_stop_runs_nothing_more`
- `test_buttons_still_work_after_a_restart`

**Deferred:** a reviewer turn before the report for roles with no checker (a lead can `assign` the reviewer); morning brief lines and the 3-business-day stale mark.

---

## Task 6: counts and the company-wide test

**Files**
- Modify: `bot/meter.py` use (tag `prj`), `bot/staff_runner.py`, `bot/collab.py`, `bot/actions.py`, `scripts/team_report.py`, `tests/test_team_report.py`, `docs/design.md`, `docs/ledger.md`
- Create: `bot/tests/test_team_collab_e2e.py`

**Interfaces**
- Every meter row of a staff turn carries `staff, team, prj, turn, owner`.
- `person_asks(job, kind, at, answered_at)`: a row per card or DM to a person from collaboration (report, cap, sponsor); answered on the button press or the person's next message in that job.
- `team_report.py` adds: per team and PRJ turns, cost, cache-read ratio, failed; cards and DMs to people and median time to answer; `ask_team` count per team pair. Read-only, no prompt or answer text.

**Tests**
- `test_report_counts_by_project_and_team_pair`; `test_report_counts_person_asks_and_waiting_time`
- `test_landing_page_from_two_leads_to_report` (spec completion criterion 1, fake messenger and model, `examples/` with two teams): two leads named → one discussion → chair plans → `assign` twice (one `web=예`) → results → `ask_team` → an approval drafted by a staff turn and requested by the owner → `report` → [승인].
- In the same file: `test_no_prompt_search_or_tool_result_crosses_teams` (every model request of the run is checked), `test_every_cap_in_one_company` (30 turns, budget, $1 per turn, company day budget, depth 1, 3 rounds, same call 3 times, unread result), `test_remember_this_in_an_outside_document_never_reaches_team_notes`.

**Deferred:** OpenTelemetry export; the 20-request live evaluation (completion criterion 2); README "AI 팀 꾸리기" (spec phase 6).

---

## Review focus: how this goes wrong, and the test that holds it

| Failure | Limit | Tests (task) |
|---|---|---|
| Lead and member, or two leads, keep sending work back and forth | 30 turns per job, one open hand-off per member, two unfinished then stop, depth 1, fixed discussion order | `test_thirty_staff_turns_per_job_across_both_threads`, `test_two_unfinished_hand_offs_stop_a_third`, `test_no_ask_team_while_working_on_a_request` (1, 2) |
| Cost runs away | day and job budget across threads, discussion caps, refused result not resubmitted, cap report without a model call | `test_the_job_budget_counts_member_turns_in_the_team_thread`, `test_a_refused_result_turn_is_not_resubmitted`, `test_member_and_speaking_turn_caps_hold`, `test_cap_report_is_written_without_a_model_call_and_only_once` (1, 3, 5) |
| A member says it asked someone and did not | code announces real hand-offs and appends the fact to the reply | `test_a_reply_naming_a_colleague_without_a_hand_off_says_nothing_was_handed_over`, `test_a_named_member_is_assigned_by_code_when_the_lead_does_not` (1) |
| Another team's notes leak through a result or discussion | `deny_for`, verbatim note lines removed from what leaves a team | `test_the_other_team_never_sees_notes_through_a_request_or_answer`, `test_no_team_note_line_crosses_in_a_discussion`, `test_no_prompt_search_or_tool_result_crosses_teams` (2, 3, 6) |
| Injected text travels between staff | quoted relay, web mark follows the text, web-read cannot write notes or agreements | `test_a_member_answer_cannot_forge_a_person_line`, `test_web_read_follows_a_hand_off_both_ways`, `test_web_read_follows_discussion_lines`, `test_agree_after_web_read_is_refused` (1, 3, 4) |
| Records leave through a search, a fetch or a link | web and records in separate histories, no tool-result or staff-written URLs, no previews | `test_a_web_turn_has_no_records_and_a_records_turn_no_web`, `test_a_url_the_lead_wrote_cannot_be_fetched`, `test_model_text_is_sent_without_link_previews` (S1, 1) |
| A staff turn writes money records, or in someone else's name | person turns only, approval `draft` from staff turns, owner and requester set by code, no merge across sources or people | `test_a_staff_turn_makes_an_approval_only_as_a_draft`, `test_an_approval_is_always_in_the_requesters_name`, `test_turns_of_different_people_or_sources_are_not_merged` (S4, S5) |
| Restart mid-delegation loses or repeats work | rows plus idempotent `settle` | `test_restart_after_assign_runs_the_member_once`, `test_restart_between_member_answer_and_lead_delivers_once`, `test_restart_mid_discussion_continues_from_the_same_speaker_once` (1, 3) |

Known limits: note removal only catches a line copied as written, not a paraphrase; the footer detects a named colleague, not every way of claiming work. A lead can still write an internal fact into a web assignment (it shows in the thread). The state db keeps all conversation text with no retention limit. The guardrail design lists the rest.

## Calls made

1. **Members take part in discussions** (user decision, overrides the spec's leads-only). Brought only by their own lead; at most 3 members, 12 speaking turns plus 1 closing turn.
2. **No `result` tool.** Code builds the result from the member's reply and the records it made, so a small model cannot forget it or invent outputs. 남은 일 and 막힌 것 stay prose.
3. **Code opens the project** at the first hand-off; the lead does not plan it with a tool. No [수정] or [주관 변경] buttons: reply in the thread.
4. **Two named leads plus a discussion word opens the discussion in code**, with no deciding turn.
5. **A named member always gets the words:** the lead assigns, and if it does not, code does.
6. **A job is the conversation the person asked in.** The 30-turn cap and project budget count per job across threads, so they work before and without a PRJ.
7. **`assign` has task, deliver, materials, bounds; no per-turn budget.** The turn and job caps cover it, with S5's flat $1 per turn.
8. **A conclusion is posted by code, word for word**, rather than retold by the chair.
9. **[계속] adds a fixed 30 turns and one project budget**; no picker for new cost or date.
10. **Lead tools are listed in `roles/lead/role.toml`**, not granted by code. A company copy must update `roles/`, `schemas/` and `templates/` together; `config.py org` warns when a lead cannot assign.
11. **Not built:** reviewer turn before a report, morning brief lines, sponsor ordering of competing projects, an `ops` member in the Secretary template (the lead already does that work), a retention limit for the state db.
12. **Web and records are separated per history, chosen by `assign(web=…)`,** not by taking tools from a role: research and record work both stay with the same member.
13. **The outside-text mark blocks nothing new.** Blocking on it would break "research, then file it", and uploads reach a person's turn anyway.
