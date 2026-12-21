#!/usr/bin/env python3
"""Turns, failures, model calls, cost and cache-read ratio of each AI staff member since a date.

    python3 scripts/team_report.py                     # since the first day of this month
    python3 scripts/team_report.py --since 2026-12-01 --json

Sources, both under `<root>/.aljal/` (the records repo; `--root` defaults to the current directory):
  - `llm-usage.jsonl.1` and `llm-usage.jsonl`: one meter row per model call; only rows with a `staff` tag count
  - `state-discord.db`: the `turns` table of the bot, opened read-only; missing means 0 turns and a note

Per (team, staff): `turns` (created since the date, `merged` ones left out: their text ran in another turn),
`failed` (status `failed` or `interrupted`), `calls`, `cost_usd` (sum of the priced calls; `unpriced` counts the
calls with no price, so the sum is a floor), `cache_read_ratio` = cache_read / (in + cache_read + cache_write),
None when there were no input tokens. Dates are local dates; the bot stores turn times in UTC.
Read-only. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

LOG = Path(".aljal") / "llm-usage.jsonl"
DB = Path(".aljal") / "state-discord.db"
FAILED = ("failed", "interrupted")


def _meter_day(row: dict) -> dt.date | None:
    try:
        return dt.datetime.fromtimestamp(float(row["ts"])).date()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def _turn_day(turn: dict) -> dt.date | None:
    try:
        when = dt.datetime.fromisoformat(str(turn["created_at"]))
    except (KeyError, ValueError):
        return None
    return (when.astimezone() if when.tzinfo else when).date()


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _ratio_of(read: float, tokens_in: float, write: float) -> float | None:
    total = tokens_in + read + write
    return read / total if total else None


def groups(meter_rows: list[dict], turns: list[dict], since: dt.date) -> list[dict]:
    """rows() with the token sums (`_in`, `_read`, `_write`) kept, so totals can be exact."""
    out: dict[tuple[str, str], dict] = {}

    def entry(team, staff) -> dict:
        return out.setdefault((team, staff), {
            "team": team, "staff": staff, "turns": 0, "failed": 0, "calls": 0, "cost_usd": 0.0, "unpriced": 0,
            "_in": 0.0, "_read": 0.0, "_write": 0.0})

    for r in meter_rows:
        staff = r.get("staff")
        day = _meter_day(r)
        if not isinstance(staff, str) or not staff or day is None or day < since:
            continue
        e = entry(str(r.get("team") or ""), staff)
        e["calls"] += 1
        if isinstance(r.get("cost_usd"), (int, float)) and not isinstance(r.get("cost_usd"), bool):
            e["cost_usd"] += r["cost_usd"]
        else:
            e["unpriced"] += 1
        e["_in"] += _num(r.get("in"))
        e["_read"] += _num(r.get("cache_read"))
        e["_write"] += _num(r.get("cache_write"))
    for t in turns:
        day = _turn_day(t)
        if not t.get("staff") or day is None or day < since or t.get("status") == "merged":
            continue
        e = entry(str(t.get("team") or ""), t["staff"])
        e["turns"] += 1
        e["failed"] += t.get("status") in FAILED
    result = []
    for key in sorted(out):
        e = out[key]
        e["cache_read_ratio"] = _ratio_of(e["_read"], e["_in"], e["_write"])
        e["cost_usd"] = round(e["cost_usd"], 6)
        result.append(e)
    return result


def rows(meter_rows: list[dict], turns: list[dict], since: dt.date) -> list[dict]:
    """One dict per (team, staff) seen since `since`, sorted by team and staff."""
    return [{k: v for k, v in g.items() if not k.startswith("_")} for g in groups(meter_rows, turns, since)]


def read_meter(root: Path) -> list[dict]:
    out = []
    base = root / LOG
    for p in (base.with_name(base.name + ".1"), base):
        try:
            f = open(p, encoding="utf-8")
        except FileNotFoundError:
            continue
        with f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    out.append(row)
    return out


def read_turns(root: Path) -> list[dict] | None:
    """The turns of the bot's state DB, or None when there is none to read."""
    path = root / DB
    if not path.exists():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute("SELECT staff, team, status, created_at FROM turns")]
    except sqlite3.Error:
        return None
    finally:
        db.close()


def _cost(r: dict) -> str:
    return f"${r['cost_usd']:.2f}" + ("*" if r["unpriced"] else "")


def _ratio(r: dict) -> str:
    return "-" if r["cache_read_ratio"] is None else f"{r['cache_read_ratio'] * 100:.0f}%"


def _total(team: str, group: list[dict]) -> dict:
    """The team's own row: sums, and the cache ratio from the summed tokens (not a mean of ratios)."""
    return {"team": team, "staff": "합계", "turns": sum(r["turns"] for r in group),
            "failed": sum(r["failed"] for r in group), "calls": sum(r["calls"] for r in group),
            "cost_usd": sum(r["cost_usd"] for r in group), "unpriced": sum(r["unpriced"] for r in group),
            "cache_read_ratio": _ratio_of(sum(r["_read"] for r in group), sum(r["_in"] for r in group),
                                          sum(r["_write"] for r in group))}


def text(result: list[dict], since: dt.date, have_turns: bool) -> str:
    lines = [f"팀 보고 ({since} 이후)"]
    if not have_turns:
        lines.append(f"차례 기록 없음 ({DB.as_posix()})")
    if not result:
        lines.append("기록된 호출이 없습니다.")
        return "\n".join(lines)
    lines.append(f"{'팀':<10}{'담당':<12}{'차례':>6}{'실패':>6}{'호출':>6}{'비용':>10}{'캐시읽기':>10}")
    teams: dict[str, list[dict]] = {}
    for r in result:
        teams.setdefault(r["team"], []).append(r)
    for team, group in teams.items():
        for r in group + [_total(team, group)]:
            lines.append(f"{(team or '-'):<10}{r['staff']:<12}{r['turns']:>6,}{r['failed']:>6,}{r['calls']:>6,}"
                         f"{_cost(r):>10}{_ratio(r):>10}")
    if any(r["unpriced"] for r in result):
        lines.append("* 가격을 모르는 호출은 빼고 더한 값입니다.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Turns, failures, calls, cost and cache-read ratio per staff member.")
    ap.add_argument("--root", default=".", help="the records repo (holds .aljal/); default: current directory")
    ap.add_argument("--since", help="YYYY-MM-DD (default: the first day of this month)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        since = dt.date.fromisoformat(args.since) if args.since else dt.date.today().replace(day=1)
    except ValueError:
        sys.exit(f"--since must be YYYY-MM-DD, got {args.since!r}")
    root = Path(args.root)
    turns = read_turns(root)
    full = groups(read_meter(root), turns or [], since)
    result = [{k: v for k, v in g.items() if not k.startswith("_")} for g in full]
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(text(full, since, turns is not None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
