#!/usr/bin/env python3
"""Time five real flows against the real model, on a throwaway copy of examples/records.

    ANTHROPIC_API_KEY=... python3 scripts/smoke_live.py [--receipt photo.jpg] [--invoice invoice.pdf]

This is a manual check, not a test: it calls the Anthropic API and costs money (a few cents to a few dollars
depending on the model). It refuses to run without ANTHROPIC_API_KEY. Chat is faked, your real records are never
touched (the flows run in a temp git repo built from examples/ and deleted afterwards), nothing is sent anywhere.

Flows: receipt photo, invoice PDF, meeting transcript (examples/transcripts), a task message, a question.
The repo ships no receipt image or invoice PDF (the examples are text), so pass your own with --receipt and
--invoice; a flow without its file is skipped and says so. Use a sample, not a real customer's document.

Per flow it prints seconds to the first acknowledgement, seconds to the answer, the records written and the cost.
Cost is what the bot reports: the agent's runs (outcome.cost_usd) plus its single structured-output calls (bot/l1.py,
receipt and invoice); when the runtime reports only token counts, those are printed instead. Needs the bot's requirements (pip install -r bot/requirements.txt).
"""
from __future__ import annotations

import argparse
import mimetypes
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

NEEDS_KEY = "ANTHROPIC_API_KEY is not set. This script calls the real model and costs money; set the key in your " \
            "own shell (export ANTHROPIC_API_KEY=...) and run it again."


class Metered:
    """Wraps the real agent and keeps each run's outcome, so the report can show cost and records written."""

    def __init__(self, agent):
        self.agent = agent
        self.outcomes: list = []

    def run(self, *args, **kw):
        outcome = self.agent.run(*args, **kw)
        self.outcomes.append(outcome)
        return outcome


def cost_of(outcomes: list, usages: list = ()) -> str:
    total, tokens = 0.0, 0
    known = False
    for u in usages:   # L1 calls (bot/l1.py)
        if u.cost_usd() is not None:
            total += u.cost_usd()
            known = True
    for o in outcomes:
        if getattr(o, "cost_usd", None) is not None:
            total += o.cost_usd
            known = True
        tokens += (getattr(o, "input_tokens", 0) or 0) + (getattr(o, "output_tokens", 0) or 0)
    if known:
        return f"${total:.4f}"
    return f"{tokens} tokens" if tokens else "not reported"


def run_flow(label: str, make_world, send) -> dict:
    world = make_world()
    usages: list = []
    world.l1.on_usage = lambda flow, usage: usages.append(usage)
    before = {p.stem for p in (world.root / "records").rglob("*.md")}
    t0 = time.perf_counter()
    kind = send(world)
    done = time.perf_counter() - t0
    first = next((at for at, _ in world.messenger.events), None)
    outcomes = world.agent.outcomes
    written = sorted({d for o in outcomes for d in [*o.created, *o.updated]}
                     | ({p.stem for p in (world.root / "records").rglob("*.md")} - before))
    answer = next((o.text for o in reversed(outcomes) if o.text), "")
    return {"flow": label, "routed": kind, "ack": (first - t0) if first else None, "done": done,
            "ok": all(o.ok for o in outcomes) if outcomes else None, "records": written,
            "cost": cost_of(outcomes, usages), "answer": answer}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--receipt", type=Path, help="a receipt photo (jpg/png)")
    ap.add_argument("--invoice", type=Path, help="an invoice PDF")
    args = ap.parse_args(argv)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print(NEEDS_KEY, file=sys.stderr)
        return 2

    from bot.agent import AgentRunner
    from bot.bench import perf
    from bot.messenger import FileRef

    transcript = REPO / "examples" / "transcripts" / "2026-12-14-weekly.txt"
    cases: list[tuple[str, object]] = []

    def file_case(label: str, path: Path | None, text: str):
        if path is None or not path.is_file():
            print(f"skip {label}: pass --{label} FILE")
            return
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

        def send(w):
            ref = FileRef(id="F-" + label, name=path.name, mimetype=mime, filetype=path.suffix.lstrip("."),
                          url="https://files.example/" + path.name)
            w.messenger.files[ref.id] = path.read_bytes()
            return w.dm(text, files=[ref])
        cases.append((label, send))

    file_case("receipt", args.receipt, "회의 커피 영수증")
    file_case("invoice", args.invoice, "이번 달 서비스 인보이스")

    def send_transcript(w):
        from bot.messenger import FileRef as F
        ref = F(id="F-tr", name=transcript.name, mimetype="text/plain", filetype="txt", url="https://files.example/t")
        w.messenger.files[ref.id] = transcript.read_bytes()
        return w.dm("주간 회의 녹취예요", files=[ref])
    cases.append(("transcript", send_transcript))
    cases.append(("task", lambda w: w.dm(f"<@{perf.MINJI}> 이번 주 금요일까지 한빛정밀 견적서 보내줘", mentions=[perf.MINJI])))
    cases.append(("question", lambda w: w.dm("노트북 구매는 얼마였고 누가 승인했어?")))

    results = []
    with tempfile.TemporaryDirectory(prefix="aljal-smoke-") as tmp_s:
        tmp = Path(tmp_s)
        template = perf.make_template(tmp)
        for i, (label, send) in enumerate(cases):
            scratch = tmp / f"run-{i}"
            scratch.mkdir()

            def make_world(scratch=scratch):
                return perf.World(template, scratch, lambda s, st, pe, cfg, q: Metered(AgentRunner(s, st, pe, cfg, q)))
            print(f"running {label} ...", flush=True)
            try:
                results.append(run_flow(label, make_world, send))
            except Exception as e:   # one broken flow must not hide the others' numbers
                results.append({"flow": label, "error": f"{type(e).__name__}: {e}"})

    print(f"\n{'flow':<12}{'ack s':>8}{'done s':>9}  {'cost':<14}records")
    for r in results:
        if "error" in r:
            print(f"{r['flow']:<12}ERROR {r['error']}")
            continue
        ack = "-" if r["ack"] is None else f"{r['ack']:.2f}"
        print(f"{r['flow']:<12}{ack:>8}{r['done']:>9.1f}  {r['cost']:<14}{', '.join(r['records']) or '-'}"
              f"{'' if r['ok'] in (True, None) else '  (agent reported a problem)'}")
    print("\nspec targets: acknowledged within 1 s; answer text-only within 4 s; the run was in a temp copy, "
          "your records are untouched.")
    return 0 if all("error" not in r for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
