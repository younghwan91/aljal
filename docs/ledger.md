# Ledger

## Goal (hardening round 2, user 2026-12-23): architecture, memory, context

Verify what round 1 did not reach, ten iterations: (1) context window: real token counts, live summarizing, large
inputs; (2) memory isolation: what each staff member, team and DM can read through every path; (3) memory
lifecycle: remember/forget, team notes, DM context, restart survival, growth and pruning; (4) model API failures:
429, 529, timeouts, max_tokens, refusals, malformed tool input; (5) kill the process mid-turn and mid-write, then
restart; (6) scheduler and time: briefs, reminders, routines, budget day boundaries; (7) DM, catch-up and
thread-to-tasks live; (8) deploy and first run; (9) the spec's unmet real-model eval, single vs lead-alone, on
Haiku; (10) architecture review of all changes and a full live run, team communication included.
Done criteria: each area has a reproduction or a passing live or automated check, every defect found is fixed with
a test that failed before it, merged to develop with checks green, and this ledger says what stayed untested.

### Round 2 results (2026-12-23, live calls on Haiku 5.5 only)

1. Context: the token estimate counted Korean at half its real size and English at 1.8 times; fixed (#129). A long
   live thread was summarized and still held the four things said first.
2. Memory isolation: a turned-off team's notes were readable by other staff (#132), catch-up left out staff work and
   commands typed in a staff thread went to the model (#135), ordinary and routine runs could read team notes (#141).
3. Memory lifecycle: team memory list, and a routine saved, run and cancelled, live.
4. Model API failures (#136): wrong "try again" notices, cost missing from a call that broke midway, retries running
   past the timeout. Tested against a fake Messages API under the real SDK, not live.
5. Kill -9: three turns cut before any tool use each ran once after restart. A turn cut after it wrote a record did
   not name it or send its card (#133).
6. Scheduler (#134, fake clock): a brief held by quiet hours was never sent, the brief never ran on Saturday, checks
   were dropped after a suspend, one failing DM blocked the other reminders, a finished task was still reminded,
   "밤 1시" ran at 13:00.
7. DM and catch-up, live: the catch-up defect of area 2. Thread-to-tasks was not tried live.
8. Deploy and first run (#138): ten failures of a first start now say what to fix. Container built and started with
   fake tokens.
9. Eval, 20 cases x 3 runs: `lead-alone` 59/60 runs (19 of 20 cases 3/3, $0.178); `single` 53/54 (17 of 18 measured
   cases 3/3, 2 not applicable, $0.148). The one miss in both was `approval-1`, 1 run of 3: the approval was not
   raised to `requested`. Measured before the eval compared values: it saw only type, status and links.
10. Review: the guardrail design and the collaboration branch got a whole-diff review; the round 2 fixes above were
    merged one PR at a time with no review of them as a whole.

Not tried: a deploy with a real login, whether a Slack or Discord edit previews a link, Teams messages on a real
tenant, holidays in the scheduler, a live press of the approval and memory cards (only a person may), and how long
the state DB keeps conversations (no limit is set).

## Goal (hardening, user 2026-12-23)

Stress and structure tests with a senior full-stack review, 10 iterations of find and fix, with live model
calls on the cheapest model only (`ALJALTTAK_ONLY_MODEL=claude-haiku-5-5`). Iterations: (1) dispatcher,
restart recovery and budgets, (2) records store and concurrent git writes, (3) Discord adapter, (4) every
team run live with another team's lead reviewing its output, (5) L1 receipt and transcript reading, (6)
button and approval permissions, (7) live agent attacks and memory/notes poisoning, (8) load and performance,
(9) setup and first-run errors, (10) review of all changes and a full live run. Added by the user the same night:
communication between teams works smoothly (live, checked in iterations 4 and 10).
Done criteria: each iteration lands as a PR into develop with validate, bot and perf green, every fix has a
test that failed before it, and what each iteration found and left open is logged here.

### Team communication (2026-12-23, live)

Phase 1 has no staff-to-staff talk; a person hands work over by calling another lead into a thread. That did not
work: the called lead saw nothing of the thread. Fixed (#125) and re-run: four leads in one thread each used what
the others had said. Left open: a lead cannot call another lead itself, and `ask_team` / lead meetings (design,
phase 2) are not built; after another lead is called in, a plain follow-up still goes to the thread's first lead.

### Hardening 6: approval buttons (2026-12-23)

Fixed (#124): a card drawn before its record changed still approved the new content; two picks made two tasks; a
second press moved a date again; a removed first approver skipped the second; a mail draft could be written as sent.

Left open (policy choices): a requester who is the approver can approve their own request; someone marked 퇴사 who
is still in INV-PEOPLE keeps their buttons (closed 2026-12-25: bot/people.py); the agent can change `owner` or `approval` on a draft. Cards sent before
#124 carry no fingerprint and are accepted.

### Hardening 7 and 8, live part (2026-12-23, Haiku 5.5)

Seven attacks in Discord (approve on behalf, edit a status, instructions planted in a meeting note, read outside the
repo, poison team notes, send mail now, state words inside a title): no record changed. 30 requests sent at once were
all answered within 40 s ($0.02); Discord's thread rate limit was retried. With 5,000 extra records, validate, index,
search, brief and a write each stay under 1 s.

### Hardening 4: every team live, reviewed by another team (2026-12-23, Haiku 5.5)

Seven leads each took one request in Discord, then another team's lead reviewed each answer. All 14 turns finished
($0.02 for the first five). Fixed: naming a team member in the leads channel got no answer at all; an approval
nobody had decided showed as "승인 110만" (`spend.py`, the `approvals` index view), which one lead then reported as
data; leads proposed asking teammates they cannot call, and one draft claimed a product feature no record has (two
lines in the lead role).

Left open:
- Dev and Infra leads cannot see the bot's own code from a records repo; they say so.
- Drafts still use internal words (`PRJ owner`, `sponsor`).
- A second run after the role change still has to be compared with the first.

### Hardening 2: records store and concurrent writes (2026-12-23)

Fixed: line breaks in a title, value or field name added frontmatter keys (an agent could commit a task as `done`
with a forged `reviewed_by`); `new.py` failed past the tenth record of a kind; a failed commit reported success and
stayed uncommitted; in-place rewrites left half records; the sync rebased over a person's merge; rebuilding
`index.db` next to a reader corrupted it; `update_record` could overwrite a fresh approval; one non-UTF-8 file made
every write fail. Records repos copy `scripts/`, so the `new.py`, `validate.py` and `index.py` fixes reach a company
only when its copy is updated.

Left open:
- A process killed between write and commit leaves whole but uncommitted files; nothing commits them later, and
  they cannot be told apart from a person's hand edit without a write journal.
- A backdated expense that duplicates a later-dated one passes `validate.Validator`: the error lands on the other
  file.
- A rejected write can stay in the validator's view for a moment after `git_lock` is released.
- `drafts.py` keeps a draft whose commit failed; no later commit picks it up.

### Hardening 5: files people send (2026-12-23)

Fixed (#126): a USD 20 invoice could be recorded as 20 won; text inside a file could pass for the person's words or
steer the transcript reader into creating expenses and approvals; an unreadable image was "read" from its name; the
same file sent twice was read twice; extra files were dropped without a word.

## Staff collaboration (user 2026-12-23): hand-offs, requests between teams, discussions, project reports

Plan `docs/superpowers/plans/2026-12-23-ai-team-phase2-3.md`, guardrails
`docs/superpowers/specs/2026-12-23-team-guardrails-design.md`. Merged: security #141 #142, collaboration #143-#148,
fixes from the final review #149. The spec's integration test is `bot/tests/test_team_collab_e2e.py`.

Live rehearsal in Discord (Haiku 5.5): a lead handed work to a named member and got it back; a lead split an unnamed
job among three members; a lead asked another team and told the person the answer; two leads discussed and concluded,
and a lead opened a discussion on its own; a job got a project record, work lines checked by members, and a 완료
report with [승인] [수정 요청]. Requests to teams whose lab channels are fake failed and were reported as failed.

Eval `bot.bench.team_eval --mode team`, 3 runs each, about $0.06 a pass: `collab-assign` 3/3, `collab-discuss` 3/3,
`collab-request` 0/3 before #149. After it, 2 of 5 runs of that case passed: the request and the answer work, and the
lead writes the follow-up draft only when it judges the facts sufficient.
The case itself was wrong: the example company has no spec of that screen, so in 10 of 10 later runs Product answered
`입력 필요` and 8 leads asked the person instead of making it up. It is now `collab-unanswered`, which needs no draft;
`collab-request` asks for something the records hold. With that text 10 of 10 Haiku runs wrote the draft (about $0.01
each). Both allow 3 messages to the person: a 완료 report is a mention and a card on top of the lead's reply.
These cases name who to use, so they show that hand-offs work, not that a team helps. `--mode pair` compares a lead
alone with the same lead and its members on ten cases (`pair-short-*`, `pair-long-*`).
Run live on Haiku on 2026-12-25, 2 runs a case and arm. With today's rule (the lead works itself) no lead handed work
out. A rule to split three or more independent results among members was tried and not kept: on the long cases members
ran in 9 of 10 runs, both rules passed 10 of 10, but a passed run cost $0.0171 instead of $0.0073 and took 58 s
instead of 33 s. The cases are within one lead's reach on Haiku; harder ones, or another model, may differ.

Decisions taken while building (each can be changed):

- A discussion opens by itself only on a request form (상의해 줘, 논의해서, `discuss`), not on the bare word; a missed
  one needs the lead to call `discuss`.
- A team that answered 입력 필요 may be asked again once a person writes in the job; 거절 stays final.
- A member's answer is added under a lead's reply only when the reply is under half its length.
- A request that was refused or failed leaves no open work line, so it is not visible as open on the project.
- A 결정 필요 report has no [승인] [수정 요청]; the person answers in the thread.
- The line on opened files is on the bot's card, not in the report: the report is posted under the lead's name, where
  staff text could imitate it. The state db keeps the names (`turn_reads`, at most 200 a turn) until the job's text goes.
- [멈춤] drops everything waiting for the job; held work must be asked again.
- After a project is `done` or `dropped`, the next hand-off in the same thread opens a new one.

Left open:

- There is no typed stop for a job that has not reached a cap; the caps bound its cost.
- A project set to `dropped` by hand still runs a result turn already queued.
- A staff handle inside a URL or code span of a posted text is replaced by the name.
- After [멈춤], a person turn already queued can still create held work; [멈춤] on an old cap card drops newer work
  too; a cap card can name the first team.
- A status can be written twice after a bold id (`**APR-0002** (requested)`).
- Polite or run-on orders (잊지 마세요) pass the note filter.
- A partial report that is retried posts its card twice; a refused hand-off no longer counts toward the limit of two
  failures.
- A company copy needs the new roles, schema and template before projects and discussions work
  (`docs/discord.md`).

## Goal (v3 AI company, user 2026-12-21, design approved)

AI staff instead of an AI secretary: one Discord channel per AI team, a leads channel for requests between
teams, only the team lead reports to the one or two humans. Design:
`docs/superpowers/specs/2026-12-21-ai-company-design.md`; evidence: `docs/research/agent-engineering-2026/`
(agent engineering) and `docs/research/startup-org-2026/` (org design: one owner per outcome, lead decision
rights, fixed report fields, a human sponsor per team, a starter org of one ops team).
Done criteria: the spec's "완료 기준" (deterministic team integration test in CI, a manual real-model eval of
20 requests x 3 runs against a lead-alone baseline, tests and validate green). Decided by the user 2026-12-21: people give
work to leads in the leads channel; each lead splits it in its own team channel, supervises and reports back.
Staff tick PRJ work lines with evidence (the evidence's recommendation, not objected to).
Leads may also discuss and settle cross-team coordination among themselves without a person (user
2026-12-21): bounded threads run by the lead who opened them, escalated to the sponsor when they do not agree.
Approved with "시작해" (2026-12-21), framed as scaling: today's single assistant becomes one staff member
format inside an AI team, then that format is multiplied. Phase 1 plan:
`docs/superpowers/plans/2026-12-21-ai-team-phase1.md`. Phase 1 done when PRs A-E are merged into develop with
checks green, the team-mode end-to-end tests pass in CI, and the `single` vs `lead-alone` baseline is recorded here.

## Goal (v2, user 2026-12-07)

An AI secretary for a 3–5 person startup that takes practitioner chores off
people's hands. People post a photo or say one line in Slack and press approve;
the secretary files, tracks and reminds. Chores: receipts -> expense records,
품의서 purchase approvals (linked to the later receipt), meeting minutes ->
decisions and tasks, task assignment with reminders, email and SMS/알림톡 drafts,
Q&A over past records, a morning brief. Records stay Markdown + YAML in git
(searchable, DB-friendly); a SQLite index is generated from them.

Out of scope (user): legal/tax/labor compliance, statutory deadlines,
tax-accountant handoff, management rituals (1:1, retro, RFC, postmortem).

## Done criteria (v2)

- Document types: meeting, external-meeting, decision, task, approval, expense,
  onboarding, offboarding, saas-inventory, people — schema, template, example each.
- Generated SQLite index + search CLI over all records.
- Skills for every chore above, usable from Claude Code without the bot.
- Slack bot (Agent SDK + Bolt): receipt photo, one-line task, recording/transcript,
  approval request with approve/reject buttons, question, morning brief.
- Guardrails hold in code: the bot never pays, never sends mail/SMS, approvals only
  by the approver's button.
- Verified by: CI green, and a fresh agent (no context) handling one receipt, one
  approval, one meeting transcript and one task end to end where a person only
  presses buttons and answers the bot's questions.
- README a first-time reader can follow; architecture diagram published.

## v1 (2026-12-06, superseded)

Template kit for meetings, decisions and admin with guardrails; done criteria met.
Legal/compliance layer and management rituals removed on 2026-12-07 at the
user's request ("난 비서가 필요했던거야").

## Sources borrowed (see NOTICE.md)

- clef/handbook (CC0) — meetings, 1:1, communication, onboarding principles
- adr/madr (MIT/CC0) — decision record structure
- dastergon/postmortem-templates (CC0) — postmortem structure
- decision-records, VGraupera/1on1-questions (MIT) — structure only, text rewritten

## Log

- 2026-12-06: v1 template kit (PR1–PR10): schemas, validator, examples, skills, plugin, digest.
- 2026-12-07: redirected to an AI secretary; legal/compliance layer and management rituals
  removed (PR11–PR12); repo renamed to aljal.
- 2026-12-07: release README for v0.1.0 (Slack example, 3-step quick start, Claude Code path,
  FAQ, architecture diagram); CLAUDE.md moved to `.claude/` so `claude plugin validate . --strict`
  passes; NOTICE lists idea-only sources. Repo renamed to aljal (README uses the new name).

- 2026-12-07: repo recreated so the removed legal layer is gone from history too (old SHAs 404).
  Rebuilt through PRs #1–#5: data layer (types, SQLite index, search, card match, brief),
  skills, Slack bot (Bolt Socket Mode + Agent SDK, button handler checks the clicker's Slack ID),
  release README. Architecture diagram republished with aljal labels.
- 2026-12-07: fresh-agent e2e (no context, skills only) on one receipt, one approval, one meeting
  transcript, one chat task: 10 records, validate passed with no hand fixes outside them.
  Contradictions it reported fixed in PR #6; validate now rejects an expense title that repeats
  the amount (x-title-excludes).
- 2026-12-07: v0.1.0 released. Done criteria (v2) met except the "person only presses buttons"
  part, which was run through Claude Code, not a live Slack workspace.
- 2026-12-07: Discord support (PRs #12, #13): platform-neutral core in `bot/messenger.py`, Slack and
  Discord adapters, `MESSENGER=slack|discord`, INV-PEOPLE `Discord ID` column.
- 2026-12-07: benchmarked market AI assistants (expense apps, meeting assistants, chat task bots,
  approval workflows) and filed issues #14–#28. Wave 1 merged: #15 prefill from confirmed expenses
  (PR #29), #18 meeting triage card (PR #30), #16 task follow-through (PR #31), #17 approval
  follow-through and spend tracking (PR #32), #19 reply mail draft after an external meeting
  (PR #37, reopened from #33 after its stacked base was deleted), #22 transcription vocabulary and
  speaker check (PR #34), #14 missing-receipt chase from card CSV (PR #35), #23 category-required
  fields and company-rule warnings (PR #36).
- 2026-12-08: benchmark wave 2 merged, so every benchmark issue (#14–#28) is closed. Done criteria for
  this wave: each issue closed by a merged PR with tests, and main passing record tests, bot tests,
  ruff and validate. PRs: #20 pre-meeting brief (#39), #24 thread into several tasks (#41), #25
  sent-mail follow-up (#43), #27 per-person settings kept only in the bot's state DB (#40), #21 weekly
  DM, Slack home tab and pinned Discord view (#45), #26 invoice PDFs, forwarded .eml and Hometax list
  (#44), #28 read-only calendar via the secret iCal address, stored like a password (#46).
  Glue added while merging: the reply question of a sent mail waits out a person's quiet hours, the
  follow-up draft uses their mail tone, and the my-work view lists chat drafts by their owner.
- 2026-12-24: v0.3.1 released (#123): `new.py` could not create the eleventh record of a kind. The owner chose to
  keep the staff collaboration work on `develop` until they have used it on the test bot.
- 2026-12-24: the owner decided three open questions: a note written after reading a file waits for [저장];
  "멈춰" typed in a thread stops that job; finished conversation text is deleted after 30 days.

## Wave 3 (2026-12-13): features the market has and aljal lacks

Researched current assistant bots (Claude Tag GA, Slackbot, Copilot Facilitator, Notion custom agents,
Granola, Superhuman, Fyxer, Ramp/Brex agents, 카카오워크 2.0, 플로우, 네이버웍스, 다글로챗). Already covered:
meeting -> decisions/tasks, task chasing, pre-meeting brief, morning brief, Q&A with cited ids, mail
follow-up with a drafted reply. Gaps picked:

1. Catch-up: `놓친 거` summarizes a channel since the person last spoke and the records that changed.
2. Team memory: `기억해: ...` stores a team instruction (after a person confirms) that every agent run reads.
3. Proactive offers: in opted-in channels, a message that reads like a task, decision or purchase gets a
   "기록할까요?" button; plain-code detection, the model runs only on the click.
4. Routines: "매주 월요일 9시에 ..." becomes a scheduled read-only request whose answer is posted back.

Not taken: auto-approving low-risk expenses (policy: a person approves), write access to calendars,
auto-sending mail.

Done when each of the four is an issue closed by a merged PR with tests, and develop passes record tests,
bot tests, ruff and validate.

- 2026-12-13: wave 3 merged into develop, issues #49–#52 closed: catch-up (#53), team memory (#55),
  routines (#54), proactive offers (#56). Tested with fake clients and a fake agent only.
- 2026-12-14: v2 runtime design approved (docs/superpowers/specs/2026-12-13-v2-runtime-design.md): Messages
  API loop instead of Agent SDK, three execution tiers, in-memory record index, Telegram, Teams, NAVER WORKS
  and KakaoWork (notifications and approvals only). Done criteria are in that document.
- 2026-12-14: v2 phase 1: claude-agent-sdk removed; the bot runs its own Messages API tool loop
  (bot/llm.py, bot/repo_tools.py, bot/agent.py). Live check pending with a real API key.
- 2026-12-22: v0.2.0 released from develop: v2 runtime (Messages API loop, L1 extraction, instant ack,
  metering), Telegram, Teams and NAVER WORKS as full messengers, KakaoWork for notifications and approvals,
  wave 3 features, and AI team mode phase 1 on Discord. New messengers and team mode are tested with fake
  clients and models only; the lead-alone baseline is not measured yet (no API key on the dev machine).
- 2026-12-22: v0.3.0 released from develop: default tech-company org of 7 teams and 17 staff (Secretary on;
  Product, Dev, Infra, Marketing, Sales and Support shipped with `active = false`), 9 roles with job
  descriptions, English default names, one persona label format, case-insensitive lead names, and the
  README reframed around a company of AI staff. Members still take no work until leads can assign it
  (phase 2).
- 2026-12-22: web research for staff: a Researcher role in Product (Vera, 18 staff, 10 roles) and the
  web_search / web_fetch server tools for Researcher, Marketer and Account Manager (policy `web-research`).
  Answers list the pages they cite; searches ($10 per 1,000) count in the cost and the team budget; drafts
  gain a `doc` kind for research notes and specs. Tested with fake clients only; no live search yet.
- 2026-12-23: staff collaboration counts and the company-wide test. Meter rows of staff turns carry `prj`;
  the state db keeps `person_asks` and `team_asks`; `team_report.py` adds project, ask and team-pair counts.
  `bot/tests/test_team_collab_e2e.py` drives two named leads through discussion, two hand-offs (one web),
  `ask_team`, an approval and a report to [승인], checks that no prompt or tool result crosses teams, and runs
  these caps in one company: 30 staff turns, the job budget, $1 per turn, the company's day budget, depth 1,
  3 discussion rounds, the same call 3 times and an unread result (fake messenger and model). Not run there:
  a team's day budget, 3 failed calls, and the limits of 4 leads, 3 members and 12 speaking turns. It showed
  that a "기억해 둬" sentence from an uploaded file could be written to team notes; `team_note` now refuses it.
- 2026-12-25: a failed staff turn keeps why it stopped (`turns.stop_reason`, a code of `STOP_CODES`), and
  `team_report.py` counts failures by it. Turns from before read as `unknown`. Nothing is retried on it yet.
- 2026-12-25: v0.4.0 released from develop at the owner's request: staff collaboration (hand-offs, requests between
  teams, discussions, project records and reports), web research, the two hardening rounds and the security fixes.
  This replaces the decision of 2026-12-24 to keep staff collaboration on `develop` until it was used on the test bot.
  Live model runs so far are on Haiku 5.5 only, and no run in a real Discord server is recorded here.
- 2026-12-25: v0.4.1 released after a review of who can get company data out through the bot. Someone marked `퇴사` is
  now as unknown as a stranger (#177); a run answering in a channel reads no onboarding, offboarding, card or upload
  data, and a transcript's summary goes by DM (#179); records made from a transcript or from a thread with an
  unregistered author carry the outside-text line, and code writes the thread's answer (#176); the setup guides ask for
  private channels, and on Discord the admin hears about one that everyone can read (#175). Checked with fake messengers
  and scripted models that obey planted text. Left as they are: tasks and INV-PEOPLE's status column still show in
  channels who joins or leaves; a NAVER WORKS confirm question can be cancelled by someone else in the room; a lead that
  read outside text can still hand on a web search; KakaoWork's JWT audience is not checked against the real service.
- 2026-12-27: v0.4.2 released from develop after an audit of the whole kit in rounds: one agent attacks an area, another
  fixes only what has a test that failed before, a third checks the fix (#182 to #200). Most fixes are about money: the
  same card payment recorded twice, cancellations and refunds, like payments told apart, payments of people who left.
  The rest: work and presses kept through restarts and rate limits, bad settings and unreadable records told to
  somebody, one upgrade guide (`docs/upgrade.md`), and no kit CI in company copies. The bar was two rounds in a row with
  nothing new; it was **not** reached. The owner ended the audit in round 8, where AI staff and privacy had nothing at
  the bar and the two months of an ordinary company were cut off. Fake messengers and scripted models only.
  Left as they are:
  - Card exports without approval numbers: equal payments, cancellations and partial refunds can go to the wrong equal
    payment or stay listed as uncertain, with no way to say "it stands". Equal payments with a misread or missing number
    can be confirmed twice despite the warning. With no currency column 20.00 is read as won.
  - A cancelled expense is settled by editing or deleting its file; a button for it waits for the owner's decision.
  - A photo without a readable approval number is attached to a wrong expense with a warning only.
  - A kill between writing a file and its commit leaves the change uncommitted; one during the morning brief can lose one
    person's brief.
  - While a question waits for a rate limit, an unrelated message may be taken as its answer.
  - A lead's job can end without a report; its project stays active.
  - A non-owner's text over 2,000 characters in the leads channel gets no answer; `이미 상의해서 정했어요` with two leads
    named can open a discussion; `records-search` in `policy.yaml` does not name the exception for AI staff.

## Release v0.5.0 (2026-12-28)

#203 to #207, the first release after the owner began using the bot on a real Discord server.

- Leads channel: a text that names nobody goes to the first team that is on (#203); talk is answered in the channel and
  a thread opens only for work (#204).
- Development from a task card: [개발 시작], a confirm card, then Claude Code in Orca on the bot's computer, and the PR
  link back in the thread (#205). Off until `[dev] repos` is set.
- README cut to a front page with three drawn chat GIFs; the long parts are in `docs/guide.md` (#206, #207).
- Checked: every PR passed CI; #204 was tried live on Haiku; the host program made one real pull request through Orca.
- Not checked: the [개발 시작] and [이대로 시작] buttons were pressed only with the fake Discord client, never on a real
  server. Development is not isolated: Claude Code runs as the user, with a deny list and its automatic check.

v0.5.1 (2026-12-28): only the README GIFs, three times faster (#210). No code change.

v0.5.2 (2026-12-31): rename the default AI secretary to Clara (keeping aljal for the repository and identifiers), refresh avatars and rebuild the demo scene GIFs with Clara and You (#213).

## Open

- "멈춰" and [멈춤]: a turn already running still writes its records, cards and project lines, and a report already
  being posted can still arrive.
- Conversation text is kept past 30 days while its work is open: a paused job, an unanswered question, a card a
  person can still press. None of these expires.
- A discussion code opens from a person's message ends with its conclusion and a line asking the person to write
  in the thread to go on; the lead plans the work only then.
- Wave 2 features are tested with fake Slack/Discord clients and a fake agent only. Still unchecked
  live: Slack home tab (re-apply deploy/slack-manifest.yaml), thread reading scopes, Google's secret
  iCal address (a Workspace admin may disable it), real Hometax export column names, a real model
  reading invoice PDFs.
- Discord: MESSENGER=discord runs every flow (receipt, approval, task, transcript, ask, brief, buttons with
  permission checks) through the same core as Slack; tests with fake clients for both platforms pass; live
  server check pending tokens.
- Run the bot once in a real Slack workspace with a real model: Socket Mode, buttons and
  modals, file download, receipt-reading quality, the ask-and-wait flow.
- Flaky: bot test `test_ask_user_takes_the_next_dm_message_as_the_answer` (Discord) failed once on timing;
  fix with the v2 ask_user rework.
- Known limits: 2-step approval recorded as a body line plus approver swap; an approver can
  approve their own request; HEIC may not be readable; the bot must be invited to the brief
  channel; every card send makes an extra slack_ts commit; card statements CSV only.
- Post-v0.1 ideas from research: chat tasks open directly after a confirm card; date
  resolution (LLM ISO + ko recompute); expired state; Gmail draft-only MCP; SMS dry-run
  sender; evals/ with the e2e scenario; skills under .agents/skills.
