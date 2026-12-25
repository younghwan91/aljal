"""Tests for scripts/team_report.py (turns, failures, calls, cost and cache-read ratio per staff member)."""
import contextlib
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


def turn(staff="@dao", team="경영지원", status="done", created="2026-12-10T03:00:00+00:00", id="", job="J1"):
    return {"staff": staff, "team": team, "status": status, "created_at": created, "id": id, "job": job}


def make_db(path: Path, turns: list[dict], projects=(), person_asks=(), team_asks=()) -> None:
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, staff TEXT NOT NULL, team TEXT NOT NULL, "
               "status TEXT NOT NULL, created_at TEXT NOT NULL, job TEXT NOT NULL DEFAULT '', "
               "conversation TEXT NOT NULL DEFAULT '', inputs TEXT NOT NULL DEFAULT '')")
    for i, t in enumerate(turns):
        db.execute("INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (t.get("id") or f"T{i}", t["staff"], t["team"], t["status"], t["created_at"], t.get("job", ""),
                    f"conversation-{t.get('job', '')}", '[["PROMPT-TEXT"]]'))
    db.execute("CREATE TABLE job_projects (job TEXT PRIMARY KEY, prj TEXT NOT NULL)")
    db.executemany("INSERT INTO job_projects VALUES (?, ?)", projects)
    db.execute("CREATE TABLE person_asks (id INTEGER PRIMARY KEY, job TEXT, kind TEXT, person TEXT, at TEXT, "
               "answered_at TEXT NOT NULL DEFAULT '')")
    db.executemany("INSERT INTO person_asks (job, kind, person, at, answered_at) VALUES (?, ?, ?, ?, ?)", person_asks)
    db.execute("CREATE TABLE team_asks (id INTEGER PRIMARY KEY, job TEXT, from_team TEXT, to_team TEXT, kind TEXT, "
               "at TEXT)")
    db.executemany("INSERT INTO team_asks (job, from_team, to_team, kind, at) VALUES (?, ?, ?, ?, ?)", team_asks)
    db.commit()
    db.close()


def utc(day=10, hour=3, minute=0, month=12):
    return dt.datetime(2026, month, day, hour, minute, tzinfo=dt.timezone.utc).isoformat()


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


class FailureReasonTests(unittest.TestCase):
    def test_reasons_add_up_to_the_failed_count(self):
        turns = [turn(status="failed") | {"stop_reason": "cost_limit"},
                 turn(status="failed") | {"stop_reason": "refusal"},
                 turn(status="failed") | {"stop_reason": "cost_limit"},
                 turn(status="failed") | {"stop_reason": ""},   # a row from before the column
                 turn(status="failed"),                         # a db without it
                 turn(status="interrupted"), turn(status="loop"), turn(),
                 turn(staff="@bora", status="failed") | {"stop_reason": "api_busy"}, turn(staff="@min")]
        rows = {r["staff"]: r for r in team_report.rows([], turns, SINCE)}
        self.assertEqual(rows["@dao"]["failed_by_reason"],
                         {"cost_limit": 2, "interrupted": 1, "refusal": 1, "unknown": 2})
        self.assertEqual(rows["@bora"]["failed_by_reason"], {"api_busy": 1})
        self.assertEqual(rows["@min"]["failed_by_reason"], {})
        for r in rows.values():
            self.assertEqual(sum(r["failed_by_reason"].values()), r["failed"])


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
        rows = json.loads(self.run_cli("--json"))["staff"]
        self.assertEqual(rows[0]["turns"], 0)
        self.assertEqual(rows[0]["calls"], 1)

    def test_json_round_trips_with_db_and_rotated_log(self):
        self.write_log([call(staff="@old")], name="llm-usage.jsonl.1")
        self.write_log([call(), call()], extra="not json\n")
        make_db(self.root / ".aljal" / "state-discord.db", [turn(), turn(status="failed")])
        rows = json.loads(self.run_cli("--json"))["staff"]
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

    def test_report_counts_by_project_and_team_pair(self):
        casey, taylor = ("@mkt-lead", "Marketing"), ("@product-lead", "Product")
        make_db(self.root / ".aljal" / "state-discord.db", [
            turn(*casey, id="T0", job="J1"),
            turn(*taylor, id="T1", job="J1", status="failed"),
            turn(*casey, id="T2", job="J2"),          # work with no project record
        ], projects=[("J1", "PRJ-0002")], team_asks=[
            ("J1", "Marketing", "Product", "요청", utc()),
            ("J1", "Marketing", "Product", "결정 필요", utc()),
            ("J1", "Product", "Marketing", "알림", utc()),
            ("J0", "Marketing", "Product", "요청", utc(day=20, month=11)),
        ])
        self.write_log([
            call(*casey, turn="T0", cost=0.2),        # made before the project record was opened: no prj tag
            call(*casey, turn="T0", prj="PRJ-0002", cost=0.3),
            call(*taylor, turn="T1", prj="PRJ-0002", cost=0.1,
                 **{"in": 500, "cache_read": 0, "cache_write": 0}),
            call(*casey, turn="T2", cost=0.05),
            call(*casey, turn="gone", prj="PRJ-0002", cost=0.5),   # the turns table was deleted since: the tag counts
        ])
        out = json.loads(self.run_cli("--json"))
        rows = {(r["team"], r["prj"]): r for r in out["projects"]}
        self.assertEqual(sorted(rows), [("Marketing", ""), ("Marketing", "PRJ-0002"), ("Product", "PRJ-0002")])
        mkt = rows["Marketing", "PRJ-0002"]
        self.assertEqual((mkt["turns"], mkt["failed"], mkt["calls"]), (1, 0, 3))
        self.assertAlmostEqual(mkt["cost_usd"], 1.0)
        self.assertAlmostEqual(mkt["cache_read_ratio"], 300 / 500)
        product = rows["Product", "PRJ-0002"]
        self.assertEqual((product["turns"], product["failed"], product["calls"]), (1, 1, 1))
        self.assertEqual(product["cache_read_ratio"], 0)
        self.assertEqual(rows["Marketing", ""]["turns"], 1)
        self.assertEqual(out["ask_team"], [
            {"from": "Marketing", "to": "Product", "count": 2, "kinds": {"결정 필요": 1, "요청": 1}},
            {"from": "Product", "to": "Marketing", "count": 1, "kinds": {"알림": 1}},
        ])
        text = self.run_cli()
        self.assertIn("PRJ-0002", text)
        self.assertIn("Marketing → Product: 2", text)
        self.assertNotIn("PROMPT-TEXT", text + json.dumps(out))

    def test_report_counts_person_asks_and_waiting_time(self):
        make_db(self.root / ".aljal" / "state-discord.db", [turn(job="J1")], projects=[("J1", "PRJ-0002")],
                person_asks=[
                    ("J1", "report", "@minji", utc(), utc(minute=10)),            # 600 s
                    ("J1", "cap", "@minji", utc(hour=4), utc(hour=5)),            # 3600 s
                    ("J2", "sponsor", "@jun", utc(), ""),                         # not answered yet
                    ("J1", "report", "@minji", utc(day=20, month=11), utc(day=21, month=11)),
                ])
        out = json.loads(self.run_cli("--json"))
        rows = {(r["prj"], r["kind"]): (r["asks"], r["answered"], r["median_wait_s"]) for r in out["person_asks"]}
        self.assertEqual(rows, {("PRJ-0002", "report"): (1, 1, 600), ("PRJ-0002", "cap"): (1, 1, 3600),
                                ("", "sponsor"): (1, 0, None)})
        self.assertEqual(out["person_asks_total"], {"asks": 3, "answered": 2, "median_wait_s": 2100})
        total = next(ln for ln in self.run_cli().splitlines() if ln.startswith("사람에게 보낸 카드·DM"))
        self.assertIn("3건", total)
        self.assertIn("답 2건", total)
        self.assertIn("35분", total)

    def test_a_state_db_from_before_the_counts_still_reports(self):
        db = sqlite3.connect(self.root / ".aljal" / "state-discord.db")
        db.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, staff TEXT NOT NULL, team TEXT NOT NULL, "
                   "status TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO turns VALUES ('T0', '@dao', '경영지원', 'done', ?)", (utc(),))
        db.commit()
        db.close()
        self.write_log([call()])
        out = json.loads(self.run_cli("--json"))
        self.assertEqual(out["staff"][0]["turns"], 1)
        self.assertEqual((out["person_asks"], out["ask_team"]), ([], []))
        self.assertEqual(out["person_asks_total"], {"asks": 0, "answered": 0, "median_wait_s": None})

    def test_failures_by_reason_in_json_and_text(self):
        path = self.root / ".aljal" / "state-discord.db"
        make_db(path, [turn(id="T0", status="failed"), turn(id="T1", status="failed"), turn(id="T2"),
                       turn(staff="@min", id="T3")])
        (dao, _) = json.loads(self.run_cli("--json"))["staff"]       # no column yet: every failure is unknown
        self.assertEqual((dao["failed"], dao["failed_by_reason"]), (2, {"unknown": 2}))
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("ALTER TABLE turns ADD COLUMN stop_reason TEXT NOT NULL DEFAULT ''")
            db.execute("UPDATE turns SET stop_reason = 'max_tokens' WHERE id = 'T1'")
            db.commit()
        (dao, _) = json.loads(self.run_cli("--json"))["staff"]
        self.assertEqual((dao["failed"], dao["failed_by_reason"]), (2, {"max_tokens": 1, "unknown": 1}))
        lines = self.run_cli().splitlines()
        self.assertEqual(lines[lines.index("실패 까닭") + 1:], ["  경영지원 @dao: max_tokens 1, unknown 1"])

    def test_never_writes(self):
        self.write_log([call()])
        self.run_cli()
        self.assertFalse((self.root / ".aljal" / "state-discord.db").exists())


if __name__ == "__main__":
    unittest.main()
