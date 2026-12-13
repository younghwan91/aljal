# v2 step 9 part 1: performance regression check (CI) and live smoke script

Done when: `python -m bot.bench.perf` passes locally and in a separate CI job under 2 minutes, fails with a readable
table when a flow or memory is over budget, and `scripts/smoke_live.py` refuses to run without a key.

## Tasks

1. `bot/bench/perf.py`: fake messenger (timestamps every call), fake agent (runs a scripted behaviour on the real
   Toolbox), a `World` that wires Secretary, Actions and Scheduler on a fresh copy of `examples/records` in a temp git
   repo with the real scripts. Flows: receipt acknowledgement, morning brief, 내 할 일, a button click, receipt write,
   search. Median of N timed runs after one warm-up; peak RSS from `resource`.
2. `bot/bench/budgets.json`: ceilings with the reasoning for each number in `notes`. Spec targets used as is
   (acknowledgement 1 s, L0 0.3 s, memory below 600 MB); write and search from the measured baseline with CI headroom.
3. `bot/tests/test_perf_budget.py`: compare and table logic, and that the checked-in budgets cover every flow and
   keep the spec targets.
4. `.github/workflows/validate.yml`: separate `perf` job (Python 3.11, 5 minute timeout).
5. `scripts/smoke_live.py`: five real flows with the user's own key, temp copy of examples, cost from the agent's
   usage, refuses without `ANTHROPIC_API_KEY`. Not run by CI or by the author.

## Interfaces used (keep stable)

`Secretary.on_message(Incoming)`, `Actions.on_click(Click)`, `Scheduler.morning_brief()`, `Toolbox.search(args)`,
`AgentRunner(settings, store, people, config, questions).run(prompt, ctx, model)` returning `AgentOutcome`
(`ok`, `text`, `created`, `updated`, `cost_usd`), `Messenger` subclass methods.
