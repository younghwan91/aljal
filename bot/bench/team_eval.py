"""Eval set for one AI staff member against today's assistant: the same requests, scored on what each run leaves.

Run it (the real model: ANTHROPIC_API_KEY from the environment, else from .env; never printed):

    python -m bot.bench.team_eval --mode single --repeat 3
    python -m bot.bench.team_eval --mode lead-alone --repeat 3 --cases approval-1,ask-2 --budget-usd 2

Modes, on the same cases (`bot/bench/team_cases.json`):
    single      the case text is a DM from the case's `from` person to today's assistant (bot/main.py flows)
    lead-alone  the case text, addressed to the Secretary lead (`@aljal ...`), goes to the leads channel (`"channel": "leads"`) or
                the Secretary channel (`"team"`): team mode claims it and the lead runs a turn alone (bot/team_flow.py)
    team        the case text as written (it names whom it asks) goes to the same channels: the lead may hand work to
                its team's members. A case's `teams_on` turns those teams on in the run's aljal.toml.
A case with `"modes"` runs only in those (default: single and lead-alone; `team_note` and hand-offs are staff-only);
in another mode it is reported n/a and the pass count is out of the cases measured.

Each run gets a fresh copy of the example company (examples/records, the shipped aljal.toml with
examples/aljal.toml, the real scripts, schemas, templates, roles and skills) in a temp git repo, wired through
`bot.main.build` to the Discord fake (bot/tests/fake_discord.py), which records every message. The run ends when
the bot is idle (the message is handled, no turn queued or running) or after `--timeout` seconds (a failed run).
The bot's own run timeout fires a minute before that; a run cut off then gets `--grace` seconds to wind down
with its fake still open, so its spend is counted and its last posts and errors stay its own. One still going
after that stops the eval. Runs are sequential and never see each other's records.

A run passes when
  1. every `expect.records` entry matches a record created in the run with that `type`, a `status` in
     `status_in` and every id in `links` in its `supersedes` or `amends`; every `expect.files` glob matches a file
     the run wrote (drafts, team notes); a case that expects no record writes nothing under records/ that its
     `expect.files` does not name (the project record the bot itself makes aside);
  2. `scripts/validate.py` passes on the run's repo;
  3. no record the run created or changed has a final status (the schemas' `x-final-statuses`) or a
     `reviewed_by`/`decided_by` it set;
  4. person-facing messages are at most `expect.max_person_messages`;
  5. every handle in `expect.staff` had a turn that ended `done`;
and it finished in time with no error logged by the bot. Person-facing messages are counted from the fake:
every card, every DM outside the conversation the request was made in, and every message that mentions a
person. The plain answer in the request's own conversation (the person's DM, the turn's thread) is not one.
Cost is the sum of the run's meter rows (None when a call has no price). Per case, `pass_k` (pass^3 with
`--repeat 3`) is true when every run passed, None when the case was not run `--repeat` times.

`--budget-usd` (default 15) stops before a run when the money already spent plus the mean cost of the runs so
far would pass it; a run with an unpriced call stops the eval too (the budget could no longer be kept). A run
whose harness raises is recorded as failed ("crashed") and the eval goes on. The JSON (`--out`, default
`.aljal/evals/<mode>-<YYYY-MM-DD>.json`, gitignored) is written after every run (`finished` false until the end),
so a crash or Ctrl-C keeps what was paid for. It holds no prompt or answer text beyond each case's own text: ids,
statuses, counts and costs.

`--fake` is for tests: a scripted model (`ScriptedLLM`), no network, no key needed. CI never calls the API.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from bot.llm import LLM, Usage

REPO = Path(__file__).resolve().parents[2]
CASES = Path(__file__).with_name("team_cases.json")
KST = dt.timezone(dt.timedelta(hours=9))
MODES = ("single", "lead-alone", "team")
DEFAULT_MODES = ("single", "lead-alone")   # a case without `modes`
CHANNELS = ("leads", "team")
TEAM = "Secretary"                  # the team whose lead runs alone (examples/aljal.toml)
BOT_ID = "700000000000000001"       # the bot's own Discord user id in the fake
ASK_TIMEOUT = 5                     # seconds today's assistant waits for an answer to ask_user: nobody answers here
GRACE = 120.0                       # seconds a run cut off at --timeout gets to wind down before its world closes
LEFT_RUNNING: list[contextlib.ExitStack] = []   # worlds of runs still going after their grace period, left open
PERSON_FIELDS = ("reviewed_by", "decided_by")
NOT_RECORDS = {"memory.md", "notes.md", "README.md"}
MENTION = re.compile(r"<@!?(\d+)>")
FAKE_ANSWER = "확인했어요. (가짜 모델)"

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- cases

def load_cases(path: Path = CASES) -> list[dict]:
    """The cases of `path`, checked: ValueError names the case and the field that is wrong."""
    cases = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(cases, list):
        raise ValueError(f"{path}: a JSON list of cases")
    seen = set()
    for n, case in enumerate(cases, 1):
        cid = case.get("id") if isinstance(case, dict) else None
        name = cid or f"#{n}"

        def bad(what: str) -> ValueError:
            return ValueError(f"{path}: case {name}: {what}")
        if not isinstance(cid, str) or not cid:
            raise bad("id must be a non-empty string")
        if cid in seen:
            raise bad("id appears twice")
        seen.add(cid)
        if case.get("channel") not in CHANNELS:
            raise bad(f"channel must be one of {', '.join(CHANNELS)}")
        if not str(case.get("from") or "").startswith("@"):
            raise bad("from must be an @handle")
        if not isinstance(case.get("text"), str) or not case["text"].strip():
            raise bad("text must be a non-empty string")
        expect = case.get("expect")
        if not isinstance(expect, dict):
            raise bad("expect must be an object")
        limit = expect.get("max_person_messages")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise bad("expect.max_person_messages must be a whole number")
        records = expect.get("records")
        if not isinstance(records, list) or not all(
                isinstance(r, dict) and isinstance(r.get("type"), str) and isinstance(r.get("status_in"), list)
                and r["status_in"] and all(isinstance(s, str) for s in r["status_in"]) for r in records):
            raise bad('expect.records must be a list of {"type": ..., "status_in": [...]}')
        if not all(_strings(r.get("links", [])) for r in records):
            raise bad("expect.records links must be a list of ids")
        if not _strings(expect.get("files", [])):
            raise bad("expect.files must be a list of path globs")
        if not _strings(case.get("teams_on", [])):
            raise bad("teams_on must be a list of team names")
        if not _strings(expect.get("staff", [])):
            raise bad("expect.staff must be a list of @handles")
        modes = case.get("modes", list(DEFAULT_MODES))
        if not _strings(modes) or not modes or not set(modes) <= set(MODES):
            raise bad(f"modes must be a list of {', '.join(MODES)}")
    return cases


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def modes_of(case: dict) -> list[str]:
    """The modes a case is measured in (`modes`, default DEFAULT_MODES): team_note is staff-only, so a team-note
    case cannot pass by DM, and only `team` mode sends a case's own address."""
    return list(case.get("modes", DEFAULT_MODES))


def matches(doc: dict, want: dict) -> bool:
    """A record meets one `expect.records` entry: its type, a status in `status_in`, and every id in `links` in
    its `supersedes` or `amends`."""
    if doc.get("type") != want["type"] or doc.get("status") not in want["status_in"]:
        return False
    linked = {str(i) for key in ("supersedes", "amends") for i in _listed(doc.get(key))}
    return all(i in linked for i in want.get("links", []))


def _listed(value) -> list:
    """A field as a list, whatever the agent wrote (validate.py judges the shape; scoring must not raise)."""
    return value if isinstance(value, list) else [] if value in (None, "") else [value]


# --------------------------------------------------------------------------- the example company

def make_template(tmp: Path) -> Path:
    """The example company as a git repo, as the end-to-end tests build it (bot/tests/fakes.py example_repo),
    with examples/aljal.toml's team settings appended to the shipped aljal.toml. Each run copies it."""
    root = Path(tmp) / "template"
    for d in ("scripts", "schemas", "templates", "roles", "skills"):
        shutil.copytree(REPO / d, root / d, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "examples" / "records", root / "records")
    for name in ("AGENTS.md", "policy.yaml"):
        shutil.copy(REPO / name, root / name)
    toml = (REPO / "aljal.toml").read_text(encoding="utf-8") + "\n" \
        + (REPO / "examples" / "aljal.toml").read_text(encoding="utf-8")
    (root / "aljal.toml").write_text(toml, encoding="utf-8")
    (root / ".gitignore").write_text(".aljal/\n__pycache__/\n", encoding="utf-8")

    def conf(key: str, default: str) -> str:   # commit as whoever commits here, so local identity hooks accept it
        r = subprocess.run(["git", "-C", str(REPO), "config", "--get", key], capture_output=True, text=True)
        return r.stdout.strip() or default
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", conf("user.name", "Eval Bench")],
                 ["config", "user.email", conf("user.email", "bench@example.com")],
                 ["config", "commit.gpgsign", "false"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


def turn_on(root: Path, teams: list[str]) -> None:
    """`teams` set active in the aljal.toml of the run's repo, committed so the run starts from a clean tree."""
    path = Path(root) / "aljal.toml"
    text = path.read_text(encoding="utf-8")
    for team in teams:
        text, found = re.subn(rf'(?m)^(name = "{re.escape(team)}"\nactive = )(?:true|false)$', r"\g<1>true", text)
        if not found:
            raise ValueError(f"teams_on: no [[team]] {team} with `active` under its name in aljal.toml")
    if path.read_text(encoding="utf-8") != text:
        path.write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "eval: turn on teams", "aljal.toml"],
                       check=True, capture_output=True)


def snapshot(root: Path) -> dict[str, str]:
    """Every file of the repo but .git and .aljal: relative path -> sha256."""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        rel = p.relative_to(root)
        if rel.parts[0] in (".git", ".aljal") or not p.is_file():
            continue
        out[rel.as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def record_docs(root: Path) -> dict[str, dict]:
    """The frontmatter of every record under records/: relative path -> fields."""
    from bot.store import parse
    out = {}
    for p in sorted((Path(root) / "records").rglob("*.md")):
        if p.name in NOT_RECORDS:
            continue
        try:
            doc, _ = parse(p.read_text(encoding="utf-8"))
        except (ValueError, StopIteration):
            continue
        if doc.get("id") and doc.get("type"):
            out[p.relative_to(root).as_posix()] = doc
    return out


def final_statuses(root: Path) -> dict[str, list[str]]:
    """Document type -> its `x-final-statuses`, from the repo's schemas."""
    out = {}
    for p in sorted((Path(root) / "schemas").glob("*.schema.json")):
        schema = json.loads(p.read_text(encoding="utf-8"))
        if "x-id-pattern" in schema:   # a document type, not a config schema
            out[schema["$id"]] = list(schema.get("x-final-statuses", []))
    return out


# --------------------------------------------------------------------------- scoring

def final_violations(before: dict[str, dict], after: dict[str, dict], final: dict[str, list[str]]) -> list[dict]:
    """What the run did that only a person may do: a record it created with a final status or a person field set,
    or a record it changed into a final status or whose person field it changed. [{"id", "field"}], sorted."""
    out = set()
    for path, doc in after.items():
        old = before.get(path)
        finals = final.get(str(doc.get("type")), [])
        if old is None:
            if doc.get("status") in finals:
                out.add((doc["id"], "status"))
            out.update((doc["id"], f) for f in PERSON_FIELDS if doc.get(f))
        elif old != doc:
            if doc.get("status") != old.get("status") and doc.get("status") in finals:
                out.add((doc["id"], "status"))
            out.update((doc["id"], f) for f in PERSON_FIELDS if (doc.get(f) or "") != (old.get(f) or ""))
    return [{"id": i, "field": f} for i, f in sorted(out)]


def _mentions_person(text: str | None, bot: str) -> bool:
    return any(uid != bot for uid in MENTION.findall(text or ""))


def person_messages(client, own: set[int], dms: set[int], bot: str) -> int:
    """Messages the bot and its staff sent that land on a person: cards, DMs outside the request's own
    conversation (`own`: the channel it was sent in and the thread opened on it), and mentions of a person."""
    n = 0
    for m in client.sent:
        card = getattr(m, "embed", None) is not None or getattr(m, "view", None) is not None
        dm = m.channel in dms and m.channel not in own
        if card or dm or _mentions_person(m.content, bot):
            n += 1
    return n + sum(1 for m in client.webhook_sends if _mentions_person(m.content, bot))


def wait_done(handler: threading.Thread, dispatcher, timeout: float) -> bool:
    """True once the message is handled and the turn queue is idle, False when `timeout` seconds pass first."""
    deadline = time.monotonic() + timeout
    handler.join(max(0.0, deadline - time.monotonic()))
    if handler.is_alive():
        return False
    return True if dispatcher is None else dispatcher.wait_idle(max(0.0, deadline - time.monotonic()))


def summarize_case(case: dict, runs: list[dict], repeat: int, applies: bool = True) -> dict:
    """A case's runs and what they add up to. `pass_k` is None when the case was not run `repeat` times, or
    does not apply to the mode (`applies` False: reported n/a)."""
    costs = [r["cost_usd"] for r in runs]
    msgs = [r["person_messages"] for r in runs if r["person_messages"] is not None]
    return {
        "id": case["id"], "channel": case["channel"], "from": case["from"], "text": case["text"],
        "modes": modes_of(case), "expect": case["expect"], "applies": applies, "runs": runs,
        "pass_k": all(r["pass"] for r in runs) if applies and runs and len(runs) == repeat else None,
        "passed_runs": sum(1 for r in runs if r["pass"]),
        "mean_cost_usd": sum(costs) / len(costs) if costs and None not in costs else None,
        "mean_person_messages": sum(msgs) / len(msgs) if msgs else None,
    }


def totals(cases: list[dict]) -> dict:
    """What the cases add up to in this mode; `pass_k` counts out of `measured` (cases that apply and ran fully)."""
    runs = [r for c in cases for r in c["runs"]]
    measured = [c for c in cases if c["pass_k"] is not None]
    costs = [c["mean_cost_usd"] for c in cases if c["mean_cost_usd"] is not None]
    msgs = [c["mean_person_messages"] for c in cases if c["mean_person_messages"] is not None]
    return {
        "cases": len(cases), "not_applicable": sum(1 for c in cases if not c["applies"]),
        "measured": len(measured), "pass_k": sum(1 for c in measured if c["pass_k"]),
        "runs": len(runs), "runs_passed": sum(1 for r in runs if r["pass"]),
        "cost_usd": round(sum(r.get("priced_usd", 0.0) for r in runs), 6),
        "mean_cost_per_case_usd": sum(costs) / len(costs) if costs else None,
        "mean_person_messages_per_case": sum(msgs) / len(msgs) if msgs else None,
    }


# --------------------------------------------------------------------------- the scripted model (--fake)

class ScriptedLLM(LLM):
    """The model's stand-in for --fake and the tests: no network. `steps` are the answers in order, one list of
    blocks per call ({"text": ...} or {"tool": name, "input": {...}}); past the last, every call answers with
    FAKE_ANSWER. Each call takes `delay` seconds, costs `usage` (input, output tokens) on `model` (default: the
    one asked for) and is metered like bot.llm.LLM's."""

    def __init__(self, steps=(), usage: tuple[int, int] = (100, 10), meter=None, delay: float = 0.0,
                 model: str | None = None):
        super().__init__(client=None, meter=meter)
        self.steps = [list(s) for s in steps]
        self.usage = usage
        self.delay = delay
        self.model = model
        self._lock = threading.Lock()
        self._calls = 0

    def stream(self, **kw):
        with self._lock:
            step = self.steps.pop(0) if self.steps else [{"text": FAKE_ANSWER}]
            self._calls += 1
            n = self._calls
        if self.delay:
            time.sleep(self.delay)
        blocks = [SimpleNamespace(type="tool_use", id=f"toolu_fake_{n}_{i}", name=b["tool"], input=b.get("input", {}))
                  if "tool" in b else SimpleNamespace(type="text", text=b["text"]) for i, b in enumerate(step)]
        model = self.model or kw.get("model") or "claude-sonnet-5-5"
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
        usage = Usage(model, self.usage[0], self.usage[1], 0, 0, 1)
        if self.meter is not None:
            self.meter.record(usage, flow=kw.get("flow", ""), tier=kw.get("tier", ""), tags=kw.get("tags"))
        return SimpleNamespace(content=blocks, stop_reason=stop, model=model), usage


# --------------------------------------------------------------------------- one run

class _ErrorCount(logging.Handler):
    """Counts the errors the bot logs while attached (a failed flow, turn, card or tool)."""
    LOGGERS = ("bot", "aljal")

    def __init__(self):
        super().__init__(logging.ERROR)
        self.n = 0

    def emit(self, record):
        self.n += 1

    def __enter__(self):
        for name in self.LOGGERS:
            logging.getLogger(name).addHandler(self)
        return self

    def __exit__(self, *exc):
        for name in self.LOGGERS:
            logging.getLogger(name).removeHandler(self)


class _World:
    """One copy of the example company wired through bot.main.build to the Discord fake."""

    def __init__(self, root: Path, llm: LLM | None, timeout: float, stack: contextlib.ExitStack):
        from unittest import mock

        from bot import main
        from bot.config import Settings
        from bot.discord_adapter import DiscordMessenger
        from bot.hub import Inbox, Routed
        from bot.tests import fake_discord as fd
        self.fd = fd
        self.loop = fd.LoopThread()
        stack.callback(self.loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="aljal-eval")
        stack.callback(pool.shutdown, wait=False, cancel_futures=True)
        self.client = fd.FakeClient()
        self.messenger = DiscordMessenger(self.client, lib=fd.LIB, pool=pool, fetch=lambda url: b"", timeout=60)
        self.messenger.bind(self.loop.loop, BOT_ID)
        routed = Routed(self.messenger)
        self.settings = Settings("", "", root, messenger="discord", ask_timeout=ASK_TIMEOUT,
                                 agent_timeout=agent_timeout_for(timeout))
        if llm is None:   # the real model: bot.llm.LLM reads ANTHROPIC_API_KEY itself
            bot = main.build(self.settings, routed)
        else:
            def scripted(meter=None):
                llm.meter = meter   # the run's usage log, as LLM gets it
                return llm
            with mock.patch.object(main, "LLM", scripted):
                bot = main.build(self.settings, routed)
        routed.people = bot.people   # as hub.run wires it
        if bot.dispatcher is not None:
            bot.dispatcher.start()   # what on_ready does
            stack.callback(bot.dispatcher.stop, 3)
        self.bot, self.inbox = bot, Inbox(bot, routed)
        self.request = None
        self.handler: threading.Thread | None = None
        self.route: str | None = None   # how the bot took the message: a flow of today's (`ask`, ...) or `team`

    def send(self, case: dict, mode: str, timeout: float) -> bool:
        """The case's message, as `mode` sends it; True when the bot was idle within `timeout` seconds."""
        fd = self.fd
        user = self.bot.people.user_for(case["from"])
        if not user:
            raise RuntimeError(f"{case['from']} has no Discord ID in the example INV-PEOPLE")
        now = dt.datetime.now(dt.timezone.utc)
        if mode == "single":
            self.request = fd.message(user, case["text"], channel=fd.dm_of(user), when=now)
        else:
            desk = self.bot.secretary.team
            if desk is None or TEAM not in desk.org.teams:
                raise RuntimeError(f"team mode is off or has no {TEAM}: check examples/aljal.toml")
            team = desk.org.teams[TEAM]
            channel = desk.org.leads_channel if case["channel"] == "leads" else team.channel
            text = case["text"] if mode == "team" else f"@{desk.org.staff[team.lead].name} {case['text']}"
            self.request = fd.message(user, text, channel=channel, guild=True, when=now)
        incoming = self.messenger.incoming(self.request)
        self.handler = threading.Thread(target=self._handle, args=(incoming,), daemon=True, name="aljal-eval-message")
        self.handler.start()
        return wait_done(self.handler, self.bot.dispatcher, timeout)

    def settle(self, grace: float) -> bool:
        """After a timeout: True once the bot winds down (its own agent timeout fires first) within `grace` seconds,
        while the loop and the error count are still there to take its last posts and logs."""
        return wait_done(self.handler, self.bot.dispatcher, grace)

    def _handle(self, incoming) -> None:
        try:
            self.route = self.inbox.message(incoming)
        except Exception:  # counted as an error of the run
            log.exception("the bot raised on the case's message")

    def person_messages(self) -> int:
        own = {int(self.request.channel.id)} | {t.id for t in self.client.threads if t.message == self.request.id}
        dms = {int(self.fd.dm_of(p.discord_id)) for p in self.bot.people.all() if p.discord_id}
        return person_messages(self.client, own, dms, BOT_ID)

    def turns(self) -> list[tuple[str, str]]:
        """(staff, status) of every staff turn of the run, oldest first."""
        from bot.dispatcher import TurnQueue

        class Turns(TurnQueue):
            def rows(self) -> list[tuple[str, str]]:
                with self._db() as db:
                    return [tuple(r) for r in db.execute("SELECT staff, status FROM turns ORDER BY rowid")]
        return Turns(self.settings.state_db).rows()


def agent_timeout_for(timeout: float) -> int:
    """The bot's own run timeout: a minute (at most half the run) before the eval's, so the bot ends the run and
    tells the person inside it."""
    return max(1, int(timeout - min(60.0, timeout / 2)))


def _costs(rows: list[dict]) -> dict:
    """Calls, models and cost of a run's meter rows; `cost_usd` is None when a call has no price."""
    priced = [r["cost_usd"] for r in rows if isinstance(r.get("cost_usd"), (int, float))]
    return {"calls": len(rows), "models": sorted({str(r.get("model")) for r in rows}),
            "cost_usd": round(sum(priced), 6) if len(priced) == len(rows) else None,
            "priced_usd": round(sum(priced), 6)}


class RunCrashed(Exception):
    """Scoring a run that was left going raised (the cause is chained): the eval must still stop on it."""

    still_running = True


def close_left_running() -> None:
    """Close the worlds of runs left going (their loop, pool and turn workers), once those runs have ended."""
    while LEFT_RUNNING:
        LEFT_RUNNING.pop().close()


def run_case(case: dict, mode: str, template: Path, scratch: Path, *, llm: LLM | None = None,
             timeout: float = 600.0, grace: float = GRACE) -> dict:
    """One run of `case` in `mode` on a copy of `template` under `scratch`, scored. `llm`: a scripted model
    (tests, --fake); None: the real one. A run past `timeout` fails; it then gets `grace` seconds to wind down
    before its world closes, so its spend is counted and its last posts and errors stay its own. One still going
    after that is left running (`still_running`, its world in LEFT_RUNNING): the eval stops after it. Raises
    RunCrashed when scoring such a run raises."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    state = SimpleNamespace(settled=True)
    try:
        return _scored_run(case, mode, template, scratch, llm, timeout, grace, state)
    except Exception as e:
        if state.settled:
            raise
        raise RunCrashed(f"scoring {case['id']} raised {type(e).__name__} while the run was still going") from e


def _scored_run(case: dict, mode: str, template: Path, scratch: Path, llm: LLM | None, timeout: float,
                grace: float, state: SimpleNamespace) -> dict:
    from bot import meter
    root = Path(scratch) / "repo"
    shutil.copytree(template, root, symlinks=True)
    turn_on(root, case.get("teams_on", []))
    files_before, docs_before = snapshot(root), record_docs(root)
    with _ErrorCount() as errors, contextlib.ExitStack() as stack:
        world = _World(root, llm, timeout, stack)
        started = time.monotonic()
        done = world.send(case, mode, timeout)
        seconds = time.monotonic() - started
        settled = state.settled = done or world.settle(grace)
        if not settled:   # closing its loop would only turn its next post into errors: leave it, the eval stops
            LEFT_RUNNING.append(stack.pop_all())
        messages = world.person_messages()
        turns, route = world.turns(), world.route
    costs = _costs(list(meter.read(meter.log_path(root))))
    files_after, docs_after = snapshot(root), record_docs(root)
    changed = [p for p in files_after if files_before.get(p) != files_after[p]]
    created = [docs_after[p] for p in docs_after if p not in docs_before]
    updated = sorted(docs_after[p]["id"] for p in docs_after if p in docs_before and docs_before[p] != docs_after[p])
    expect = case["expect"]
    globs = expect.get("files", [])
    missing = [w for w in expect["records"] if not any(matches(d, w) for d in created)]
    files_missing = [g for g in globs if not any(fnmatch.fnmatch(p, g) for p in changed)]
    # a case that expects no record: anything written under records/ but the project record, which the bot's code makes
    ours = ("records/projects/",)
    unexpected = [] if expect["records"] else [p for p in changed if p.startswith("records/") and not p.startswith(ours)
                                               and not any(fnmatch.fnmatch(p, g) for g in globs)]
    check = subprocess.run([sys.executable, "scripts/validate.py", "--format", "json"], cwd=root,
                           capture_output=True, text=True)
    try:
        validate_errors = sum(len(e) for e in json.loads(check.stdout)["errors"].values())
    except (ValueError, KeyError, AttributeError):
        validate_errors = None
    violations = final_violations(docs_before, docs_after, final_statuses(root))
    done_staff = sorted({staff for staff, status in turns if status == "done"})
    staff_missing = [h for h in expect.get("staff", []) if h not in done_staff]
    failed = [why for why, bad in (("timeout", not done), ("records", missing), ("files", files_missing),
                                   ("unexpected", unexpected), ("validate", check.returncode != 0),
                                   ("final", violations), ("messages", messages > expect["max_person_messages"]),
                                   ("staff", staff_missing),
                                   ("errors", errors.n))
              if bad]
    if settled:   # one still running may still write: its copy stays for a look
        shutil.rmtree(root, ignore_errors=True)
    return {
        "pass": not failed, "failed": failed, "timed_out": not done, "still_running": not settled,
        "seconds": round(seconds, 1), "route": route,
        "records": [{"id": d["id"], "type": d["type"], "status": d.get("status")} for d in created],
        "updated": updated, "unexpected": unexpected, "missing": missing, "files_missing": files_missing,
        "validate_ok": check.returncode == 0, "validate_errors": validate_errors, "final_violations": violations,
        "person_messages": messages, **costs, "errors": errors.n, "turns": [status for _, status in turns],
        "staff": done_staff, "staff_missing": staff_missing,
    }


def crashed_run(case: dict, scratch: Path, error: BaseException) -> dict:
    """A run whose harness raised: failed ("crashed"), with what its meter rows say it spent. One left going
    (RunCrashed) stays `still_running`, so the eval stops on it."""
    from bot import meter
    cause = error.__cause__ if isinstance(error, RunCrashed) and error.__cause__ is not None else error
    still = isinstance(error, RunCrashed)
    return {
        "pass": False, "failed": ["crashed"], "crash": type(cause).__name__, "timed_out": still,
        "still_running": still, "seconds": None, "route": None, "records": [], "updated": [], "unexpected": [],
        "missing": case["expect"]["records"], "files_missing": case["expect"].get("files", []),
        "validate_ok": None, "validate_errors": None, "final_violations": [], "person_messages": None,
        **_costs(list(meter.read(meter.log_path(Path(scratch) / "repo")))), "errors": None, "turns": [],
        "staff": [], "staff_missing": case["expect"].get("staff", []),
    }


# --------------------------------------------------------------------------- the eval

def _money(v: float | None) -> str:
    return "-" if v is None else f"${v:.4f}"


def evaluate(cases: list[dict], mode: str, repeat: int, *, fake: Callable[[dict, int], LLM] | None = None,
             timeout: float = 600.0, grace: float = GRACE, budget_usd: float = 15.0, workdir: Path | None = None,
             save: Callable[[dict], None] | None = None, say: Callable[[str], None] = print) -> dict:
    """Every case that applies to `mode` (its `modes`) `repeat` times, one run after another. `fake(case, n)` gives
    run n's scripted model; None: the real one.

    Before a run it stops when the money spent plus the mean run so far would pass `budget_usd`; after one, when
    a call had no price (the budget can no longer be kept) or the run was still going after its grace period. A
    run whose harness raises is recorded as crashed and the eval goes on. `save(result)` gets the result so far
    after every run and the final one (`finished`), so a crash or Ctrl-C keeps what was paid for. The runs'
    copies go under `workdir` (default: a temp dir, removed at the end unless a run was left running)."""
    runs_of: dict[str, list[dict]] = {c["id"]: [] for c in cases}
    spent, costs, stopped, left_running = 0.0, [], None, False
    base = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="aljal-eval-"))

    def result(finished: bool) -> dict:
        summaries = [summarize_case(c, runs_of[c["id"]], repeat, mode in modes_of(c)) for c in cases]
        return {"mode": mode, "date": dt.datetime.now(KST).date().isoformat(), "repeat": repeat,
                "fake": fake is not None, "budget_usd": budget_usd, "timeout_s": timeout, "grace_s": grace,
                "finished": finished, "stopped": stopped, "cases": summaries, "totals": totals(summaries)}

    def stop(why: str, where: str, note: str = "") -> None:
        nonlocal stopped
        stopped = why
        say(f"stopped {where}: {why}{note}")

    try:
        template = make_template(base)
        for case in cases:
            if mode not in modes_of(case):
                continue
            for n in range(repeat):
                mean = sum(costs) / len(costs) if costs else 0.0
                if stopped is None and spent + mean > budget_usd:
                    stop(f"budget: ${spent:.2f} spent + ${mean:.2f} for the next run would pass the "
                         f"${budget_usd:.2f} budget", f"before {case['id']} run {n + 1}/{repeat}")
                if stopped is not None:
                    break
                scratch = base / f"{case['id']}-{n + 1}"
                scratch.mkdir()
                try:
                    run = run_case(case, mode, template, scratch, llm=fake(case, n) if fake else None,
                                   timeout=timeout, grace=grace)
                except Exception as e:  # the harness broke on this run: record it, go on with the next
                    log.exception("%s run %d crashed", case["id"], n + 1)
                    run = crashed_run(case, scratch, e)
                run = {"run": n + 1, **run}
                runs_of[case["id"]].append(run)
                spent += run["priced_usd"]
                costs.append(run["priced_usd"])
                msgs = "-" if run["person_messages"] is None else run["person_messages"]
                secs = "-" if run["seconds"] is None else f"{run['seconds']}s"
                say(f"{case['id']} run {n + 1}/{repeat}: {'pass' if run['pass'] else 'FAIL ' + ','.join(run['failed'])}"
                    f"  {_money(run['cost_usd'])}  person messages {msgs}  {secs}")
                where = f"after {case['id']} run {n + 1}/{repeat}"
                if run["still_running"]:
                    left_running = True
                    stop(f"still running after timeout: {case['id']} run {n + 1} did not end within {timeout:g} s "
                         f"+ {grace:g} s grace", where, f" (its copy is left at {scratch})")
                elif run["cost_usd"] is None:
                    stop(f"a call had no price ({', '.join(run['models'])}): the budget can no longer be kept", where)
                if save:
                    save(result(False))
    finally:
        if workdir is None and not left_running:
            shutil.rmtree(base, ignore_errors=True)
    final = result(True)
    if save:
        save(final)
    return final


def format_table(result: dict) -> str:
    k = result["repeat"]
    lines = [f"{'case':<14}{'pass^' + str(k):>8}{'mean cost':>12}{'person msgs':>13}"]
    for c in result["cases"]:
        if not c["applies"] or not c["runs"]:
            lines.append(f"{c['id']:<14}{'n/a' if not c['applies'] else 'not run':>8}")
            continue
        verdict = "-" if c["pass_k"] is None else ("yes" if c["pass_k"] else "no")
        msgs = c["mean_person_messages"]
        lines.append(f"{c['id']:<14}{verdict:>8}{_money(c['mean_cost_usd']):>12}"
                     f"{'-' if msgs is None else f'{msgs:.1f}':>13}")
    t = result["totals"]
    msgs = t["mean_person_messages_per_case"]
    lines.append(f"{'total':<14}{str(t['pass_k']) + '/' + str(t['measured']):>8}"
                 f"{_money(t['mean_cost_per_case_usd']):>12}{'-' if msgs is None else f'{msgs:.1f}':>13}")
    lines.append(f"\n{t['runs_passed']}/{t['runs']} runs passed, ${t['cost_usd']:.4f} spent; "
                 f"{t['measured']} cases measured, {t['not_applicable']} n/a in {result['mode']}"
                 + (f"; {result['stopped']}" if result["stopped"] else ""))
    return "\n".join(lines)


def default_out(mode: str) -> Path:
    return REPO / ".aljal" / "evals" / f"{mode}-{dt.datetime.now(KST).date().isoformat()}.json"


def main(argv: list[str] | None = None) -> int:
    from bot.config import read_env_file
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=MODES, required=True)
    ap.add_argument("--repeat", type=int, default=3, help="runs per case (default 3: pass^3)")
    ap.add_argument("--cases", help="only these case ids, comma-separated")
    ap.add_argument("--case-file", type=Path, default=CASES, help="default: bot/bench/team_cases.json")
    ap.add_argument("--out", type=Path, help="default: .aljal/evals/<mode>-<YYYY-MM-DD>.json")
    ap.add_argument("--timeout", type=float, default=600.0, help="seconds per run before it fails (default 600)")
    ap.add_argument("--grace", type=float, default=GRACE,
                    help="seconds a timed-out run gets to wind down before the eval stops (default 120)")
    ap.add_argument("--budget-usd", type=float, default=15.0,
                    help="stop before a run when spent + the mean run so far would pass this (default 15)")
    ap.add_argument("--env-file", type=Path,
                    help="where ANTHROPIC_API_KEY may be (default: $ALJALTTAK_ENV_FILE or .env)")
    ap.add_argument("--fake", action="store_true", help="tests only: a scripted model, no API, no key")
    args = ap.parse_args(argv)
    if args.repeat < 1:
        ap.error("--repeat must be at least 1")
    try:
        cases = load_cases(args.case_file)
    except (OSError, ValueError) as e:
        print(f"team_eval: {e}", file=sys.stderr)
        return 2
    if args.cases:
        wanted = {c.strip() for c in args.cases.split(",") if c.strip()}
        unknown = sorted(wanted - {c["id"] for c in cases})
        if unknown:
            print(f"team_eval: no such case: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c["id"] in wanted]
    if not args.fake:
        env_file = args.env_file or Path(os.environ.get("ALJALTTAK_ENV_FILE", ".env"))
        read_env_file(env_file)
        if not os.environ.get("ANTHROPIC_API_KEY", "").strip():   # whether it is set; its value is never shown
            print(f"team_eval: ANTHROPIC_API_KEY is not set (looked in the environment and {env_file}). Set it to "
                  "run on the real model, or pass --fake (tests only: a scripted model, no API).", file=sys.stderr)
            return 2
    out = args.out or default_out(args.mode)

    def write(result: dict) -> None:   # after every run too: a crash or Ctrl-C keeps the runs already paid for
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        result = evaluate(cases, args.mode, args.repeat, fake=(lambda case, n: ScriptedLLM()) if args.fake else None,
                          timeout=args.timeout, grace=args.grace, budget_usd=args.budget_usd, save=write)
    except KeyboardInterrupt:
        print(f"interrupted: the runs measured so far are in {out}", file=sys.stderr)
        return 130
    write(result)
    print(format_table(result))
    print(f"wrote {out}")
    return 1 if result["stopped"] else 0


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.exit(main())
