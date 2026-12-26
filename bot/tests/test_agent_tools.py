import asyncio
import datetime as dt
import importlib.util
import threading
import time
import unittest

from bot.agent import AGENT_STATUSES, PendingQuestions, RunContext, Toolbox, build_prompt, call_tool, tool_defs
from bot.config import load_app_config
from bot.people import People
from bot.store import RecordStore
from bot.tests import fakes
from bot.tests.test_tool_guards import people_record

SHA = "a" * 64


def text_of(result: dict) -> str:
    return result["content"][0]["text"]


class ToolboxTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.config = load_app_config(self.root)
        self.said = []

    def box(self, flow="receipt", requester="@jun", slack="U0JUN", **kw) -> Toolbox:
        ctx = RunContext(flow=flow, requester=requester, requester_user=slack, channel="D1", thread=None,
                         today=dt.date(2026, 12, 7), private=True, say=self.said.append, **kw)
        return Toolbox(self.store, self.people, self.config, ctx, PendingQuestions(), ask_timeout=1)

    def receipt_box(self):
        rel = "attachments/receipts/2026/12/" + SHA + ".jpg"
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_bytes(b"img")
        return self.box(attachment=rel, sha256=SHA, extra_paths=[rel]), rel

    @staticmethod
    def expense(**fields):
        f = {"amount": 12000, "merchant": "카페", "payment_method": "corp_card", "evidence": "card_slip",
             "category": "회의비"}
        f.update(fields)
        return {"type": "expense", "title": "카페 회의", "owner": "@jun", "date": "2026-12-07", "fields": f,
                "body": "## 내용\n\n회의"}

    def test_expense_gets_bot_fields_and_commits_the_image(self):
        tb, rel = self.receipt_box()
        r = tb.create_record(self.expense(reviewed_by="@jun", sha256="b" * 64, status="needs_info"))
        self.assertNotIn("is_error", r, text_of(r))
        self.assertIn("ignored fields", text_of(r))
        doc, _ = self.store.read("EXP-20261207-01")
        self.assertEqual((doc["sha256"], doc["attachment"], doc["match_state"]), (SHA, rel, "unmatched"))
        self.assertEqual((doc["status"], doc["created_by"], doc.get("reviewed_by")), ("needs_info", "agent", ""))
        self.assertEqual(tb.ctx.created, ["EXP-20261207-01"])
        self.assertEqual(tb.ctx.extra_paths, [])
        self.assertEqual(fakes.git_status(self.root), "")      # image went in with the record

    def test_agent_cannot_finalise_or_pick_other_statuses(self):
        tb, _ = self.receipt_box()
        r = tb.create_record(self.expense(status="recorded"))
        self.assertTrue(r.get("is_error"))
        r = self.box(flow="task").create_record({"type": "task", "title": "견적서", "owner": "@seoyeon",
                                                 "date": "2026-12-07", "body": "x",
                                                 "fields": {"status": "done", "due": "2026-12-11"}})
        self.assertTrue(r.get("is_error"))
        self.assertTrue(self.box().create_record({"type": "people", "title": "x", "owner": "@jun",
                                                  "date": "2026-12-07", "body": "x"}).get("is_error"))

    def test_people_who_start_or_leave_the_same_day_each_get_their_own_record(self):
        """The record is named after that person (scripts/new.py --handle), not after who is responsible for it. Someone
        who has not started yet is not in INV-PEOPLE."""
        self.root = fakes.example_repo()   # with every type's schema and template
        self.store, self.people = RecordStore(self.root), People(self.root)
        tb = self.box(flow="ask")
        for kind, prefix in (("onboarding", "ONB"), ("offboarding", "OFF")):
            for who in ("@jiwoo", "@minho"):
                r = tb.create_record({**people_record(kind), "fields": {**people_record(kind)["fields"], "person": who}})
                self.assertNotIn("is_error", r, text_of(r))
                self.assertEqual(self.store.read(f"{prefix}-20261207-{who[1:]}")[0]["person"], who)
            nobody = people_record(kind)
            del nobody["fields"]["person"]
            r = tb.create_record(nobody)   # new.py would put the responsible person there
            self.assertTrue(r.get("is_error"))
            self.assertIn("fields.person", text_of(r))
        self.assertEqual(len(tb.ctx.created), 4)

    def test_one_expense_per_receipt_and_duplicates_refused(self):
        tb, _ = self.receipt_box()
        self.assertNotIn("is_error", tb.create_record(self.expense(approval_no="301234", card_last4="1234")))
        again = tb.create_record(self.expense())
        self.assertIn("one receipt image makes one expense", text_of(again))
        same_image = self.box(attachment="x.jpg", sha256=SHA).create_record(self.expense(amount=5000))
        self.assertIn("already recorded", text_of(same_image))
        same_card_approval = self.box().create_record(self.expense(amount=5000, approval_no="301234",
                                                                   card_last4="1234"))
        self.assertIn("card approval number", text_of(same_card_approval))
        lookalike = self.box().create_record(self.expense())
        self.assertNotIn("is_error", lookalike)
        self.assertIn("same date, amount and merchant", text_of(lookalike))

    def test_a_card_approval_written_another_way_is_refused(self):
        tb, _ = self.receipt_box()
        tb.create_record(self.expense(approval_no="01234567", card_last4="1234"))
        for name, fields in {"no leading zero": {"approval_no": "1234567", "card_last4": "1234"},
                             "no card digits": {"approval_no": "01234567"}}.items():
            with self.subTest(name):
                self.assertIn("already recorded as", text_of(self.box().create_record(self.expense(**fields))))
        for name, fields in {"another card": {"approval_no": "01234567", "card_last4": "9999"},
                             "another amount, no card": {"approval_no": "01234567", "amount": 5000},
                             "another number": {"approval_no": "7654321", "card_last4": "1234"},
                             "no number": {}}.items():
            with self.subTest(name):
                self.assertNotIn("is_error", self.box().create_record(self.expense(**fields)))

    def test_same_approval_is_validate_s_rule(self):
        import sys
        sys.path.insert(0, str(fakes.REPO / "scripts"))
        import validate
        from bot import expense_checks
        made = [{"approval_no": n, "card_last4": c, "amount": a, "date": "2026-12-03"}
                for n in ("01234567", "1234567", 1234567, "7654321", "000", "", None) for c in ("4821", "1111", None)
                for a in (1000, 2000)]
        for a in made:
            for b in made:
                self.assertEqual(expense_checks.same_approval(a, b), validate.same_approval(a, b), (a, b))

    def test_unknown_handles_refused(self):
        tb, _ = self.receipt_box()
        r = tb.create_record({**self.expense(), "owner": "@nobody"})
        self.assertIn("INV-PEOPLE", text_of(r))
        self.assertTrue(r.get("is_error"))

    def test_amount_strings_become_integers(self):
        tb, _ = self.receipt_box()
        self.assertNotIn("is_error", tb.create_record(self.expense(amount="12,000원", vat="1,091")))
        self.assertEqual(self.store.read("EXP-20261207-01")[0]["vat"], 1091)

    def approval(self, amount, owner="@seoyeon", **fields):
        return {"type": "approval", "title": "노트북 구매", "owner": owner, "date": "2026-12-07",
                "fields": {"amount": amount, "payment_method": "corp_card", "approver": "@hana", **fields},
                "body": "## 목적\n\n개발용"}

    def test_approval_threshold_and_approver_from_config(self):
        tb = self.box(flow="approval", requester="@seoyeon", slack="U0SEO")
        below = tb.create_record(self.approval(200000))
        self.assertIn("below the approval threshold", text_of(below))
        ok = tb.create_record(self.approval(1500000))
        self.assertIn("approver set to @minji", text_of(ok))
        doc, _ = self.store.read("APR-0001")
        self.assertEqual((doc["approver"], doc["status"]), ("@minji", "requested"))
        # two-step amounts start with the first approver; the button handler passes it on
        big = tb.create_record(self.approval(5000000))
        self.assertNotIn("is_error", big, text_of(big))
        self.assertEqual(self.store.read("APR-0002")[0]["approver"], "@minji")

    def test_update_only_own_drafts(self):
        tb, _ = self.receipt_box()
        tb.create_record(self.expense())
        ok = self.box().update_record({"id": "EXP-20261207-01", "fields": {"merchant": "카페 강남점",
                                                                          "reviewed_by": "@jun"}})
        self.assertNotIn("is_error", ok, text_of(ok))
        doc, _ = self.store.read("EXP-20261207-01")
        self.assertEqual((doc["merchant"], doc["reviewed_by"]), ("카페 강남점", ""))
        self.store.update("EXP-20261207-01", {"status": "recorded", "reviewed_by": "@jun"})
        refused = self.box().update_record({"id": "EXP-20261207-01", "fields": {"amount": 1}})
        self.assertIn("not a draft you made", text_of(refused))
        self.assertTrue(self.box().update_record({"id": "INV-PEOPLE", "fields": {"status": "x"}}).get("is_error"))

    def test_a_requested_approval_changes_only_by_its_owners_message(self):
        owner = self.box(flow="approval", requester="@seoyeon", slack="U0SEO")
        self.assertNotIn("is_error", owner.create_record(self.approval(1500000)))
        for change in ({"amount": 2500000}, {"vendor": "다른 곳"}, {"status": "draft"}):
            with self.subTest(change=change):
                r = self.box(flow="ask", requester="@jun").update_record({"id": "APR-0001", "fields": change})
                self.assertIn("only a message from @seoyeon", text_of(r))
        self.assertEqual(self.store.read("APR-0001")[0]["amount"], 1500000)
        self.assertNotIn("is_error", owner.update_record({"id": "APR-0001", "fields": {"amount": 1600000}}))
        self.assertEqual(self.store.read("APR-0001")[0]["amount"], 1600000)

    def test_an_approver_who_is_not_registered_is_refused_and_a_new_one_is_used_when_raised_again(self):
        toml = self.root / "aljal.toml"
        good = toml.read_text(encoding="utf-8")
        toml.write_text(good.replace('approver = "@minji"', 'approver = "@template"', 1), encoding="utf-8")
        self.config = load_app_config(self.root)
        r = self.box(flow="approval", requester="@seoyeon", slack="U0SEO").create_record(self.approval(1500000))
        self.assertIn("@template as the approver", text_of(r))
        self.assertIsNone(self.store.read("APR-0001"))
        toml.write_text(good, encoding="utf-8")
        self.config = load_app_config(self.root)
        tb = self.box(flow="approval", requester="@seoyeon", slack="U0SEO")
        tb.create_record(self.approval(1500000))
        self.store.update("APR-0001", {"approver": "@hana"})   # as aljal.toml said when it was raised
        self.assertNotIn("is_error", tb.update_record({"id": "APR-0001", "fields": {"status": "requested"}}))
        self.assertEqual(self.store.read("APR-0001")[0]["approver"], "@minji")

    def test_an_approval_is_in_the_name_of_who_asked(self):
        r = self.box(flow="ask", requester="@jun").create_record(self.approval(1500000, owner="@seoyeon"))
        self.assertIn("owner set to @jun", text_of(r))
        self.assertEqual(self.store.read("APR-0001")[0]["owner"], "@jun")

    def test_a_partly_approved_request_is_not_changed(self):
        tb = self.box(flow="approval", requester="@seoyeon", slack="U0SEO")
        tb.create_record(self.approval(5000000))
        body = self.store.read("APR-0001")[1] + "\n> 1차 승인: @minji (2026-12-07 10:00)\n"
        self.assertTrue(self.store.update("APR-0001", {}, body=body).ok)
        r = tb.update_record({"id": "APR-0001", "fields": {"vendor": "다른 곳"}})
        self.assertIn("already partly approved", text_of(r))

    def test_a_draft_a_person_wrote_is_not_changed(self):
        fakes.write_record(self.root, "tasks", {
            "id": "TASK-0001", "type": "task", "title": "직접 쓴 일", "date": "2026-12-07", "owner": "@jun",
            "status": "proposed", "created_by": "human", "requested_by": "@minji", "due": "2026-12-20"})
        r = self.box().update_record({"id": "TASK-0001", "fields": {"due": "2026-12-31"}})
        self.assertIn("not a draft you made", text_of(r))
        self.assertEqual(self.store.read("TASK-0001")[0]["due"], "2026-12-20")

    def test_task_defaults(self):
        tb = self.box(flow="task", requester="@minji", slack="U0MINJI")
        r = tb.create_record({"type": "task", "title": "견적서 보내기", "owner": "@seoyeon", "date": "2026-12-07",
                              "fields": {"due": "2026-12-11", "due_text": "금요일까지"}, "body": "## 할 일\n\n견적서"})
        self.assertNotIn("is_error", r, text_of(r))
        doc, _ = self.store.read("TASK-0001")
        self.assertEqual((doc["requested_by"], doc["source"], doc["status"]), ("@minji", "slack", "proposed"))

    def test_validation_errors_go_back_to_the_agent(self):
        tb, _ = self.receipt_box()
        f = self.expense()
        del f["fields"]["merchant"]
        r = tb.create_record(f)
        self.assertTrue(r.get("is_error"))
        self.assertIn("merchant", text_of(r))
        self.assertEqual(tb.ctx.created, [])

    def test_ask_user_waits_for_the_answer(self):
        tb = self.box()
        tb.ask_timeout = 5

        def answer_later():
            fakes.wait_until(lambda: tb.questions.waiting("D1", None, "U0JUN"))
            tb.questions.answer("D1", None, "U0JUN", "법인카드요")
        threading.Thread(target=answer_later).start()
        r = asyncio.run(tb.ask_user({"question": "결제 수단이 뭐예요?"}))
        self.assertIn("법인카드요", text_of(r))
        self.assertEqual(self.said, ["<@U0JUN> 결제 수단이 뭐예요?"])
        self.assertFalse(tb.questions.waiting("D1", None, "U0JUN"))

    def test_ask_user_times_out(self):
        tb = self.box()
        tb.ask_timeout = 0.05
        r = asyncio.run(tb.ask_user({"question": "언제 샀어요?"}))
        self.assertIn("no answer", text_of(r))
        self.assertFalse(tb.questions.waiting("D1", None, "U0JUN"))

    def test_an_answer_that_is_faster_than_the_send_call_counts(self):
        tb = self.box()
        tb.ask_timeout = 0.2
        tb.ctx.say = lambda _: tb.questions.answer("D1", None, "U0JUN", "어제요")
        self.assertIn("어제요", text_of(asyncio.run(tb.ask_user({"question": "언제 샀어요?"}))))

    def test_a_replaced_question_leaves_the_newer_one_waiting(self):
        tb = self.box()
        tb.ask_timeout, newer = 5, []
        tb.ctx.say = lambda _: newer.append(tb.questions.ask("D1", None, "U0JUN"))   # another run asks in the same DM
        self.assertIn("no answer", text_of(asyncio.run(tb.ask_user({"question": "언제 샀어요?"}))))
        self.assertTrue(tb.questions.answer("D1", None, "U0JUN", "어제요"))
        self.assertEqual(newer[0].result(0), "어제요")

    def test_a_question_that_was_not_posted_waits_for_nothing(self):
        tb = self.box()

        def refused(_):
            raise RuntimeError("posting refused")
        tb.ctx.say = refused
        with self.assertRaises(RuntimeError):
            asyncio.run(tb.ask_user({"question": "언제 샀어요?"}))
        self.assertFalse(tb.questions.waiting("D1", None, "U0JUN"))

    def test_search_without_script_says_so(self):
        r = self.box().search({"query": "노트북"})
        self.assertIn("grep", text_of(r))

    def test_suggest_without_script_says_so(self):
        r = self.box().suggest({"merchant": "카페"})
        self.assertIn("ask the person", text_of(r))
        self.assertIn("is_error", self.box().suggest({}))
        self.assertIn("last 4", text_of(self.box().suggest({"merchant": "카페", "card_last4": "4821-1"})))

    def test_prep_meeting_checks_its_arguments(self):
        r = self.box().prep_meeting({"counterpart": "한빛정밀"})
        self.assertIn("use search instead", text_of(r))
        self.assertIn("is_error", r)
        self.assertIn("counterpart", text_of(self.box().prep_meeting({})))
        self.assertIn("counterpart", text_of(self.box().prep_meeting({"counterpart": "가" * 101})))
        for days in (0, "열흘", 5000):
            self.assertIn("days", text_of(self.box().prep_meeting({"counterpart": "한빛정밀", "days": days})))

    def test_prompts_fill(self):
        p = build_prompt("receipt_fix", who="@jun", doc_id="EXP-20261207-01", text="금액 틀림", path="p",
                         attachment="a.jpg")
        self.assertIn("update_record on EXP-20261207-01", p)
        for flow in ("task", "approval", "ask"):
            self.assertIn("@jun", build_prompt(flow, who="@jun", today="d", weekday="w", text="t", threshold="x"))


    def test_every_flow_has_its_prompt_in_its_tier(self):
        """bot/flows.py is the one table: each flow's prompt lives in its tier's module, and only there."""
        from bot import flows, l1
        from bot.agent import FLOW_PROMPTS
        for flow, (tier, model) in flows.FLOWS.items():
            with self.subTest(flow=flow):
                self.assertIn(model, ("receipt", "agent"))
                self.assertIn(flow, l1.PROMPTS if tier == flows.L1 else FLOW_PROMPTS)
                self.assertNotIn(flow, FLOW_PROMPTS if tier == flows.L1 else l1.PROMPTS)
        self.assertEqual(set(flows.FLOWS), set(FLOW_PROMPTS) | set(l1.PROMPTS))


class ToolDispatchTests(unittest.TestCase):
    """Messages API tool definitions and dispatch (no SDK)."""
    setUp = ToolboxTests.setUp
    box = ToolboxTests.box
    expense = staticmethod(ToolboxTests.expense)

    def test_tool_defs_order_fixed(self):
        names = [d["name"] for d in tool_defs("receipt")]
        self.assertEqual(names, ["read_file", "glob", "grep", "create_record", "update_record", "search",
                                 "suggest", "ask_user", "list_open_items", "write_draft", "prep_meeting",
                                 "propose_setting"])
        for d in tool_defs("receipt"):
            self.assertEqual(set(d), {"name", "description", "input_schema"})
            self.assertTrue(d["description"])

    def test_routine_flow_gets_read_tools_only(self):
        self.assertEqual([d["name"] for d in tool_defs("routine")],
                         ["read_file", "glob", "grep", "search", "suggest", "prep_meeting"])

    def test_call_tool_unknown_name(self):
        self.assertEqual(call_tool(self.box(), self.root, "rm_rf", {}), ("unknown tool", True))

    def test_call_tool_write_refused_in_routine(self):
        tb = self.box(flow="routine")
        text, err = call_tool(tb, self.root, "create_record", self.expense())
        self.assertEqual((text, err), ("unknown tool", True))
        self.assertEqual(tb.ctx.created, [])

    def test_call_tool_read_tool_works_in_routine(self):
        text, err = call_tool(self.box(flow="routine"), self.root, "glob", {"pattern": "records/**/*.md"})
        self.assertFalse(err)
        text, err = call_tool(self.box(flow="routine"), self.root, "read_file", {"path": "aljal.toml"})
        self.assertFalse(err)
        self.assertTrue(text)

    def test_call_tool_bad_input_is_error_not_raise(self):
        text, err = call_tool(self.box(), self.root, "create_record", {})
        self.assertTrue(err)
        self.assertTrue(text)

    def test_call_tool_exception_becomes_error(self):
        tb = self.box()
        tb.search = lambda args: 1 / 0
        with self.assertLogs("bot.agent", "ERROR"):
            text, err = call_tool(tb, self.root, "search", {"query": "x"})
        self.assertTrue(err)
        self.assertTrue(text.startswith("tool error: "))

    def test_call_tool_ask_user_returns_answer(self):
        tb = self.box()
        tb.ask_timeout = 5

        def answer_later():
            for _ in range(200):
                if tb.questions.waiting("D1", None, "U0JUN"):
                    tb.questions.answer("D1", None, "U0JUN", "법인카드요")
                    return
                time.sleep(0.01)
        threading.Thread(target=answer_later).start()
        text, err = call_tool(tb, self.root, "ask_user", {"question": "결제 수단이 뭐예요?"})
        self.assertFalse(err)
        self.assertIn("법인카드요", text)


class StatusTableTests(unittest.TestCase):
    def test_agent_statuses_are_never_final(self):
        final = {"meeting": {"final"}, "external-meeting": {"final"}, "decision": {"accepted", "rejected"},
                 "task": {"done", "dropped"}, "approval": {"approved", "rejected", "cancelled", "purchased", "closed"},
                 "expense": {"recorded"}, "onboarding": {"done"}, "offboarding": {"done"}}
        for t, statuses in AGENT_STATUSES.items():
            self.assertFalse(set(statuses) & final[t], t)


if __name__ == "__main__":
    unittest.main()
