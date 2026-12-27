"""Performance regression check: representative flows end to end through the core, no network.

Run it:  python -m bot.bench.perf           (prints the table, exits 1 when over budget)
         python -m bot.bench.perf --runs 9 --json   (more runs, machine-readable)

What it drives: the core's public entry points (Secretary.on_message, Actions.on_click, Scheduler.morning_brief,
Toolbox.search) with a fake messenger, a fake agent and a fake L1 runner (scripted answers), on a copy of `examples/records` in a temp git repo with the
real `scripts/`. Nothing leaves the process except the repo scripts it spawns (report.py, index.py, search.py ...).
Every flow runs on a fresh copy of the repo (cold index, empty state db), so the numbers are the worst case a
person meets after a restart, not a warm cache.

Budgets live in `bot/bench/budgets.json`; see its "notes" for how each was chosen.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import resource
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[2]
BUDGETS = Path(__file__).with_name("budgets.json")
KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 15, 8, 30, tzinfo=KST)   # a Tuesday, the morning-brief minute
IMAGE = b"\x89PNG fake receipt bytes"

JUN, MINJI = "U01EXAMPLE2", "U01EXAMPLE1"   # Slack IDs in examples/records/inventory/INV-PEOPLE.md


def rss_mb() -> float:
    """Peak resident set size of this process in MB (Linux reports KB, macOS bytes)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


# --------------------------------------------------------------------------- fakes

def _fake_messenger_class():
    from bot.messenger import Messenger, Sent

    class FakeMessenger(Messenger):
        """Records every call with the time it was made, so "acknowledged after X seconds" can be read off."""
        name, label, id_column = "slack", "Slack", "Slack ID"
        card_field = "slack_ts"

        def __init__(self):
            self.events: list[tuple[float, str]] = []
            self.files: dict[str, bytes] = {}   # file id -> bytes for download(); anything else is IMAGE
            self._n = 0

        def _log(self, what: str) -> None:
            self.events.append((time.perf_counter(), what))

        def _sent(self, channel: str) -> Sent:
            self._n += 1
            return Sent(channel, f"{1000 + self._n}.000100")

        def send_dm(self, user, content):
            self._log("dm")
            return self._sent("D" + user)

        def post(self, channel, content, reply_to=None):
            self._log("post")
            return self._sent(channel)

        def update(self, channel, message, card):
            self._log("update")

        def reply_private(self, click, text):
            self._log("private")

        def open_form(self, click, form):
            self._log("form")

        def react(self, channel, message, name="eyes"):
            self._log("react")

        def download(self, file):
            return self.files.get(file.id, IMAGE)

        def publish_home(self, user, card):
            self._log("home")

        def pin(self, channel, message):
            self._log("pin")

        def read_conversation(self, channel, conversation, limit=200):
            return []

        def read_channel(self, channel, since, limit=300):
            return []

    return FakeMessenger


class World:
    """One fresh copy of the example company wired to the core with fakes."""

    def __init__(self, template: Path, scratch: Path, agent_factory: Callable | None = None):
        """`agent_factory(settings, store, people, config, questions)` builds the agent; default: the fake one."""
        from bot.actions import Actions
        from bot.agent import PendingQuestions, Toolbox
        from bot.config import Settings, load_app_config
        from bot.main import Secretary
        from bot.people import People
        from bot.scheduler import Scheduler
        from bot.store import RecordStore, State

        self.root = scratch / "repo"
        shutil.copytree(template, self.root, symlinks=True)
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.messenger = _fake_messenger_class()()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)  # noqa: E731
        self.state = State(self.root / ".aljal" / "state.db")
        self.actions = Actions(self.store, self.people, self.messenger, self.state, config, clock=lambda: NOW)
        self.behaviour: Callable = lambda tb: None
        world = self

        class FakeAgent:
            """The model's stand-in: runs a scripted behaviour against the real toolbox, instantly."""
            def run(self, prompt, ctx, model=None):
                from bot.agent import AgentOutcome
                world.behaviour(Toolbox(world.store, world.people, config(), ctx, world.questions))
                return AgentOutcome(True, f"{ctx.flow} 끝", ctx.created, ctx.updated)

        from bot.l1 import L1Runner
        self.l1_answers: dict[str, dict] = {}   # flow -> the scripted L1 answer (validated into its shape)

        class FakeL1(L1Runner):
            """The model's stand-in for single structured-output calls: the scripted answer, instantly."""
            def run(self, flow, prompt, ctx, output, model=None):
                from bot.l1 import FAILED, L1Error
                if flow not in world.l1_answers:
                    raise L1Error(FAILED)
                return output.model_validate(world.l1_answers[flow])

        settings = Settings("xoxb-bench", "xapp-bench", self.root)
        self.settings = settings
        agent = agent_factory(settings, self.store, self.people, config, self.questions) if agent_factory \
            else FakeAgent()
        self.agent = agent
        self.l1 = L1Runner(settings) if agent_factory else FakeL1(settings)   # live runs use the real model for both
        self.secretary = Secretary(settings, self.store, self.people, self.messenger, agent, self.actions,
                                   self.questions, config, l1_runner=self.l1)
        self.scheduler = Scheduler(self.store, self.people, self.messenger, self.state, config, clock=lambda: NOW)

    def dm(self, text: str, user: str = JUN, files=(), mid: str = "1796605200.000100", mentions=()):
        from bot.messenger import Incoming
        return self.secretary.on_message(Incoming(user=user, channel="D" + user, id=mid, text=text, is_dm=True,
                                                  files=list(files), mentions=list(mentions),
                                                  time=NOW.timestamp()))


# --------------------------------------------------------------------------- flows
# Each flow gets a fresh World and returns the number of seconds it counts. Setup is not timed.

def flow_brief(w: World) -> float:
    t = time.perf_counter()
    sent = w.scheduler.morning_brief()
    spent = time.perf_counter() - t
    if sent < 1:
        raise RuntimeError("morning brief sent nothing; the example records or the clock changed")
    return spent


def flow_mywork(w: World) -> float:
    t = time.perf_counter()
    kind = w.dm("내 할 일")
    spent = time.perf_counter() - t
    if kind != "mywork":
        raise RuntimeError(f"'내 할 일' was routed to {kind!r}")
    return spent


def flow_click(w: World) -> float:
    from bot import cards
    from bot.messenger import Click
    doc, _ = w.store.read("TASK-0002")   # @jun's task, doing
    if doc.get("status") not in ("doing", "open"):
        raise RuntimeError("TASK-0002 is no longer an unfinished task of @jun")
    t = time.perf_counter()
    outcome = w.actions.on_click(Click(cards.TASK_DONE, "TASK-0002", JUN, "D" + JUN, "111.1"))
    spent = time.perf_counter() - t
    if outcome != "ok":
        raise RuntimeError(f"button click returned {outcome!r}")
    return spent


# the L1 answer for a receipt photo: a readable card slip (bot/l1.py Expense)
RECEIPT = {"is_expense": True, "reason": None, "title": "카페 · 회의 커피", "date": "2026-12-07", "time": None,
           "amount": 12000, "currency": "KRW", "vat": None, "merchant": "카페", "merchant_biz_no": None, "card_last4": None,
           "approval_no": None, "invoice_no": None, "evidence": "card_slip", "payment_method": "corp_card",
           "category": "회의비", "attendees": [], "counterparty": None, "service": None, "owner": None,
           "from_message": [], "approval": None, "purpose": "회의", "notes": []}


def _receipt_run(w: World) -> tuple[float, float]:
    from bot.messenger import FileRef
    w.l1_answers["receipt"] = RECEIPT
    before = {p.name for p in (w.root / "records" / "expenses").glob("*.md")}
    photo = FileRef(id="F1", name="r.png", mimetype="image/png", filetype="png", url="https://files.example/F1")
    t = time.perf_counter()
    kind = w.dm("회의 커피", files=[photo])
    spent = time.perf_counter() - t
    if kind != "receipt":
        raise RuntimeError(f"receipt photo was routed to {kind!r}")
    if {p.name for p in (w.root / "records" / "expenses").glob("*.md")} == before:
        raise RuntimeError("the receipt flow wrote no expense")
    first = next((at for at, what in w.messenger.events if what in ("react", "post", "dm")), None)
    return spent, (first - t) if first is not None else spent


def flow_receipt_write(w: World) -> float:
    return _receipt_run(w)[0]


def flow_receipt_ack(w: World) -> float:
    return _receipt_run(w)[1]


def flow_search(w: World) -> float:
    found = []

    def behaviour(tb):
        found.append(tb.search({"query": "노트북"}))
    w.behaviour = behaviour
    t = time.perf_counter()
    kind = w.dm("노트북 구매 기록 찾아줘")
    spent = time.perf_counter() - t
    if kind != "ask":
        raise RuntimeError(f"question was routed to {kind!r}")
    if not found or found[0].get("isError"):
        raise RuntimeError(f"search failed: {found}")
    return spent


FLOWS: dict[str, Callable[[World], float]] = {
    "ack_receipt": flow_receipt_ack,
    "l0_brief": flow_brief,
    "l0_mywork": flow_mywork,
    "l0_click": flow_click,
    "write_receipt": flow_receipt_write,
    "search": flow_search,
}


# --------------------------------------------------------------------------- run and compare

def make_template(tmp: Path) -> Path:
    """The example company as a git repo with the real scripts, schemas, templates, skills and rules."""
    import subprocess
    root = tmp / "template"
    for d in ("scripts", "schemas", "templates", "skills"):
        shutil.copytree(REPO / d, root / d, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "examples" / "records", root / "records")
    for name in ("aljal.toml", "AGENTS.md", "policy.yaml"):
        shutil.copy(REPO / name, root / name)
    (root / ".gitignore").write_text(".aljal/\n__pycache__/\n", encoding="utf-8")
    def conf(key: str, default: str) -> str:   # commit as whoever commits here, so local identity hooks accept it
        r = subprocess.run(["git", "-C", str(REPO), "config", "--get", key], capture_output=True, text=True)
        return r.stdout.strip() or default
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", conf("user.name", "Perf Bench")],
                 ["config", "user.email", conf("user.email", "bench@example.com")],
                 ["config", "commit.gpgsign", "false"],
                 ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


def measure(runs: int, only: list[str] | None = None) -> dict:
    """{"flows": {name: {"median": s, "max": s, "runs": n}}, "rss_mb": peak MB of this process}."""
    sys.path.insert(0, str(REPO))
    names = only or list(FLOWS)
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="aljal-perf-") as tmp_s:
        tmp = Path(tmp_s)
        template = make_template(tmp)
        for name in names:
            samples = []
            for i in range(runs + 1):   # the first run warms imports and the interpreter; it is not counted
                scratch = tmp / f"{name}-{i}"
                scratch.mkdir()
                seconds = FLOWS[name](World(template, scratch))
                if i:
                    samples.append(seconds)
                shutil.rmtree(scratch, ignore_errors=True)
            results[name] = {"median": statistics.median(samples), "max": max(samples), "runs": len(samples)}
    return {"flows": results, "rss_mb": rss_mb()}


def load_budgets(path: Path = BUDGETS) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def compare(results: dict, budgets: dict) -> list[dict]:
    """One row per budgeted metric: name, measured, limit, ok. A budgeted flow that did not run fails."""
    rows = []
    for name, spec in budgets["flows"].items():
        got = results["flows"].get(name)
        measured = got["median"] if got else None
        rows.append({"name": name, "unit": "s", "measured": measured, "limit": spec["max_seconds"],
                     "ok": measured is not None and measured <= spec["max_seconds"]})
    measured = results.get("rss_mb")
    rows.append({"name": "rss_peak", "unit": "MB", "measured": measured, "limit": budgets["rss_mb"],
                 "ok": measured is not None and measured <= budgets["rss_mb"]})
    return rows


def format_table(rows: list[dict]) -> str:
    def cell(r, key):
        v = r[key]
        return "-" if v is None else (f"{v:.3f}" if r["unit"] == "s" else f"{v:.0f}")
    lines = [f"{'metric':<16}{'measured':>10}{'budget':>10}  unit  result"]
    for r in rows:
        lines.append(f"{r['name']:<16}{cell(r, 'measured'):>10}{cell(r, 'limit'):>10}  {r['unit']:<4}  "
                     f"{'ok' if r['ok'] else 'OVER BUDGET'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--runs", type=int, default=5, help="timed runs per flow; the median is compared (default 5)")
    ap.add_argument("--budgets", type=Path, default=BUDGETS)
    ap.add_argument("--flow", action="append", help="only this flow (repeatable); budgets for others fail")
    ap.add_argument("--json", action="store_true", help="print measurements as JSON instead of the table")
    ap.add_argument("--no-check", action="store_true", help="measure and print only; always exit 0")
    args = ap.parse_args(argv)
    results = measure(args.runs, args.flow)
    budgets = load_budgets(args.budgets)
    if args.flow:   # a partial run checks only what it ran
        budgets = {**budgets, "flows": {k: v for k, v in budgets["flows"].items() if k in args.flow}}
    rows = compare(results, budgets)
    if args.json:
        print(json.dumps({"results": results, "rows": rows}, ensure_ascii=False, indent=2))
    else:
        print(format_table(rows))
    over = [r["name"] for r in rows if not r["ok"]]
    if over and not args.no_check:
        print(f"\nOver budget: {', '.join(over)}. If the slowdown is intended, raise the number in "
              f"{BUDGETS.relative_to(REPO)} and say why in the PR.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
