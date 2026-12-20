"""Tests for scripts/team_report.py (turns, failures, calls, cost and cache-read ratio per staff member)."""
import datetime as dt
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import team_report  # noqa: E402

SINCE = dt.date(2026, 12, 1)
NOON = dt.datetime(2026, 12, 10, 12, 0).timestamp()      # local noon, so the local date is 12-10
OLD = dt.datetime(2026, 11, 20, 12, 0).timestamp()


def call(staff="@dao", team="경영지원", ts=NOON, cost=0.1, **kw):
    row = {"ts": ts, "in": 100, "out": 10, "cache_read": 300, "cache_write": 100, "cost_usd": cost}
    if staff is not None:
        row["staff"] = staff
    if team is not None:
        row["team"] = team
    row.update(kw)
    return row


def turn(staff="@dao", team="경영지원", status="done", created="2026-12-10T03:00:00+00:00"):
    return {"staff": staff, "team": team, "status": status, "created_at": created}


def make_db(path: Path, turns: list[dict]) -> None:
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, staff TEXT NOT NULL, team TEXT NOT NULL, "
               "status TEXT NOT NULL, created_at TEXT NOT NULL)")
    for i, t in enumerate(turns):
        db.execute("INSERT INTO turns VALUES (?, ?, ?, ?, ?)", (f"T{i}", t["staff"], t["team"], t["status"],
                                                                 t["created_at"]))
    db.commit()
    db.close()


class RowsTests(unittest.TestCase):
    def test_groups_by_staff(self):
        rows = team_report.rows(
            [call(), call(cost=0.2), call(staff="@bora", team="마케팅")],
            [turn(), turn(status="failed"), turn(status="interrupted"), turn(status="merged")], SINCE)
        dao = next(r for r in rows if r["staff"] == "@dao")
        self.assertEqual((dao["team"], dao["turns"], dao["failed"], dao["calls"]), ("경영지원", 3, 2, 2))
        self.assertAlmostEqual(dao["cost_usd"], 0.3)
        self.assertAlmostEqual(dao["cache_read_ratio"], 300 / 500)
        bora = next(r for r in rows if r["staff"] == "@bora")
        self.assertEqual((bora["turns"], bora["calls"]), (0, 1))

    def test_ignores_untagged_and_old(self):
        rows = team_report.rows([call(staff=None), call(ts=OLD), call(staff="")],
                                [turn(created="2026-11-20T03:00:00+00:00")], SINCE)
        self.assertEqual(rows, [])

    def test_ratio_none_without_tokens(self):
        rows = team_report.rows([call(**{"in": 0, "cache_read": 0, "cache_write": 0})], [], SINCE)
        self.assertIsNone(rows[0]["cache_read_ratio"])

    def test_unpriced_group_keeps_priced_sum(self):
        rows = team_report.rows([call(cost=0.1), call(cost=None)], [], SINCE)
        self.assertAlmostEqual(rows[0]["cost_usd"], 0.1)
        self.assertEqual(rows[0]["unpriced"], 1)

    def test_turn_only_staff_listed(self):
        rows = team_report.rows([], [turn()], SINCE)
        self.assertEqual((rows[0]["staff"], rows[0]["turns"], rows[0]["calls"], rows[0]["cost_usd"]),
                         ("@dao", 1, 0, 0.0))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / ".aljal").mkdir()

    def write_log(self, rows, name="llm-usage.jsonl", extra=""):
        (self.root / ".aljal" / name).write_text(
            "".join(json.dumps(r) + "\n" for r in rows) + extra, encoding="utf-8")

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = team_report.main(["--root", str(self.root), "--since", "2026-12-01", *args])
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_missing_db_note_and_zero_turns(self):
        self.write_log([call()])
        out = self.run_cli()
        self.assertIn("차례 기록 없음 (.aljal/state-discord.db)", out)
        rows = json.loads(self.run_cli("--json"))
        self.assertEqual(rows[0]["turns"], 0)
        self.assertEqual(rows[0]["calls"], 1)

    def test_json_round_trips_with_db_and_rotated_log(self):
        self.write_log([call(staff="@old")], name="llm-usage.jsonl.1")
        self.write_log([call(), call()], extra="not json\n")
        make_db(self.root / ".aljal" / "state-discord.db", [turn(), turn(status="failed")])
        rows = json.loads(self.run_cli("--json"))
        self.assertEqual({r["staff"] for r in rows}, {"@dao", "@old"})
        dao = next(r for r in rows if r["staff"] == "@dao")
        self.assertEqual((dao["turns"], dao["failed"], dao["calls"]), (2, 1, 2))
        self.assertNotIn("차례 기록 없음", self.run_cli())

    def test_text_has_staff_row_and_team_total(self):
        self.write_log([call(), call(staff="@min", cost=0.05)])
        out = self.run_cli()
        self.assertIn("@dao", out)
        total = next(ln for ln in out.splitlines() if "합계" in ln).split()
        # team, label, turns, failed, calls, cost, ratio
        self.assertEqual(total, ["경영지원", "합계", "0", "0", "2", "$0.15", "60%"])

    def test_team_total_ratio_is_token_weighted(self):
        small = call(staff="@a", **{"in": 0, "cache_read": 1000, "cache_write": 0})
        big = call(staff="@b", **{"in": 100000, "cache_read": 0, "cache_write": 0})
        self.write_log([small, big])
        total = next(ln for ln in self.run_cli().splitlines() if "합계" in ln).split()
        self.assertEqual(total[-1], "1%")

    def test_never_writes(self):
        self.write_log([call()])
        self.run_cli()
        self.assertFalse((self.root / ".aljal" / "state-discord.db").exists())


if __name__ == "__main__":
    unittest.main()
