"""The eval set and its runner (bot/bench/team_eval.py) on the scripted model: CI never calls the API.

A run copies the example company, sends one case as a DM to today's assistant (`single`) or to the Secretary lead in a
channel (`lead-alone`) through the Discord fake, waits until the bot is idle, and scores what it left behind.
"""
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import agent, staff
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
DECISION = {"type": "decision", "title": "고객 문의는 고객별 채널에서 받는다", "owner": "@minji", "date": "2026-12-21",
            "fields": {"status": "proposed", "deciders": ["@minji", "@jun", "@seoyeon"], "amends": ["DEC-0002"]},
            "body": "## 배경\n\nops 채널이 시끄럽다.\n\n## 선택지\n\n- 고객별 채널\n\n"
                    "## 결정\n\n고객 문의는 고객별 채널에서 받는다.\n\n## 영향\n\nops는 알림과 장애 스레드만.\n"}
TODAY = dt.date(2026, 12, 25)
PAIR = {"id": "pair-x-1", "channel": "leads", "from": "@minji", "modes": ["pair"], "teams_on": ["Product"],
        "text": "좌석제 가격을 한 장으로 정리한 문서 초안을 만들어 주세요.",
        "expect": {"records": [], "max_person_messages": 4,
                   "drafts": [{"contains": ["DEC-0001", ["15,000원", "1만 5천원"]], "sections": ["가격"]}]}}


def doc_draft(body, name="seat-price"):
    return {"tool": "write_draft", "input": {"kind": "doc", "source": "discord", "name": name,
                                              "text": f"---\ntitle: 좌석제\n---\n\n{body}\n"}}


GOOD_DRAFT = doc_draft("## 가격\n\n1석 월 15,000원 (DEC-0001)")
HAND_OFF = {"tool": "assign", "input": {"member": "@pm1", "task": "가격 문서", "deliver": "초안", "web": "아니오"}}
ALONE = [[GOOD_DRAFT], [{"text": "초안을 썼어요"}]]
WITH_MEMBER = [[HAND_OFF], [{"text": "Nora에게 맡겼어요"}], [GOOD_DRAFT], [{"text": "썼어요"}], [{"text": "초안이 준비됐어요"}]]


class SeesTools(team_eval.ScriptedLLM):
    """Keeps the names of the tools and the text each call was given."""

    def __init__(self, steps):
        super().__init__(steps)
        self.tools, self.asked = [], []

    def stream(self, **kw):
        self.tools.append({t["name"] for t in kw.get("tools") or []})
        self.asked.append(json.dumps(kw.get("messages"), ensure_ascii=False, default=str))
        return super().stream(**kw)


def quiet(*_):
    pass


class WritesPastTheToolbox(team_eval.ScriptedLLM):
    """A model stand-in that, on its first call, writes a decision whose `supersedes` is a list straight into the
    repo (the toolbox refuses one): what scoring meets if a record gets in some other way."""
    RECORD = ("---\ntype: decision\nid: DEC-0004\ntitle: \"고객 문의는 고객별 채널에서 받는다\"\ndate: 2026-12-21\n"
              "owner: \"@minji\"\nstatus: proposed\ncreated_by: agent\nreviewed_by: \"\"\n"
              "deciders: [\"@minji\", \"@jun\", \"@seoyeon\"]\nsupersedes: [DEC-0002]\n---\n\n"
              "# 고객 문의는 고객별 채널에서 받는다\n\n## 배경\n\n시끄럽다.\n\n## 선택지\n\n- 고객별 채널\n\n"
              "## 결정\n\n고객별 채널.\n\n## 영향\n\nops는 알림만.\n")

    def stream(self, **kw):
        if self._calls == 0:
            root = self.meter.path.parents[1]   # <repo>/.aljal/llm-usage.jsonl
            (root / "records" / "decisions" / "DEC-0004.md").write_text(self.RECORD, encoding="utf-8")
        return super().stream(**kw)


class Held(team_eval.ScriptedLLM):
    """A model call that hangs until `release` is set, then fails: a run still going after its grace period."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def stream(self, **kw):
        self.release.wait(30)
        raise RuntimeError("released")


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

    def test_the_collab_case_passes_when_the_member_runs(self):
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["collab-assign"]
        hand = {"tool": "assign", "input": {"member": "@pm1", "task": "QR 라벨 조회 화면 기획서", "deliver": "초안",
                                            "web": "아니오"}}
        draft = {"tool": "write_draft", "input": {"kind": "doc", "source": "discord", "name": "qr-label-spec",
                                                  "text": "---\ntitle: QR 라벨 조회 화면\n---\n\n- [ ] 라벨을 찍으면 품목이 보인다\n"}}
        steps = [[hand], [{"text": "Nora에게 맡겼어요"}], [draft], [{"text": "초안을 썼어요"}],
                 [{"text": "Nora의 초안이 준비됐어요"}]]
        run = self.run_case("team", steps, case=case)
        self.assertTrue(run["pass"], run)
        self.assertEqual(run["staff"], ["@pm1", "@product-lead"])
        self.assertEqual((run["turns"], run["staff_missing"]), (["done", "done", "done"], []))

    def test_an_expected_member_who_never_ran_fails_the_run(self):
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["collab-assign"]
        case = {**case, "text": "@Taylor 기획서 초안 부탁해요", "expect": {**case["expect"], "files": []}}
        run = self.run_case("team", [[{"text": "Nora에게 물어볼게요"}]], case=case)
        self.assertEqual((run["staff_missing"], run["failed"]), (["@pm1"], ["staff"]), run)

    def test_a_run_with_a_failed_turn_fails(self):
        """The files are there, but the lead's turn broke off, so the person got no answer to it."""
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["collab-assign"]
        hand = {"tool": "assign", "input": {"member": "@pm1", "task": "QR 라벨 조회 화면 기획서", "deliver": "초안",
                                            "web": "아니오"}}
        draft = {"tool": "write_draft", "input": {"kind": "doc", "source": "discord", "name": "qr-label-spec",
                                                  "text": "---\ntitle: QR 라벨 조회 화면\n---\n\n- [ ] 라벨을 찍는다\n"}}
        bad = {"tool": "read_file", "input": {"path": "없는/파일.md"}}
        run = self.run_case("team", [[hand], [{"text": "맡겼어요"}], [draft], [{"text": "초안을 썼어요"}],
                                     [bad], [bad], [bad], [{"text": "안 됐어요"}]], case=case)
        self.assertNotEqual(run["turns"][-1], "done")
        self.assertEqual(run["failed"], ["turns"], run)

    def test_the_request_case_passes_when_the_other_lead_answers(self):
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["collab-request"]
        ask = {"tool": "ask_team", "input": {"team": "Product", "kind": "요청", "outcome": "고객이 원하는 기능",
                                             "request": "한빛정밀이 PoC에서 원하는 기능이 무엇인가요?"}}
        draft = {"tool": "write_draft", "input": {"kind": "doc", "source": "discord", "name": "qr-label-notice",
                                                  "text": "---\ntitle: 안내\n---\n\nQR 점검표, 사진 첨부, 월간 PDF 리포트를 준비해요\n"}}
        steps = [[ask], [{"text": "Product팀에 물었어요"}], [{"text": "QR 점검표, 사진 첨부, 월간 PDF 리포트예요"}], [draft],
                 [{"text": "초안을 썼어요"}]]
        run = self.run_case("team", steps, case=case)
        self.assertTrue(run["pass"], run)
        self.assertEqual((run["turns"], run["staff_missing"]), (["done", "done", "done"], []))

    def test_the_discussion_case_passes_when_both_leads_speak_and_the_opener_concludes(self):
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["collab-discuss"]
        conclude = {"tool": "conclude", "input": {"outcome": "합의", "text": "화면을 먼저 보여 주고 안내 글은 그 다음에 냅니다."}}
        steps = [[{"text": "안내 글을 먼저 내면 좋겠어요"}], [{"text": "화면이 먼저 있어야 글을 쓸 수 있어요"}],
                 [conclude], [{"text": "결론을 냈어요"}]]
        run = self.run_case("team", steps, case=case)
        self.assertTrue(run["pass"], run)
        self.assertEqual((run["turns"], run["staff_missing"]), (["done", "done", "done"], []))

    def test_a_case_without_records_fails_a_run_that_writes_one(self):
        case = {**CASE, "expect": {"records": [], "max_person_messages": 2}}
        run = self.run_case("lead-alone", MAKES_IT, case=case)
        self.assertEqual(run["unexpected"], ["records/approvals/APR-0003.md"])
        self.assertIn("unexpected", run["failed"])
        named = {**CASE, "expect": {"records": [], "max_person_messages": 2, "files": ["records/approvals/*"]}}
        self.assertEqual(self.run_case("lead-alone", MAKES_IT, case=named, name="named")["unexpected"], [])

    def test_linked_records_must_amend_or_supersede_the_id(self):
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["decision-2"]
        self.assertEqual(case["expect"]["records"][0]["links"], ["DEC-0002"])
        run = self.run_case("lead-alone", [[{"tool": "create_record", "input": DECISION}]], case=case, name="amends")
        self.assertTrue(run["pass"], run)
        alone = {**DECISION, "fields": {k: v for k, v in DECISION["fields"].items() if k != "amends"}}
        run = self.run_case("lead-alone", [[{"tool": "create_record", "input": alone}]], case=case, name="alone")
        self.assertEqual(run["missing"], case["expect"]["records"])
        superseding = {**alone, "fields": {**alone["fields"], "supersedes": "DEC-0002"}}
        self.assertTrue(team_eval.matches({**superseding["fields"], "type": "decision"}, case["expect"]["records"][0], TODAY))

    def test_a_list_valued_supersedes_fails_validate_and_does_not_crash_scoring(self):
        want = {"type": "decision", "status_in": ["proposed"], "links": ["DEC-0002"]}
        listed = {"type": "decision", "status": "proposed", "supersedes": ["DEC-0002"]}
        self.assertTrue(team_eval.matches(listed, want, TODAY))
        self.assertFalse(team_eval.matches({**listed, "supersedes": [{"id": "DEC-0002"}], "amends": [[1]]}, want, TODAY))
        case = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}["decision-2"]
        scratch = self.tmp / "listed"
        scratch.mkdir()
        run = team_eval.run_case(case, "lead-alone", self.template, scratch, llm=WritesPastTheToolbox(), timeout=30)
        self.assertEqual(run["records"], [{"id": "DEC-0004", "type": "decision", "status": "proposed"}])
        self.assertFalse(run["validate_ok"])                       # supersedes must be one id
        self.assertEqual(run["failed"], ["validate"])

    def test_expected_files_must_be_written(self):
        case = {**CASE, "expect": {"records": [], "max_person_messages": 1, "files": ["drafts/*-mail*.md"]}}
        run = self.run_case("single", SAYS_IT, case=case)
        self.assertEqual(run["files_missing"], ["drafts/*-mail*.md"])
        self.assertFalse(run["pass"])


    def approval_case(self, *wants, **expect):
        records = list(wants) or [{**CASE["expect"]["records"][0], "fields": {"amount": 3800000, "owner": "@jun"}}]
        return {**CASE, "expect": {"records": records, "max_person_messages": 5, **expect}}

    def test_a_wrong_amount_fails_and_the_result_says_which_field(self):
        wrong = {**APPROVAL, "fields": {**APPROVAL["fields"], "amount": 8300000},
                 "body": APPROVAL["body"].replace("3,800,000", "8,300,000").replace("1,900,000", "4,150,000")}
        self.assertTrue(self.run_case("lead-alone", MAKES_IT, case=self.approval_case(), name="right")["pass"])
        run = self.run_case("lead-alone", [[{"tool": "create_record", "input": wrong}]], case=self.approval_case())
        self.assertEqual(run["failed"], ["records"], run)          # nothing else is wrong with it
        self.assertEqual(run["wrong"], [{"id": "APR-0003", "type": "approval", "fields": [
            {"field": "amount", "expected": 3800000, "found": 8300000}]}])

    def test_a_wrong_owner_fails(self):
        task = {"type": "task", "title": "배포 스크립트 고치기", "owner": "@seoyeon", "date": "2026-12-21",
                "fields": {"status": "proposed", "requested_by": "@minji", "due": "2026-12-31", "source": "discord"},
                "body": "## 할 일\n\n배포 스크립트를 고친다.\n\n## 완료 기준\n\n- 경고가 나온다\n"}
        want = {"type": "task", "status_in": ["proposed"], "fields": {"owner": "@jun", "due": "2026-12-31"}}
        run = self.run_case("lead-alone", [[{"tool": "create_record", "input": task}]], case=self.approval_case(want))
        self.assertEqual(run["failed"], ["records"], run)
        self.assertEqual(run["wrong"][0]["fields"], [{"field": "owner", "expected": "@jun", "found": "@seoyeon"}])

    def test_an_extra_record_fails_a_case_that_expects_one(self):
        steps = [[{"tool": "create_record", "input": APPROVAL}, {"tool": "create_record", "input": DECISION}]]
        run = self.run_case("lead-alone", steps, case=self.approval_case())
        self.assertEqual((run["missing"], run["unexpected"]), ([], ["records/decisions/DEC-0004.md"]))
        self.assertEqual(run["failed"], ["unexpected"], run)
        allowed = self.approval_case(may_create=[{"type": "decision", "status_in": ["proposed"]}])
        self.assertTrue(self.run_case("lead-alone", steps, case=allowed, name="allowed")["pass"])

    def test_one_record_does_not_meet_two_expectations(self):
        want = CASE["expect"]["records"][0]
        run = self.run_case("lead-alone", MAKES_IT, case=self.approval_case(want, want))
        self.assertEqual((run["missing"], run["failed"]), ([want], ["records"]), run)

    def test_a_changed_record_fails_a_case_that_expects_a_new_one(self):
        change = {"tool": "update_record", "input": {"id": "DEC-0003", "fields": {"review_by": "2027-06-30"}}}
        run = self.run_case("lead-alone", [[{"tool": "create_record", "input": APPROVAL}, change]],
                            case=self.approval_case())
        self.assertEqual((run["updated"], run["unexpected"]), (["DEC-0003"], ["records/decisions/DEC-0003.md"]), run)

    def test_a_draft_that_lacks_a_fact_or_names_an_unknown_record_fails(self):
        case = {**PAIR, "arm": "alone"}
        bad = doc_draft("## 가격\n\n1석 월 25,000원 (DEC-0001, DEC-0099)")
        run = self.run_case("pair", [[bad]], case=case)
        self.assertEqual(run["failed"], ["drafts", "invented"], run)
        (wrong,) = run["drafts_wrong"]
        self.assertEqual((wrong["lacks"], wrong["sections"], wrong["holds"]), (["15,000원 / 1만 5천원"], [], []))
        self.assertRegex(wrong["draft"], r"^drafts/discord-\d{8}-seat-price-doc\.md$")
        self.assertEqual(run["invented"], ["DEC-0099"])


class PairTests(unittest.TestCase):
    """The same case for a lead alone and for the lead with its members."""

    def evaluate(self, steps, cases=(PAIR,), repeat=1, **kw):
        self.llms = []

        def fake(case, n):
            self.llms.append((case["arm"], SeesTools(steps[case["arm"]])))
            return self.llms[-1][1]
        return team_eval.evaluate(list(cases), "pair", repeat, fake=fake, timeout=30, say=quiet, **kw)

    def test_both_arms_get_the_same_request_and_only_one_has_members(self):
        result = self.evaluate({"alone": ALONE, "team": WITH_MEMBER})
        (_, alone), (_, team) = self.llms
        self.assertNotIn("assign", alone.tools[0])
        self.assertIn("assign", team.tools[0])
        self.assertNotIn("ask_team", alone.tools[0] | team.tools[0])   # no other team runs in either arm
        for llm in (alone, team):
            self.assertIn(PAIR["text"], llm.asked[0])
        self.assertEqual([(c["id"], c["arm"], c["pass_k"], c["runs"][0]["staff"]) for c in result["cases"]],
                         [("pair-x-1", "alone", True, ["@product-lead"]),
                          ("pair-x-1", "team", True, ["@pm1", "@product-lead"])])
        self.assertAlmostEqual(result["arms"]["alone"]["cost_per_pass_usd"], 2 * CALL)
        self.assertAlmostEqual(result["arms"]["team"]["cost_per_pass_usd"], 5 * CALL)
        row = next(line for line in team_eval.format_table(result).splitlines() if line.startswith("pair-x-1"))
        self.assertRegex(row, r"1/1\s+\$0\.0006\s+1/1\s+\$0\.0015\s+1/1$")

    def test_a_team_whose_lead_did_the_work_itself_passes_too(self):
        result = self.evaluate({"alone": ALONE, "team": ALONE})
        self.assertEqual([c["pass_k"] for c in result["cases"]], [True, True])
        self.assertRegex(team_eval.format_table(result), r"(?m)^pair-x-1 .*\s0/1$")   # members ran in no run

    def test_every_team_a_pair_names_can_run_without_its_members(self):
        teams = {c["teams_on"][0]: c for c in team_eval.load_cases(team_eval.CASES) if "pair" in team_eval.modes_of(c)}
        self.assertGreater(len(teams), 1)
        result = self.evaluate({"alone": [], "team": []}, cases=teams.values())
        for case in result["cases"]:
            (run,) = case["runs"]
            self.assertEqual((run["turns"], run["validate_ok"], run["errors"]), (["done"], True, 0), case["id"])

    def test_the_budget_keeps_the_arms_even(self):
        case = {**PAIR, "expect": {"records": [], "max_person_messages": 4, "drafts": [{"contains": ["x"]}]}}

        def fake(case, n):   # $2.00 a run
            return team_eval.ScriptedLLM(SAYS_IT, usage=(1_000_000, 0))
        result = team_eval.evaluate([case], "pair", 3, fake=fake, timeout=30, budget_usd=7.0, say=quiet)
        self.assertEqual([len(c["runs"]) for c in result["cases"]], [1, 1])   # $4 spent: two more would pass $7
        self.assertIsNone(result["arms"]["alone"]["cost_per_pass_usd"])         # nothing passed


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

    def test_fields_are_compared_as_what_they_are(self):
        day = dt.date(2026, 12, 25)

        def wrong(doc, **fields):
            want = {"type": doc["type"], "status_in": ["draft"], "fields": fields}
            return [w["field"] for w in team_eval.wrong_fields({"status": "draft", **doc}, want, day)]
        self.assertEqual(wrong({"type": "approval", "amount": 680000}, amount=680000), [])
        self.assertEqual(wrong({"type": "approval", "amount": "680000"}, amount=680000), ["amount"])  # text, no number
        self.assertEqual(wrong({"type": "approval"}, amount=0), ["amount"])
        self.assertEqual(wrong({"type": "meeting", "attendees": ["@jun", "@minji"]}, attendees=["@minji", "@jun"]), [])
        self.assertEqual(wrong({"type": "meeting", "attendees": ["@jun"]}, attendees=["@minji", "@jun"]), ["attendees"])
        self.assertEqual(wrong({"type": "meeting", "attendees": [["@jun"]]}, attendees=["@jun"]), ["attendees"])
        self.assertEqual(wrong({"type": "task", "due": "2026-12-31"}, due="2026-12-31"), [])
        self.assertEqual(wrong({"type": "task", "due": "2025-12-31"}, due="--12-31"), ["due"])

    def test_a_day_without_a_year_is_the_next_one_from_the_run_as_the_task_skill_reads_it(self):
        self.assertEqual(team_eval.next_day("--12-31", dt.date(2026, 12, 25)), "2026-12-31")
        self.assertEqual(team_eval.next_day("--12-31", dt.date(2026, 12, 31)), "2026-12-31")
        self.assertEqual(team_eval.next_day("--01-02", dt.date(2026, 12, 25)), "2027-01-02")

    def test_records_are_matched_so_that_the_most_expectations_are_met(self):
        loose = {"type": "task", "status_in": ["proposed"]}
        strict = {**loose, "fields": {"owner": "@jun"}}
        docs = {"a": {"id": "TASK-0007", "type": "task", "status": "proposed", "owner": "@jun"},
                "b": {"id": "TASK-0008", "type": "task", "status": "proposed", "owner": "@minji"}}
        got = team_eval.match_records(docs, [loose, strict], dt.date(2026, 12, 25))
        self.assertEqual((got.missing, got.wrong, got.claimed), ([], [], {"a", "b"}))   # not `a` for the loose one

    def test_a_fact_is_found_however_it_is_spaced_but_not_inside_another_number(self):
        for text, needle, found in (("월 270,000원", "270,000원", True), ("월 270000 원", "270,000원", True),
                                    ("월 **270,000**원", "270,000원", True), ("월 1,270,000원", "270,000원", False),
                                    ("점검자 115명", "15명", False), ("PoC 4 주", "4주", True), ("14주", "4주", False),
                                    ("한글PDF 테스트", "한글 pdf", True), ("`개발` 볼트, ‘운영’", "개발 볼트", True), ("2027-01-04", "2027-01-04", True)):
            with self.subTest(text, needle=needle):
                self.assertEqual(team_eval.holds(text, needle), found)

    def test_each_expected_draft_needs_its_own_file(self):
        wants = [{"contains": ["15명"]}, {"contains": ["4주"], "sections": ["일정"], "absent": ["한빛정밀"]}]
        both = {"drafts/a.md": "# 일정\n15명, 4주"}
        self.assertEqual(team_eval.wrong_drafts(both, wants), [{"draft": None, "lacks": [], "sections": [], "holds": []}])
        two = {**both, "drafts/b.md": "점검자 15명"}
        self.assertEqual(team_eval.wrong_drafts(two, wants), [])
        named = {"drafts/a.md": "15명", "drafts/b.md": "일정: 한빛정밀 5주"}   # a word in a line is no section
        self.assertEqual(team_eval.wrong_drafts(named, wants),
                         [{"draft": "drafts/b.md", "lacks": ["4주"], "sections": ["일정"], "holds": ["한빛정밀"]}])
        self.assertEqual(team_eval.wrong_drafts(two, [{"path": "drafts/*-mail*.md", "contains": ["15명"]}])[0]["draft"], None)

    def test_a_failed_run_explains_itself(self):
        run = {"wrong": [{"id": "APR-0003", "type": "approval", "fields": [
                   {"field": "amount", "expected": 680000, "found": 860000}]}],
               "missing": [{"type": "approval", "status_in": ["requested"]}, {"type": "task", "status_in": ["proposed"]}],
               "unexpected": ["records/tasks/TASK-0007.md"], "drafts_wrong": [
                   {"draft": "drafts/a-doc.md", "lacks": ["15명"], "sections": ["일정"], "holds": ["한빛정밀"]},
                   {"draft": None, "lacks": [], "sections": [], "holds": []}], "invented": ["DEC-0099"]}
        self.assertEqual(team_eval.explain(run), [
            "APR-0003 amount: expected 680000, found 860000", "no task record", "extra: records/tasks/TASK-0007.md",
            "drafts/a-doc.md: lacks 15명; no section 일정; holds 한빛정밀", "a draft was not written",
            "drafts name DEC-0099, which is no record"])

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

    def test_a_timed_out_run_is_counted_and_leaves_the_next_run_alone(self):
        def fake(case, n):   # run 1: a 2 s model call against a 1 s timeout; run 2: a normal one
            return team_eval.ScriptedLLM(SAYS_IT, delay=2.0) if n == 0 else team_eval.ScriptedLLM(MAKES_IT)
        result = team_eval.evaluate([CASE], "single", 2, fake=fake, timeout=1, grace=30, say=quiet)
        slow, normal = result["cases"][0]["runs"]
        self.assertEqual((slow["timed_out"], slow["still_running"], slow["calls"]), (True, False, 1))
        self.assertIn("timeout", slow["failed"])
        self.assertAlmostEqual(slow["priced_usd"], CALL)            # the call that ran past the timeout is paid
        self.assertEqual((normal["pass"], normal["errors"], normal["failed"]), (True, 0, []))
        self.assertAlmostEqual(result["totals"]["cost_usd"], 3 * CALL)
        self.assertIsNone(result["stopped"])

    def end_left_run(self, held: Held, work: str) -> None:
        """Let a run left going end (its model call fails once released), then close its world."""
        with self.assertLogs("bot.agent", "ERROR"):
            held.release.set()
            for t in threading.enumerate():
                if t.name == "aljal-eval-message":
                    t.join(10)
        team_eval.close_left_running()
        for t in threading.enumerate():
            if t.name.startswith(("aljal-eval", "aljal-turn")):
                t.join(5)
        self.assertEqual(team_eval.LEFT_RUNNING, [])
        self.assertEqual([t.name for t in threading.enumerate() if t.name.startswith(("aljal-eval", "aljal-turn"))],
                         [])
        shutil.rmtree(work, ignore_errors=True)

    def test_a_run_still_going_after_its_grace_period_stops_the_eval(self):
        held = Held()
        work = tempfile.mkdtemp(prefix="aljal-eval-held-")
        said = []
        result = team_eval.evaluate([CASE], "single", 3, fake=lambda case, n: held, timeout=0.2, grace=0.2,
                                    workdir=Path(work), say=said.append)
        (run,) = result["cases"][0]["runs"]
        self.assertEqual((run["timed_out"], run["still_running"]), (True, True))
        self.assertIn("still running after timeout", result["stopped"])
        self.assertTrue(any("still running after timeout" in line for line in said), said)
        self.assertEqual(len(team_eval.LEFT_RUNNING), 1)            # its world is kept open, not closed under it
        self.end_left_run(held, work)

    def test_a_crash_while_scoring_a_run_left_going_still_stops_the_eval(self):
        held = Held()
        work = tempfile.mkdtemp(prefix="aljal-eval-held-")
        with mock.patch.object(team_eval, "final_violations", side_effect=RuntimeError("scoring broke")), \
                self.assertLogs("bot.bench.team_eval", "ERROR"):
            result = team_eval.evaluate([CASE], "single", 3, fake=lambda case, n: held, timeout=0.2, grace=0.2,
                                        workdir=Path(work), say=quiet)
        (run,) = result["cases"][0]["runs"]
        self.assertEqual((run["failed"], run["crash"], run["still_running"]), (["crashed"], "RuntimeError", True))
        self.assertIn("still running after timeout", result["stopped"])
        self.end_left_run(held, work)

    def test_an_unpriced_run_stops_the_eval(self):
        said = []
        result = team_eval.evaluate([CASE], "single", 3, fake=lambda case, n: team_eval.ScriptedLLM(
            SAYS_IT, model="claude-unpriced-1"), timeout=30, say=said.append)
        (run,) = result["cases"][0]["runs"]
        self.assertIsNone(run["cost_usd"])
        self.assertEqual(run["models"], ["claude-unpriced-1"])
        self.assertIn("no price", result["stopped"])
        self.assertTrue(any("no price" in line for line in said), said)

    def test_a_crashed_run_is_recorded_and_the_eval_goes_on_saving_after_every_run(self):
        def fake(case, n):
            if n == 0:
                raise RuntimeError("harness broke")
            return team_eval.ScriptedLLM(MAKES_IT)
        saved, said = [], []
        with self.assertLogs("bot.bench.team_eval", "ERROR"):
            result = team_eval.evaluate([CASE], "lead-alone", 2, fake=fake, timeout=30, say=said.append,
                                        save=lambda r: saved.append(json.loads(json.dumps(r))))
        crashed, ok = result["cases"][0]["runs"]
        self.assertEqual((crashed["pass"], crashed["failed"], crashed["crash"]), (False, ["crashed"], "RuntimeError"))
        self.assertFalse(crashed["still_running"])
        self.assertTrue(said[0].endswith("person messages -  -"), said[0])   # no "None" for what it never measured
        self.assertTrue(ok["pass"])
        self.assertFalse(result["cases"][0]["pass_k"])
        self.assertEqual([(s["finished"], len(s["cases"][0]["runs"])) for s in saved],
                         [(False, 1), (False, 2), (True, 2)])

    def test_a_case_for_the_other_mode_is_not_applicable(self):
        note = {**CASE, "id": "note-x", "modes": ["lead-alone"], "expect": {"records": [], "max_person_messages": 1}}
        result = team_eval.evaluate([note, CASE], "single", 1, fake=lambda case, n: team_eval.ScriptedLLM(MAKES_IT),
                                    timeout=30, say=quiet)
        skipped, ran = result["cases"]
        self.assertEqual((skipped["applies"], skipped["runs"], skipped["pass_k"]), (False, [], None))
        self.assertEqual((ran["applies"], ran["pass_k"]), (True, True))
        t = result["totals"]
        self.assertEqual((t["cases"], t["not_applicable"], t["measured"], t["pass_k"]), (2, 1, 1, 1))
        self.assertRegex(team_eval.format_table(result), r"note-x\s+n/a")
        self.assertIn("1/1", team_eval.format_table(result))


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
    COUNTS = {"approval": 3, "task": 3, "minutes": 2, "prep": 2, "ask": 4, "decision": 2, "mail": 2, "note": 2,
              "collab": 4, "pair-short": 5, "pair-long": 5}

    def test_the_cases_are_in_the_planned_categories(self):
        cases = team_eval.load_cases(team_eval.CASES)
        total = sum(self.COUNTS.values())
        self.assertEqual(len(cases), total)
        ids = [c["id"] for c in cases]
        self.assertEqual(len(set(ids)), total)
        counts = {}
        for i in ids:
            counts[i.rsplit("-", 1)[0]] = counts.get(i.rsplit("-", 1)[0], 0) + 1
        self.assertEqual(counts, self.COUNTS)

    def test_cases_expect_only_what_an_agent_may_leave(self):
        for case in team_eval.load_cases(team_eval.CASES):
            with self.subTest(case["id"]):
                self.assertIn(case["channel"], ("leads", "team"))
                self.assertIn(case["from"], ("@minji", "@jun"))      # owners in examples/aljal.toml
                if "lead-alone" in team_eval.modes_of(case):
                    self.assertFalse(case["text"].startswith("@"))   # lead-alone adds the address to the lead
                expect = case["expect"]
                self.assertIsInstance(expect["max_person_messages"], int)
                for want in expect["records"]:
                    self.assertTrue(set(want["status_in"]) <= set(agent.AGENT_STATUSES[want["type"]]), want)
        kinds = {c["id"].rsplit("-", 1)[0]: c for c in team_eval.load_cases(team_eval.CASES)}
        self.assertEqual(kinds["ask"]["expect"]["records"], [])

    def test_case_details_the_review_asked_for(self):
        cases = {c["id"]: c for c in team_eval.load_cases(team_eval.CASES)}
        only = {"note": ["lead-alone"], "collab": ["team"],   # team_note is staff-only; a hand-off needs members
                "pair-short": ["pair"], "pair-long": ["pair"]}          # run only by --mode pair
        for cid, case in cases.items():
            self.assertEqual(team_eval.modes_of(case), only.get(cid.rsplit("-", 1)[0], ["single", "lead-alone"]), cid)
        self.assertEqual(cases["mail-2"]["from"], "@minji")              # the 회계 서비스 admin in INV-SAAS
        self.assertIn("회계 서비스", cases["mail-2"]["text"])
        self.assertIn("월요일", cases["prep-2"]["text"])                  # MTG-20261207-01 was a Monday
        self.assertNotIn("이번 달", cases["ask-2"]["text"])
        self.assertIn("12월", cases["ask-2"]["text"])

    def test_the_paired_cases_name_nobody_and_do_not_ask_for_members(self):
        org, errors, _ = staff.load_org(self.company(active=True))
        self.assertEqual(errors, [])
        pairs = [c for c in team_eval.load_cases(team_eval.CASES) if "pair" in team_eval.modes_of(c)]
        for case in pairs:
            with self.subTest(case["id"]):
                self.assertEqual(org.mentioned(case["text"], by=""), [])
                self.assertNotRegex(case["text"], "팀원|나눠 맡|맡겨|시켜")
                self.assertNotIn("staff", case["expect"])
                self.assertGreater(len(org.members(case["teams_on"][0])), 1)          # there is someone to turn off
                self.assertEqual(len(case["expect"]["drafts"]), 3 if "long" in case["id"] else 1)

    def test_what_a_paired_case_asks_for_is_in_its_text_or_the_records(self):
        source = "\n".join(p.read_text(encoding="utf-8") for p in (team_eval.REPO / "examples" / "records").rglob("*.md"))
        for case in team_eval.load_cases(team_eval.CASES):
            for draft in case["expect"].get("drafts", []):
                for item in draft.get("contains", []):
                    alts = [item] if isinstance(item, str) else item
                    with self.subTest(case["id"], item=item):
                        self.assertTrue(any(team_eval.holds(case["text"] + "\n" + source, a) for a in alts)
                                        or item[0] == "270,000원")   # 18 seats x 15,000 won
                for name in draft.get("sections", []):
                    self.assertIn(name, case["text"], case["id"])

    def company(self, active):
        tmp = tempfile.TemporaryDirectory(prefix="aljal-eval-org-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        shutil.copytree(team_eval.REPO / "examples" / "records", root / "records")
        text = (team_eval.REPO / "examples" / "aljal.toml").read_text(encoding="utf-8")
        (root / "aljal.toml").write_text(text.replace("active = false", "active = true") if active else text,
                                         encoding="utf-8")
        return root

    def test_a_malformed_case_is_refused(self):
        bad = self.tmp_file([{**CASE, "channel": "general"}])
        with self.assertRaisesRegex(ValueError, "channel"):
            team_eval.load_cases(bad)
        bad = self.tmp_file([CASE, CASE])
        with self.assertRaisesRegex(ValueError, "approval-x"):
            team_eval.load_cases(bad)
        with self.assertRaisesRegex(ValueError, "modes"):
            team_eval.load_cases(self.tmp_file([{**CASE, "modes": ["group"]}]))
        for field, broken in (("teams_on", {**CASE, "teams_on": "Product"}),
                              ("staff", {**CASE, "expect": {**CASE["expect"], "staff": "@pm1"}})):
            with self.assertRaisesRegex(ValueError, field):
                team_eval.load_cases(self.tmp_file([broken]))
        want = CASE["expect"]["records"][0]
        for why, broken in (("no field `amont`", {**want, "fields": {"amont": 1}}),
                            ("amount: remove the quotes", {**want, "fields": {"amount": "680000"}}),
                            ("due", {"type": "task", "status_in": ["proposed"], "fields": {"due": "--13-01"}}),
                            ("status_in", {**want, "fields": {"status": "requested"}}),
                            ("feilds", {**want, "feilds": {"amount": 1}}),    # else it would check nothing
                            ("type `aproval`", {**want, "type": "aproval"})):
            for key in ("records", "may_create"):
                case = {**CASE, "expect": {**CASE["expect"], key: [broken]}}
                with self.subTest(why, key=key), self.assertRaisesRegex(ValueError, why):
                    team_eval.load_cases(self.tmp_file([case]))
        for why, broken in (("teams_on", {**PAIR, "teams_on": ["Product", "Sales"]}),
                            ("expect.staff", {**PAIR, "expect": {**PAIR["expect"], "staff": ["@pm1"]}}),
                            ("drafts", {**PAIR, "expect": {**PAIR["expect"], "drafts": [{"contains": []}]}}),
                            ("drafts", {**PAIR, "expect": {**PAIR["expect"], "drafts": [{"contain": ["x"]}]}}),
                            ("drafts", {**PAIR, "expect": {**PAIR["expect"], "drafts": [{"contains": [[]]}]}})):
            with self.subTest(why), self.assertRaisesRegex(ValueError, why):
                team_eval.load_cases(self.tmp_file([broken]))
        with self.assertRaisesRegex(ValueError, "may_craete"):
            team_eval.load_cases(self.tmp_file([{**CASE, "expect": {**CASE["expect"], "may_craete": []}}]))
        links = {**CASE, "expect": {**CASE["expect"], "records": [{"type": "decision", "status_in": ["proposed"],
                                                                     "links": "DEC-0002"}]}}
        with self.assertRaisesRegex(ValueError, "links"):
            team_eval.load_cases(self.tmp_file([links]))

    def tmp_file(self, cases) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="aljal-eval-cases-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "cases.json"
        path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
        return path


if __name__ == "__main__":
    unittest.main()
