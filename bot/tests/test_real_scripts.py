"""The whole write path against this repository's real scripts/, schemas/ and templates/.

The other tests use stand-in scripts; these prove the bot's frontmatter, ids and button
writes pass the real validate.py for the task, approval and expense types.
"""
import datetime as dt
import json
import re
import unittest
from unittest import mock

from bot import approvals, cards, expense_checks
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import load_app_config
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes
from bot.tests.test_actions import press, submit

SHA = "b" * 64
APPROVAL_BODY = ("## 목적\n\n개발용 노트북 교체\n\n## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n"
                 "| 노트북 | 1 | 1,500,000 | 1,500,000 |\n\n## 첨부\n\n- 견적서 (메일)\n")


@unittest.skipUnless((fakes.REPO / "schemas" / "expense.schema.json").exists(), "expense schema not on this branch")
class RealWritePathTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.config = lambda: load_app_config(self.root)
        self.actions = Actions(self.store, self.people, SlackMessenger(self.slack), State(self.root / ".aljal/state.db"),
                               self.config, clock=fakes.fixed_clock(hour=9, minute=5))

    def box(self, requester="@seoyeon", slack="U0SEO", **kw) -> Toolbox:
        ctx = RunContext(flow="t", requester=requester, requester_user=slack, channel="D1", thread=None,
                         today=dt.date(2026, 12, 7), private=True, **kw)
        return Toolbox(self.store, self.people, self.config(), ctx, PendingQuestions())

    def ok(self, result: dict) -> str:
        text = result["content"][0]["text"]
        self.assertNotIn("is_error", result, text)
        return text

    def validate_all(self):
        proc = self.store.run_script("validate.py", "records")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_approval_then_receipt(self):
        self.ok(self.box().create_record({"type": "approval", "title": "노트북 교체", "owner": "@seoyeon",
                                          "date": "2026-12-07", "body": APPROVAL_BODY,
                                          "fields": {"amount": 1500000, "payment_method": "corp_card",
                                                     "vendor": "하늘전자"}}))
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", "U0MINJI")), "ok")
        apr = self.store.read("APR-0001")[0]
        self.assertEqual((apr["status"], apr["decided_by"], apr["decided_at"]), ("approved", "@minji", "2026-12-08 09:05"))

        rel = f"attachments/receipts/2026/12/{SHA}.jpg"
        (self.root / rel).parent.mkdir(parents=True)
        (self.root / rel).write_bytes(b"jpeg")
        tb = self.box(attachment=rel, sha256=SHA, extra_paths=[rel])
        self.ok(tb.create_record({"type": "expense", "title": "하늘전자 · 노트북", "owner": "@seoyeon",
                                  "date": "2026-12-07", "body": "## 용도\n\n개발용 노트북 교체 (APR-0001)",
                                  "fields": {"amount": "1,490,000원", "vat": 135454, "merchant": "하늘전자",
                                             "payment_method": "corp_card", "card_last4": "0482",
                                             "approval_no": "30012345", "evidence": "card_slip",
                                             "category": "소모품비", "approval": "APR-0001"}}))
        text = self.store.path_of("EXP-20261207-01").read_text(encoding="utf-8")
        self.assertIn('card_last4: "0482"', text)
        self.assertIn("amount: 1490000", text)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-01", "U0SEO")), "ok")
        apr = self.store.read("APR-0001")[0]
        self.assertEqual((apr["status"], apr["expenses"]), ("purchased", ["EXP-20261207-01"]))
        self.validate_all()
        self.assertEqual(fakes.git_status(self.root), "")

    def test_one_blank_line_in_a_record_stops_neither_the_brief_nor_the_buttons(self):
        self.test_approval_then_receipt()
        path = self.store.path_of("EXP-20261207-01")
        for key in ("approval", "title", "status", "owner"):
            with self.subTest(key=key):
                before = path.read_text(encoding="utf-8")
                path.write_text(re.sub(rf"(?m)^{key}:.*$", f"{key}:", before), encoding="utf-8")
                fakes._git(self.root, "commit", "-qam", "edited by hand")
                for script, *args in (("report.py", "records", "--today", "2026-12-08"), ("spend.py",),
                                      ("mywork.py", "records", "--owner", "@seoyeon", "--today", "2026-12-08")):
                    proc = self.store.run_script(script, *args)
                    self.assertEqual(proc.returncode, 0, proc.stderr[-300:])
                self.assertEqual(approvals.money(self.store, "APR-0001")["approved"], 1500000)
                self.assertTrue(self.store.search_sql("SELECT count(*) FROM docs"))
                path.write_text(before, encoding="utf-8")
                fakes._git(self.root, "commit", "-qam", "back")

    def test_two_step_approval(self):
        body = APPROVAL_BODY.replace("1,500,000", "5,000,000")
        (self.root / "aljal.toml").write_text(fakes.TOML, encoding="utf-8")
        self.ok(self.box().create_record({"type": "approval", "title": "서버 구매", "owner": "@seoyeon",
                                          "date": "2026-12-07", "body": body,
                                          "fields": {"amount": 5000000, "payment_method": "transfer"}}))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", "U0MINJI")), "ok")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", "U0JUN")), "ok")
        apr = self.store.read("APR-0001")[0]
        self.assertEqual((apr["status"], apr["approver"], apr["decided_by"]), ("approved", "@jun", "@jun"))
        self.validate_all()

    def test_after_the_fact_approval_passes_the_real_validator(self):
        rel = f"attachments/receipts/2026/12/{SHA}.jpg"
        (self.root / rel).parent.mkdir(parents=True)
        (self.root / rel).write_bytes(b"jpeg")
        self.ok(self.box(attachment=rel, sha256=SHA, extra_paths=[rel]).create_record({
            "type": "expense", "title": "하늘전자 · 모니터", "owner": "@seoyeon", "date": "2026-12-07",
            "body": "## 용도\n\n디자인 검수용 모니터", "fields": {"amount": 450000, "merchant": "하늘전자",
                                                         "payment_method": "corp_card", "evidence": "card_slip",
                                                         "category": "소모품비"}}))
        self.assertEqual(self.actions.send_card("EXP-20261207-01"), "sent")
        buttons = [e["action_id"] for b in self.slack.posts_to("DU0SEO")[0]["blocks"] if b["type"] == "actions"
                   for e in b["elements"]]
        self.assertIn(cards.EXPENSE_LATE_APPROVAL, buttons)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261207-01", "U0SEO")), "ok")
        apr = self.store.read("APR-0001")[0]
        self.assertEqual((apr["status"], apr["approver"], apr["expenses"]), ("requested", "@minji", ["EXP-20261207-01"]))
        self.validate_all()
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-01", "U0SEO")), "ok")
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_APPROVE, "APR-0001", "U0MINJI")), "ok")
        self.assertEqual(self.store.read("APR-0001")[0]["status"], "purchased")
        self.validate_all()
        self.assertEqual(fakes.git_status(self.root), "")

    def test_reject_with_a_reason_passes_the_real_validator(self):
        self.ok(self.box().create_record({"type": "approval", "title": "노트북 교체", "owner": "@seoyeon",
                                          "date": "2026-12-07", "body": APPROVAL_BODY,
                                          "fields": {"amount": 1500000, "payment_method": "corp_card",
                                                     "status": "requested"}}))
        self.assertEqual(self.actions.on_click(press(cards.APPROVAL_REJECT, "APR-0001", "U0MINJI")), "modal")
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_APPROVAL_REJECT, "APR-0001", "U0MINJI",
                                                     "다음 분기 예산으로")), "ok")
        self.assertEqual(self.store.read("APR-0001")[0]["status"], "rejected")
        self.validate_all()

    def test_task_lifecycle(self):
        self.ok(self.box(requester="@minji", slack="U0MINJI").create_record({
            "type": "task", "title": "견적서를 고객사에 보내기", "owner": "@seoyeon", "date": "2026-12-07",
            "fields": {"due": "2026-12-11", "due_text": "금요일까지", "quote": "@seoyeon 견적서 금요일까지"},
            "body": "## 할 일\n\n견적서를 보낸다.\n\n## 완료 기준\n\n고객사가 받았다고 답한다."}))
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        self.assertTrue(self.store.read("TASK-0001")[0]["slack_ts"])
        self.assertEqual(self.actions.on_click(press(cards.TASK_ACCEPT, "TASK-0001", "U0SEO")), "ok")
        self.assertEqual(self.actions.on_click(press(cards.TASK_BLOCKED, "TASK-0001", "U0SEO")), "modal")
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TASK_BLOCKED, "TASK-0001", "U0SEO", "단가 미정")), "ok")
        self.assertEqual(self.actions.on_click(press(cards.TASK_RESUME, "TASK-0001", "U0SEO")), "ok")
        self.assertEqual(self.actions.on_click(press(cards.TASK_DONE, "TASK-0001", "U0SEO")), "ok")
        task = self.store.read("TASK-0001")[0]
        self.assertEqual((task["status"], task["done_at"], task["reviewed_by"]), ("done", "2026-12-08", "@seoyeon"))
        self.validate_all()

    def test_brief_with_the_real_report(self):
        from bot.scheduler import Scheduler
        self.ok(self.box(requester="@minji", slack="U0MINJI").create_record({
            "type": "task", "title": "견적서를 고객사에 보내기", "owner": "@seoyeon", "date": "2026-12-07",
            "fields": {"due": "2026-12-08"}, "body": "## 할 일\n\n견적서\n\n## 완료 기준\n\n발송"}))
        sched = Scheduler(self.store, self.people, SlackMessenger(self.slack), State(self.root / ".aljal/state.db"),
                          self.config, clock=fakes.fixed_clock(day=8, hour=8, minute=30))
        self.assertGreaterEqual(sched.morning_brief(), 2)
        self.assertIn("TASK-0001", self.slack.posts_to("#ops")[0]["text"])
        self.assertIn("TASK-0001", self.slack.posts_to("DU0SEO")[0]["text"])
        self.assertEqual(self.slack.posts_to("DU0JUN"), [])      # nothing for @jun
        self.assertEqual(sched.remind_due(), ["due:TASK-0001:2026-12-08:today"])

    def test_search_tool_uses_the_real_index(self):
        self.ok(self.box().create_record({"type": "approval", "title": "노트북 교체", "owner": "@seoyeon",
                                          "date": "2026-12-07", "body": APPROVAL_BODY,
                                          "fields": {"amount": 1500000, "payment_method": "corp_card"}}))
        self.assertIn("APR-0001", self.ok(self.box().search({"query": "노트북"})))
        self.assertIn("APR-0001", self.ok(self.box().search({"sql": "SELECT id FROM docs WHERE type = 'approval'"})))
        with mock.patch.object(self.store, "run_script", side_effect=AssertionError("no subprocess")):
            self.assertIn("APR-0001", self.ok(self.box().search({"query": "노트북", "type": "approval"})))
            self.assertIn("APR-0001", self.ok(self.box().search({"sql": "SELECT id FROM approvals"})))
            self.assertTrue(self.box().search({"sql": "DELETE FROM docs"}).get("is_error"))

    def test_company_rules_warn_and_required_fields_hold_the_confirm(self):
        with open(self.root / "aljal.toml", "a", encoding="utf-8") as f:
            f.write('\n[expense_rules]\nweekend = true\nper_person = { "회의비" = 30000 }\n')
        tb = self.box()
        self.ok(tb.create_record({"type": "expense", "title": "카페 오후 · 회의", "owner": "@seoyeon",
                                  "date": "2026-12-12", "body": "## 용도\n\n토요일 회의",
                                  "fields": {"amount": 90000, "merchant": "카페 오후", "payment_method": "corp_card",
                                             "card_last4": "4821", "evidence": "card_slip", "category": "회의비"}}))
        self.assertEqual(self.actions.send_card("EXP-20261212-01"), "sent")
        card = self.slack.posts_to("DU0SEO")[-1]
        text = card["blocks"][0]["text"]["text"]
        self.assertIn("확정하려면 필요: 함께한 사람", text)
        self.assertIn("회사 규칙 확인: 주말(토) 사용, 회의비 1인당 90,000원 (1명 기준, 회사 기준 30,000원)", text)
        self.assertEqual([e["action_id"] for e in card["blocks"][1]["elements"]], [cards.EXPENSE_FIX])
        # a forged [맞아요] still cannot record it: the schema needs the attendees at confirm
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261212-01", "U0SEO")), "invalid")
        self.assertEqual(self.store.read("EXP-20261212-01")[0]["status"], "needs_info")
        self.ok(tb.update_record({"id": "EXP-20261212-01", "fields": {"attendees": ["@seoyeon", "@jun"]}}))
        self.assertEqual(self.actions.send_card("EXP-20261212-01"), "updated")
        update = self.slack.named("chat_update")[-1]
        self.assertIn("1인당 45,000원 (2명 기준", update["blocks"][0]["text"]["text"])
        self.assertEqual([e["action_id"] for e in update["blocks"][1]["elements"]],
                         [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX])
        # a warning asks for a reason; it never blocks the person's confirm
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261212-01", "U0SEO")), "ok")
        self.assertEqual(self.store.read("EXP-20261212-01")[0]["status"], "recorded")
        self.validate_all()

    def test_company_rules_are_checked_without_starting_python(self):
        """A draft expense's card asks scripts/expense_rules.py on every draw: in process, with what the script
        prints; an older records repo's script (no check_paths) is still run as a script."""
        with open(self.root / "aljal.toml", "a", encoding="utf-8") as f:
            f.write('\n[expense_rules]\nweekend = true\nlate_night = [22, 6]\nper_person = { "회의비" = 30000 }\n')
        tb = self.box()
        self.ok(tb.create_record({"type": "expense", "title": "카페 오후 · 회의", "owner": "@seoyeon",
                                  "date": "2026-12-12", "body": "## 용도\n\n토요일 회의",
                                  "fields": {"amount": 90000, "merchant": "카페 오후", "payment_method": "corp_card",
                                             "card_last4": "4821", "evidence": "card_slip", "category": "회의비",
                                             "time": "23:40"}}))
        self.ok(tb.create_record({"type": "task", "title": "견적서 보내기", "owner": "@seoyeon", "date": "2026-12-07",
                                  "body": "## 할 일\n\n견적서\n\n## 완료 기준\n\n발송", "fields": {"due": "2026-12-11"}}))
        expected = expense_checks.Checks(
            ("주말(토) 사용", "심야(23:40) 사용", "회의비 1인당 90,000원 (1명 기준, 회사 기준 30,000원)"), ("함께한 사람",))
        with mock.patch.object(self.store, "run_script", side_effect=AssertionError("no subprocess")):
            self.assertEqual(expense_checks.check(self.store, "EXP-20261212-01"), expected)
            self.assertEqual(expense_checks.check(self.store, "TASK-0001"), expense_checks.Checks())   # not an expense
            self.assertEqual(expense_checks.check(self.store, "EXP-20991231-01"), expense_checks.Checks())   # no record
            self.assertEqual(self.actions.send_card("EXP-20261212-01"), "sent")
            self.assertEqual(self.actions.send_card("EXP-20261212-01"), "updated")
        # a broken aljal.toml: no warnings on the card, as when the script exits with "config error"
        toml = (self.root / "aljal.toml").read_text(encoding="utf-8")
        (self.root / "aljal.toml").write_text(toml + "\n[expense_rules\n", encoding="utf-8")
        self.assertEqual(expense_checks.check(self.store, "EXP-20261212-01"), expense_checks.Checks())
        (self.root / "aljal.toml").write_text(toml, encoding="utf-8")
        # an older records repo (expense_rules.py without check_paths): the script is run, with the same answer
        script = self.root / "scripts" / "expense_rules.py"
        script.write_text(script.read_text(encoding="utf-8").replace("check_paths(", "_older("), encoding="utf-8")
        older = RecordStore(self.root)
        with mock.patch.object(older, "run_script", wraps=older.run_script) as run:
            self.assertEqual(expense_checks.check(older, "EXP-20261212-01"), expected)
        self.assertEqual([c.args[0] for c in run.call_args_list], ["expense_rules.py"])

    def test_suggest_tool_learns_from_the_confirmed_expense_only(self):
        tb = self.box()
        receipt = {"type": "expense", "title": "카페 오후 · 회의 커피", "owner": "@seoyeon", "date": "2026-12-07",
                   "body": "## 용도\n\n주간 회의 커피",
                   "fields": {"amount": 12000, "merchant": "카페 오후 역삼점", "payment_method": "corp_card",
                              "card_last4": "4821", "evidence": "card_slip", "category": "회의비",
                              "attendees": ["@seoyeon", "@jun"]}}
        self.ok(tb.create_record(receipt))
        found = json.loads(self.ok(tb.suggest({"merchant": "카페 오후역삼점", "card_last4": "4821"})))
        self.assertEqual((found["owner"], found["precedents"], found["payment_method"]), ("@seoyeon", 0, None))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261207-01", "U0SEO")), "ok")
        found = json.loads(self.ok(tb.suggest({"merchant": "카페 오후역삼점", "card_last4": "4821"})))
        self.assertEqual((found["precedents"], found["latest"]), (1, "EXP-20261207-01"))
        self.assertEqual(found["category"]["value"], "회의비")
        self.assertEqual(found["attendees"]["value"], ["@seoyeon", "@jun"])
        self.assertEqual(found["purpose"]["value"], "주간 회의 커피")
        self.assertEqual(found["payment_method"]["value"], "corp_card")
        # someone else's history at the same shop is not theirs to reuse
        other = json.loads(self.ok(self.box(requester="@jun", slack="U0JUN").suggest(
            {"merchant": "카페 오후 역삼점"})))
        self.assertEqual(other["precedents"], 0)

    def test_prep_meeting_tool_briefs_from_the_real_scripts(self):
        import shutil
        for d in ("external-meetings", "meetings", "decisions", "tasks"):
            shutil.copytree(fakes.REPO / "examples" / "records" / d, self.root / "records" / d)
        brief = json.loads(self.ok(self.box().prep_meeting({"counterpart": "박팀장"})))
        self.assertEqual((brief["today"], brief["companies"]), ("2026-12-07", ["한빛정밀"]))
        self.assertEqual([(m["id"], m["match"]) for m in brief["meetings"]],
                         [("MTG-20261207-01", "mention"), ("EXT-20261203-01", "direct")])
        self.assertEqual([d["id"] for d in brief["proposed"]], ["DEC-0003"])
        self.assertIn("데이터 보관·삭제 기준 문서", [x["what"] for x in brief["action_items"]])
        # a name that starts like an option is still a name
        nothing = json.loads(self.ok(self.box().prep_meeting({"counterpart": "--하늘전자", "days": 30})))
        self.assertEqual((nothing["found"], nothing["days"]), (False, 30))


if __name__ == "__main__":
    unittest.main()
