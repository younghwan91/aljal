#!/usr/bin/env python3
"""Turns, failures, model calls, cost and cache-read ratio of each AI staff member since a date; the same per team
and project; the cards and DMs collaboration sent people and how long the answers took; how often one team asked
another.

    python3 scripts/team_report.py                     # since the first day of this month
    python3 scripts/team_report.py --since 2026-12-01 --json

Sources, both under `<root>/.aljal/` (the records repo; `--root` defaults to the current directory):
  - `llm-usage.jsonl.1` and `llm-usage.jsonl`: one meter row per model call; only rows with a `staff` tag count
  - `state-discord.db`: the bot's `turns`, `job_projects`, `person_asks` and `team_asks` tables, opened read-only;
    missing means 0 turns and a note. Only ids, names, kinds, statuses and times are read: no prompt, message or
    answer text

Per (team, staff): `turns` (created since the date, `merged` ones left out: their text ran in another turn),
`failed` (status `failed` or `interrupted`), `failed_by_reason` (the failed ones by the bot's stop code, `interrupted`,
or `unknown` for a turn from before the bot stored one; the counts add up to `failed`), `calls`, `cost_usd`
(sum of the priced calls; `unpriced` counts the calls with no price, so the sum is a floor), `cache_read_ratio` =
cache_read / (in + cache_read + cache_write), None when there were no input tokens. Dates are local dates; the bot
stores turn times in UTC.

Per (team, project): the same numbers. A call or turn belongs to the project of its turn's job, so the calls a turn
made before the project record was opened count there too; `prj` "" is work with no project record.
Per (project, kind) `report`, `cap`, `sponsor`: cards and DMs sent (`asks`), answered ones, and the median seconds to
the answer (a press of the card's button or the person's next message in the job).
Per (asking team, asked team): `ask_team` calls by kind.
Read-only. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import statistics
import sys
from pathlib import Path

LOG = Path(".aljal") / "llm-usage.jsonl"
DB = Path(".aljal") / "state-discord.db"
FAILED = ("failed", "interrupted")
# the columns read from each table of the state db; one a db from before lacks is left out
TABLES = {"turns": ("id", "staff", "team", "status", "created_at", "job", "conversation", "stop_reason"),
          "job_projects": ("job", "prj"),
          "person_asks": ("job", "kind", "at", "answered_at"),
          "team_asks": ("job", "from_team", "to_team", "kind", "at")}


def _meter_day(row: dict) -> dt.date | None:
    try:
        return dt.datetime.fromtimestamp(float(row["ts"])).date()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def _local_day(value) -> dt.date | None:
    """The local date of a time the bot stored (ISO, UTC)."""
    try:
        when = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (when.astimezone() if when.tzinfo else when).date()


def _turn_day(turn: dict) -> dt.date | None:
    return _local_day(turn.get("created_at"))


def _num(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _ratio_of(read: float, tokens_in: float, write: float) -> float | None:
    total = tokens_in + read + write
    return read / total if total else None


def _summed(meter_rows: list[dict], turns: list[dict], since: dt.date, names: tuple, meter_key,
            turn_key) -> list[dict]:
    """One dict per key, `names` naming its parts, sorted by it, with the token sums (`_in`, `_read`, `_write`) kept
    so totals can be exact."""
    out: dict[tuple, dict] = {}

    def entry(key: tuple) -> dict:
        return out.setdefault(key, {
            **dict(zip(names, key)), "turns": 0, "failed": 0, "failed_by_reason": {}, "calls": 0,
            "cost_usd": 0.0, "unpriced": 0, "_in": 0.0, "_read": 0.0, "_write": 0.0})

    for r in meter_rows:
        staff = r.get("staff")
        day = _meter_day(r)
        if not isinstance(staff, str) or not staff or day is None or day < since:
            continue
        e = entry(meter_key(r))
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
        e = entry(turn_key(t))
        e["turns"] += 1
        if t.get("status") in FAILED:
            e["failed"] += 1
            reason = "interrupted" if t["status"] == "interrupted" else str(t.get("stop_reason") or "unknown")
            e["failed_by_reason"][reason] = e["failed_by_reason"].get(reason, 0) + 1
    result = []
    for key in sorted(out):
        e = out[key]
        e["cache_read_ratio"] = _ratio_of(e["_read"], e["_in"], e["_write"])
        e["cost_usd"] = round(e["cost_usd"], 6)
        e["failed_by_reason"] = dict(sorted(e["failed_by_reason"].items()))
        result.append(e)
    return result


def _public(group: list[dict]) -> list[dict]:
    return [{k: v for k, v in g.items() if not k.startswith("_")} for g in group]


def groups(meter_rows: list[dict], turns: list[dict], since: dt.date) -> list[dict]:
    """rows() with the token sums kept."""
    return _summed(meter_rows, turns, since, ("team", "staff"),
                   lambda r: (str(r.get("team") or ""), r["staff"]),
                   lambda t: (str(t.get("team") or ""), t["staff"]))


def _job(turn: dict) -> str:
    return str(turn.get("job") or turn.get("conversation") or "")


def projects(meter_rows: list[dict], turns: list[dict], job_projects: dict, since: dt.date) -> list[dict]:
    """One dict per (team, prj); `prj` is "" for work with no project record."""
    job_of = {t.get("id"): _job(t) for t in turns}

    def meter_key(r: dict) -> tuple:
        turn = r.get("turn")
        prj = job_projects.get(job_of[turn]) if turn in job_of else None
        return str(r.get("team") or ""), str(prj or r.get("prj") or "")

    return _public(_summed(meter_rows, turns, since, ("team", "prj"), meter_key,
                           lambda t: (str(t.get("team") or ""), str(job_projects.get(_job(t)) or ""))))


def _waits(asks: list[dict]) -> dict:
    waits = []
    for a in asks:
        try:
            wait = dt.datetime.fromisoformat(str(a.get("answered_at"))) - dt.datetime.fromisoformat(str(a.get("at")))
        except (ValueError, TypeError):
            continue
        waits.append(max(wait.total_seconds(), 0))
    return {"asks": len(asks), "answered": len(waits),
            "median_wait_s": round(statistics.median(waits)) if waits else None}


def person_asks(asks: list[dict], job_projects: dict, since: dt.date) -> tuple[list[dict], dict]:
    """(one dict per (prj, kind) of the cards and DMs sent to people, the total of all)."""
    recent = [a for a in asks if (day := _local_day(a.get("at"))) and day >= since]
    by: dict[tuple, list] = {}
    for a in recent:
        by.setdefault((str(job_projects.get(a.get("job")) or ""), str(a.get("kind") or "")), []).append(a)
    return [{"prj": prj, "kind": kind, **_waits(by[prj, kind])} for prj, kind in sorted(by)], _waits(recent)


def ask_team(asks: list[dict], since: dt.date) -> list[dict]:
    """One dict per (asking team, asked team): how many `ask_team` calls, and of which kinds."""
    by: dict[tuple, dict] = {}
    for a in asks:
        if not (day := _local_day(a.get("at"))) or day < since:
            continue
        kinds = by.setdefault((str(a.get("from_team") or ""), str(a.get("to_team") or "")), {})
        kind = str(a.get("kind") or "")
        kinds[kind] = kinds.get(kind, 0) + 1
    return [{"from": a, "to": b, "count": sum(by[a, b].values()), "kinds": dict(sorted(by[a, b].items()))}
            for a, b in sorted(by)]


def rows(meter_rows: list[dict], turns: list[dict], since: dt.date) -> list[dict]:
    """One dict per (team, staff) seen since `since`, sorted by team and staff."""
    return _public(groups(meter_rows, turns, since))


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


def read_state(root: Path) -> dict[str, list[dict]] | None:
    """The rows of TABLES from the bot's state DB (a table it does not have yet is empty), or None when there is no
    DB to read."""
    path = root / DB
    if not path.exists():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        db.row_factory = sqlite3.Row
        out = {}
        for table, wanted in TABLES.items():
            have = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
            columns = ", ".join(c for c in wanted if c in have)
            out[table] = [dict(r) for r in db.execute(f"SELECT {columns} FROM {table}")] if columns else []
        return out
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


def _numbers(r: dict) -> str:
    return f"{r['turns']:>6,}{r['failed']:>6,}{r['calls']:>6,}{_cost(r):>10}{_ratio(r):>10}"


def _wait(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds}초"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours}시간 {minutes}분" if hours else f"{minutes}분"


def _answers(r: dict) -> str:
    return f"{r['asks']:,}건, 답 {r['answered']:,}건, 답까지(중앙값) {_wait(r['median_wait_s'])}"


def text(result: list[dict], since: dt.date, have_turns: bool, by_project: list[dict] = (),
         asks: tuple[list[dict], dict] | None = None, between: list[dict] = ()) -> str:
    lines = [f"팀 보고 ({since} 이후)"]
    if not have_turns:
        lines.append(f"차례 기록 없음 ({DB.as_posix()})")
    if not result:
        lines.append("기록된 호출이 없습니다.")
    else:
        head = f"{'차례':>6}{'실패':>6}{'호출':>6}{'비용':>10}{'캐시읽기':>10}"
        lines.append(f"{'팀':<10}{'담당':<12}{head}")
        teams: dict[str, list[dict]] = {}
        for r in result:
            teams.setdefault(r["team"], []).append(r)
        for team, group in teams.items():
            for r in group + [_total(team, group)]:
                lines.append(f"{(team or '-'):<10}{r['staff']:<12}{_numbers(r)}")
        if by_project:
            lines += ["", f"{'팀':<10}{'프로젝트':<12}{head}"]
            lines += [f"{(r['team'] or '-'):<10}{(r['prj'] or '-'):<12}{_numbers(r)}" for r in by_project]
    if any(r["failed"] for r in result):
        lines += ["", "실패 까닭"]
        lines += [f"  {r['team'] or '-'} {r['staff']}: "
                  + ", ".join(f"{k} {n}" for k, n in r["failed_by_reason"].items()) for r in result if r["failed"]]
    if asks and asks[0]:
        rows_, total = asks
        lines += ["", f"사람에게 보낸 카드·DM: {_answers(total)}"]
        lines += [f"  {r['prj'] or '-'} {r['kind']}: {_answers(r)}" for r in rows_]
    if between:
        lines += ["", "다른 팀에 ask_team"]
        lines += [f"  {r['from']} → {r['to']}: {r['count']:,} "
                  f"({', '.join(f'{k} {n}' for k, n in r['kinds'].items())})" for r in between]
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
    state = read_state(root)
    found = state or {table: [] for table in TABLES}
    meter_rows, turns = read_meter(root), found["turns"]
    job_projects = {r.get("job"): r.get("prj") for r in found["job_projects"]}
    full = groups(meter_rows, turns, since)
    by_project = projects(meter_rows, turns, job_projects, since)
    asks = person_asks(found["person_asks"], job_projects, since)
    between = ask_team(found["team_asks"], since)
    if args.json:
        print(json.dumps({"since": since.isoformat(), "staff": _public(full), "projects": by_project,
                          "person_asks": asks[0], "person_asks_total": asks[1], "ask_team": between},
                         ensure_ascii=False, indent=2))
    else:
        print(text(full, since, state is not None, by_project, asks, between))
    return 0


if __name__ == "__main__":
    sys.exit(main())
