# AGENTS.md

This repo is a template kit for running a small company's operating documents
(meetings, decisions, onboarding, service and people registers) with AI agents.
Documents are Korean Markdown with a small YAML frontmatter. Field names are English.

## Before you do anything

1. Read `policy.yaml`. Every action you take falls under one of its rules.
   An action not listed there is `approve`: ask a person first.
2. Never send, publish, sign, pay, or change accounts. Those are `draft` or
   `approve` tiers: you prepare, a person executes.
3. Never set `reviewed_by` and never move an agent-written document to a final
   status (`final`, `accepted`, `posted`, `done`). `scripts/validate.py` rejects it.

## Layout

| Path | What |
|---|---|
| `policy.yaml` | Guardrail rules (tiers: auto / draft / approve / forbid) |
| `templates/<type>.md` | One template per document type. HTML comments hold the writing rules. |
| `schemas/<type>.schema.json` | Frontmatter fields, id format, required sections, line rules |
| `records/<dir>/<id>.md` | The company's real documents (in the company's private copy) |
| `examples/records/` | A fictional company's filled documents. Copy their style. |
| `skills/<name>/SKILL.md` | Step-by-step procedures (also installable as a Claude Code plugin) |
| `scripts/new.py` | Creates a document with the next free id |
| `scripts/validate.py` | Checks every document; your work is done only when it passes |
| `scripts/report.py` | Read-only digest of what needs a person today (`--owner @x` for one person) |

## Document types

`meeting`, `external-meeting`, `decision`, `onboarding`, `offboarding`, and two
one-per-company registers in `records/inventory/`: `saas-inventory` (INV-SAAS)
and `people` (INV-PEOPLE).
Use INV-PEOPLE to turn names of internal people in transcripts ("민지:") into handles;
if an internal name is not there, ask instead of guessing. External people (a
customer's staff, partners, investors) are not in INV-PEOPLE: write them as the
source does, `이름 (직함)`, and never turn them into handles.
Ids look like `MTG-20261207-01`, `EXT-20261203-01`, `DEC-0007`, `ONB-20270104-dohyun`.

## How to write a document

```bash
python3 scripts/new.py meeting --title "주간 회의" --owner @minji --date 2026-12-07
# fill every {{placeholder}} in the printed file; delete optional lines you do not need
python3 scripts/validate.py records/        # or the single file
```

- Do not invent ids. Use `new.py`, and refer to other documents by id.
- `--date` (and the `date` field) is the day the thing happened: meeting day,
  the day a decision was first recorded, first or last work day.
  It also goes into date-based ids, so pass the meeting day for minutes, not today.
- Delete the `<!-- 작성 규칙 -->` comments once the document is filled.
- In inventory tables, renewal columns hold `YYYY-MM-DD` for yearly or fixed-date
  renewals (a note may follow, e.g. `2027-03-15 (연 결제)`), or `매월 N일` for monthly billing.
- Action items use exactly `- [ ] 할 일 (@담당, ~YYYY-MM-DD)`.
- Quote frontmatter values that start with `@` or `{`.
- Write only what the source material says. Mark guesses with `(확인 필요)`.
- A decision gets its own `decision` document; the meeting lists its id.
- To change a decision, write a new one: `supersedes` replaces it whole, `amends` changes a
  part (use `amends` when unsure). Never rewrite an accepted one.

## Done means

`python3 scripts/validate.py` prints `ok`, and you told the person which
documents you created and which need their review.

## Working on this repo itself

- Tests: `python3 -m unittest discover -s tests`
- Changing a schema means changing its template, examples, and tests in the same PR.
- `README.md` is for people; keep agent instructions here.
