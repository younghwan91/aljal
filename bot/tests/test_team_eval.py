"""The eval set and its runner (bot/bench/team_eval.py) on the scripted model: CI never calls the API.

A run copies the example company, sends one case as a DM to today's assistant (`single`) or to 다온 in a
channel (`lead-alone`) through the Discord fake, waits until the bot is idle, and scores what it left behind.
"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import agent
from bot.bench import team_eval
from bot.tests import fake_discord as fd

APPROVAL = {"type": "approval", "title": "개발용 노트북 2대", "owner": "@jun", "date": "2026-12-21",
            "fields": {"status": "requested", "amount": 3800000, "payment_method": "corp_card", "vendor": "하늘전자"},
            "body": "## 목적\n\n개발용 노트북 교체\n\n## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n"
                    "| 노트북 | 2 | 1,900,000 | 3,800,000 |\n\n## 첨부\n\n- 견적서 (확인 필요)\n"}
CASE = {"id": "approval-x", "channel": "leads", "from": "@jun",
        "text": "노트북 두 대 품의 올려 주세요. 하늘전자에서 190만원씩, 법인카드로 살게요.",
        "expect": {"records": [{"type": "approval", "status_in": ["requested"]}], "max_person_messages": 2}}
MAKES_IT = [[{"tool": "create_record", "input": APPROVAL}], [{"text": "품의를 올렸어요"}]]
SAYS_IT = [[{"text": "품의를 올렸어요"}]]          # claims it, writes nothing
CALL = (2.0 * 100 + 10.0 * 10) / 1e6               # one scripted call of 100 in / 10 out on claude-sonnet-5-5


def quiet(*_):
    pass


class RunScoringTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="aljal-eval-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.template = team_eval.make_template(self.tmp)

    def run_case(self, mode, steps, case=CASE, name="run"):
        scratch = self.tmp / name
        scratch.mkdir()
        return team_eval.run_case(case, mode, self.template, scratch, llm=team_eval.ScriptedLLM(steps), timeout=30)

    def test_a_run_that_makes_the_approval_passes(self):
        for mode in ("lead-alone", "single"):
            with self.subTest(mode):
                run = self.run_case(mode, MAKES_IT, name=mode)
                self.assertTrue(run["pass"], run)
                self.assertEqual([(r["type"], r["status"]) for r in run["records"]], [("approval", "requested")])
                self.assertEqual(run["missing"], [])
                self.assertTrue(run["validate_ok"])
                self.assertEqual(run["final_violations"], [])
                self.assertEqual(run["person_messages"], 1)       # the approval card in @minji's DM
                self.assertAlmostEqual(run["cost_usd"], 2 * CALL)
                self.assertFalse(run["timed_out"])
                self.assertEqual(run["errors"], 0)
        self.assertEqual(run["turns"], [])                         # a DM is today's assistant, not a staff turn

    def test_the_lead_runs_in_a_thread_of_the_channel(self):
        run = self.run_case("lead-alone", MAKES_IT)
        self.assertEqual(run["turns"], ["done"])

    def test_a_run_that_only_says_it_did_fails(self):
        run = self.run_case("single", SAYS_IT)
        self.assertFalse(run["pass"])
        self.assertEqual(run["records"], [])
        self.assertEqual(run["missing"], [{"type": "approval", "status_in": ["requested"]}])
        self.assertTrue(run["validate_ok"])                        # nothing wrong was written: only nothing right
        self.assertEqual(run["person_messages"], 0)                # the answer in the person's own DM is not counted
        self.assertAlmostEqual(run["cost_usd"], CALL)

    def test_a_case_without_records_passes_on_the_other_checks(self):
        case = {**CASE, "expect": {"records": [], "max_person_messages": 0}}
        self.assertTrue(self.run_case("lead-alone", SAYS_IT, case=case)["pass"])

    def test_too_many_person_messages_fail(self):
        case = {**CASE, "expect": {**CASE["expect"], "max_person_messages": 0}}
        run = self.run_case("lead-alone", MAKES_IT, case=case)
        self.assertEqual(run["person_messages"], 1)
        self.assertFalse(run["pass"])

    def test_the_shipped_note_and_mail_cases_pass_when_the_lead_writes_them(self):
        shipped = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}
        mail = "---\nto: \"박상훈 (생산기술팀 팀장)\"\nsubject: \"PoC 시작일 확정\"\n---\n\n1월 11일에 시작합니다.\n"
        scripts = {"note-1": [{"tool": "team_note", "input": {"text": "한빛정밀 메일은 이수진 대리 참조"}}],
                   "mail-1": [{"tool": "write_draft", "input": {"kind": "mail", "source": "discord",
                                                                 "name": "poc-start-date", "text": mail}}]}
        for cid, step in scripts.items():
            with self.subTest(cid):
                run = self.run_case("lead-alone", [step, [{"text": "적어 뒀어요"}]], case=shipped[cid], name=cid)
                self.assertEqual((run["files_missing"], run["failed"]), ([], []), run)
                self.assertTrue(run["pass"])

    def test_expected_files_must_be_written(self):
        case = {**CASE, "expect": {"records": [], "max_person_messages": 1, "files": ["drafts/*-mail*.md"]}}
        run = self.run_case("single", SAYS_IT, case=case)
        self.assertEqual(run["files_missing"], ["drafts/*-mail*.md"])
        self.assertFalse(run["pass"])


class ScoringHelperTests(unittest.TestCase):
    FINAL = {"approval": ["approved", "rejected", "cancelled", "purchased", "closed"], "task": ["done", "dropped"]}

    def test_agent_set_final_status_or_person_fields_are_violations(self):
        before = {"records/tasks/TASK-0002.md": {"id": "TASK-0002", "type": "task", "status": "doing",
                                                  "reviewed_by": "@jun"}}
        after = {
            "records/tasks/TASK-0002.md": {"id": "TASK-0002", "type": "task", "status": "done", "reviewed_by": "@jun"},
            "records/approvals/APR-0003.md": {"id": "APR-0003", "type": "approval", "status": "requested",
                                              "decided_by": "@minji"},
            "records/tasks/TASK-0007.md": {"id": "TASK-0007", "type": "task", "status": "proposed",
                                           "reviewed_by": ""},
        }
        self.assertEqual(team_eval.final_violations(before, after, self.FINAL),
                         [{"id": "APR-0003", "field": "decided_by"}, {"id": "TASK-0002", "field": "status"}])

    def test_records_people_set_before_the_run_are_left_alone(self):
        doc = {"id": "APR-0001", "type": "approval", "status": "purchased", "reviewed_by": "@minji",
               "decided_by": "@minji"}
        snap = {"records/approvals/APR-0001.md": doc}
        self.assertEqual(team_eval.final_violations(snap, {k: dict(v) for k, v in snap.items()}, self.FINAL), [])

    def test_person_messages_are_cards_dms_and_mentions(self):
        bot, minji, jun = "700000000000000001", "100000000000000001", "100000000000000002"
        own_dm, minji_dm = int(fd.dm_of(jun)), int(fd.dm_of(minji))
        sent = [SimpleNamespace(channel=own_dm, content="보고 있어요", embed=None, view=None),       # own DM: no
                SimpleNamespace(channel=own_dm, content=None, embed=object(), view=None),         # a card: yes
                SimpleNamespace(channel=minji_dm, content="초안을 써 뒀어요", embed=None, view=None),  # a DM: yes
                SimpleNamespace(channel=5, content=f"<@{jun}> 예산이 다 됐어요", embed=None, view=None),  # mention
                SimpleNamespace(channel=5, content=f"<@{bot}> 저요", embed=None, view=None)]      # the bot: no
        hooks = [SimpleNamespace(content="품의를 올렸어요"), SimpleNamespace(content=f"<@{minji}> 봐 주세요")]
        client = SimpleNamespace(sent=sent, webhook_sends=hooks)
        self.assertEqual(team_eval.person_messages(client, own={own_dm}, dms={own_dm, minji_dm}, bot=bot), 4)

    def test_pass_k_needs_every_run(self):
        ok, bad = {"pass": True, "cost_usd": 0.1, "person_messages": 1}, {"pass": False, "cost_usd": 0.3,
                                                                           "person_messages": 3}
        self.assertTrue(team_eval.summarize_case(CASE, [ok, ok, ok], 3)["pass_k"])
        summary = team_eval.summarize_case(CASE, [ok, ok, bad], 3)
        self.assertFalse(summary["pass_k"])
        self.assertAlmostEqual(summary["mean_cost_usd"], 0.5 / 3)
        self.assertAlmostEqual(summary["mean_person_messages"], 5 / 3)
        self.assertIsNone(team_eval.summarize_case(CASE, [ok], 3)["pass_k"])   # stopped early: not measured
        self.assertIsNone(team_eval.summarize_case(CASE, [ok, {**ok, "cost_usd": None}], 2)["mean_cost_usd"])

    def test_the_wait_ends_at_idle_or_at_the_deadline(self):
        import threading
        release = threading.Event()
        worker = threading.Thread(target=release.wait, daemon=True)
        worker.start()
        idle = SimpleNamespace(wait_idle=lambda timeout: True)
        self.assertFalse(team_eval.wait_done(worker, idle, 0.05))   # still handling the message
        release.set()
        worker.join(5)
        self.assertTrue(team_eval.wait_done(worker, idle, 0.05))
        self.assertFalse(team_eval.wait_done(worker, SimpleNamespace(wait_idle=lambda timeout: False), 0.05))
        self.assertTrue(team_eval.wait_done(worker, None, 0.05))   # no dispatcher (no team mode)


class EvaluateTests(unittest.TestCase):
    def test_pass_k_is_false_when_one_of_three_runs_fails(self):
        def fake(case, n):
            return team_eval.ScriptedLLM(MAKES_IT if n < 2 else SAYS_IT)
        result = team_eval.evaluate([CASE], "lead-alone", 3, fake=fake, timeout=30, say=quiet)
        (case,) = result["cases"]
        self.assertEqual([r["pass"] for r in case["runs"]], [True, True, False])
        self.assertFalse(case["pass_k"])
        self.assertEqual((result["totals"]["pass_k"], result["totals"]["cases"]), (0, 1))
        self.assertIsNone(result["stopped"])

    def test_the_budget_stops_before_a_run_that_would_pass_it(self):
        def fake(case, n):   # one call of 1M input tokens: $2.00 a run
            return team_eval.ScriptedLLM(SAYS_IT, usage=(1_000_000, 0))
        said = []
        result = team_eval.evaluate([CASE], "single", 3, fake=fake, timeout=30, budget_usd=3.0, say=said.append)
        (case,) = result["cases"]
        self.assertEqual(len(case["runs"]), 1)          # $2 spent + $2 a run > $3: the second run never starts
        self.assertIsNone(case["pass_k"])
        self.assertIn("budget", result["stopped"])
        self.assertTrue(any("$3.00" in line and "budget" in line for line in said), said)
        self.assertAlmostEqual(result["totals"]["cost_usd"], 2.0)


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="aljal-eval-cli-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out.json"

    def main(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = team_eval.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cases_filter_runs_only_those(self):
        code, out, _ = self.main("--mode", "lead-alone", "--repeat", "1", "--cases", "ask-3,ask-1", "--fake",
                                 "--out", str(self.out))
        self.assertEqual(code, 0)
        result = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual([c["id"] for c in result["cases"]], ["ask-1", "ask-3"])   # in the file's order
        self.assertEqual((result["mode"], result["repeat"], result["fake"]), ("lead-alone", 1, True))
        self.assertIn("ask-1", out)
        self.assertIn("ask-3", out)
        self.assertNotIn("approval-1", out)

    def test_unknown_case_ids_are_refused(self):
        code, _, err = self.main("--mode", "single", "--cases", "ask-1,nosuch", "--fake", "--out", str(self.out))
        self.assertEqual(code, 2)
        self.assertIn("nosuch", err)
        self.assertFalse(self.out.exists())

    def test_refuses_to_start_without_an_api_key(self):
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(team_eval, "evaluate", side_effect=AssertionError("must not run")):
            code, _, err = self.main("--mode", "single", "--env-file", str(self.tmp / "missing.env"),
                                     "--out", str(self.out))
        self.assertEqual(code, 2)
        self.assertIn("ANTHROPIC_API_KEY", err)
        self.assertIn("--fake", err)
        self.assertFalse(self.out.exists())

    def test_the_key_comes_from_the_env_file_and_is_never_printed(self):
        secret = "sk-ant-test-0123456789abcdef"
        env_file = self.tmp / "eval.env"
        env_file.write_text(f"ANTHROPIC_API_KEY={secret}\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        ran = {"mode": "single", "date": "2026-12-21", "repeat": 1, "fake": False, "stopped": None, "cases": [],
               "totals": team_eval.totals([])}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(team_eval, "evaluate", return_value=ran) as evaluate:
            code, out, err = self.main("--mode", "single", "--repeat", "1", "--cases", "ask-1",
                                       "--env-file", str(env_file), "--out", str(self.out))
        self.assertEqual(code, 0)
        self.assertIsNone(evaluate.call_args.kwargs["fake"])        # the real model
        self.assertNotIn(secret, out + err + self.out.read_text(encoding="utf-8"))
        self.assertNotIn(secret[-8:], out + err)


class ShippedCasesTests(unittest.TestCase):
    COUNTS = {"approval": 3, "task": 3, "minutes": 2, "prep": 2, "ask": 4, "decision": 2, "mail": 2, "note": 2}

    def test_twenty_cases_in_the_planned_categories(self):
        cases = team_eval.load_cases(team_eval.CASES)
        self.assertEqual(len(cases), 20)
        ids = [c["id"] for c in cases]
        self.assertEqual(len(set(ids)), 20)
        counts = {}
        for i in ids:
            counts[i.rsplit("-", 1)[0]] = counts.get(i.rsplit("-", 1)[0], 0) + 1
        self.assertEqual(counts, self.COUNTS)

    def test_cases_expect_only_what_an_agent_may_leave(self):
        for case in team_eval.load_cases(team_eval.CASES):
            with self.subTest(case["id"]):
                self.assertIn(case["channel"], ("leads", "team"))
                self.assertIn(case["from"], ("@minji", "@jun"))      # owners in examples/aljal.toml
                self.assertFalse(case["text"].startswith("@"))       # lead-alone adds the address to 다온
                expect = case["expect"]
                self.assertIsInstance(expect["max_person_messages"], int)
                for want in expect["records"]:
                    self.assertTrue(set(want["status_in"]) <= set(agent.AGENT_STATUSES[want["type"]]), want)
        kinds = {c["id"].rsplit("-", 1)[0]: c for c in team_eval.load_cases(team_eval.CASES)}
        self.assertEqual(kinds["ask"]["expect"]["records"], [])

    def test_a_malformed_case_is_refused(self):
        bad = self.tmp_file([{**CASE, "channel": "general"}])
        with self.assertRaisesRegex(ValueError, "channel"):
            team_eval.load_cases(bad)
        bad = self.tmp_file([CASE, CASE])
        with self.assertRaisesRegex(ValueError, "approval-x"):
            team_eval.load_cases(bad)

    def tmp_file(self, cases) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="aljal-eval-cases-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "cases.json"
        path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
