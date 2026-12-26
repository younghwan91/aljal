"""Tests for scripts/report.py (morning brief), using the shipped examples as fixtures."""
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import report  # noqa: E402

EXAMPLES = ROOT / "examples" / "records"
DOCS = report.load(EXAMPLES)
MONDAY = dt.date(2026, 12, 14)


def run(today=MONDAY, owner=None, docs=DOCS, cards=None):
    return report.build(docs, today, 7, owner, cards)


def doc(data, body=""):
    return {"path": Path(f"{data['id']}.md"), "data": data, "body": body}


def ids(items):
    return [x["doc"] for x in items]


class TaskTests(unittest.TestCase):
    def test_overdue_today_week(self):
        rep = run()
        self.assertIn("TASK-0002", ids(rep["tasks_overdue"]))   # doing, due 12-11
        self.assertIn("TASK-0005", ids(rep["tasks_week"]))      # open, due 12-18
        self.assertTrue(all(x["due"] < "2026-12-14" for x in rep["tasks_overdue"]))
        self.assertTrue(all("2026-12-14" < x["due"] <= "2026-12-21" for x in rep["tasks_week"]))
        self.assertEqual(ids(run(dt.date(2026, 12, 18))["tasks_today"]), ["TASK-0005"])

    def test_done_tasks_are_not_listed(self):
        everything = [i for k in ("tasks_overdue", "tasks_today", "tasks_week") for i in ids(run()[k])]
        for done in ("TASK-0001", "TASK-0003", "TASK-0004"):
            self.assertNotIn(done, everything)

    def test_meeting_with_tasks_is_tracked_through_them(self):
        # MTG-20261207-01 lists tasks, so its action-item lines are not counted again
        rep = run(dt.date(2026, 12, 9))
        all_items = rep["tasks_overdue"] + rep["tasks_today"] + rep["tasks_week"]
        self.assertNotIn("MTG-20261207-01", ids(all_items))
        self.assertIn("TASK-0002", ids(all_items))

    def test_documents_without_tasks_still_count_their_lines(self):
        self.assertIn("EXT-20261203-01", ids(run()["tasks_overdue"]))
        meeting = doc({"type": "meeting", "id": "MTG-20261214-01", "status": "draft"},
                      "## 액션아이템\n- [ ] 채널 만들기 (@seoyeon, ~2026-12-16)\n- [x] 끝난 일 (@jun, ~2026-12-15)\n")
        self.assertEqual([(x["doc"], x["owner"]) for x in run(docs=[meeting])["tasks_week"]],
                         [("MTG-20261214-01", "@seoyeon")])

    def test_blocked_and_proposed_are_marked(self):
        rep = run(dt.date(2026, 12, 28))
        line = report.LINES["tasks_week"](next(x for x in rep["tasks_week"] if x["doc"] == "TASK-0006"))
        self.assertIn("막힘: 노트북 도착 전", line)
        proposed = doc({"type": "task", "id": "TASK-0009", "title": "x", "owner": "@jun", "status": "proposed",
                        "due": "2026-12-15"})
        self.assertIn("수락 전", report.LINES["tasks_week"](run(docs=[proposed])["tasks_week"][0]))

    def test_owner_filter_and_grouping(self):
        rep = run(owner="@jun")
        self.assertTrue(all(x["owner"] == "@jun" for x in rep["tasks_overdue"] + rep["tasks_week"]))
        owners = [x["owner"] for x in run()["tasks_overdue"]]
        self.assertEqual(owners, sorted(owners))  # person by person


class MoneyTests(unittest.TestCase):
    def test_approvals_wait_for_their_approver(self):
        self.assertEqual(ids(run()["approvals_pending"]), ["APR-0002"])
        self.assertEqual(ids(run(owner="@minji")["approvals_pending"]), ["APR-0002"])
        self.assertEqual(run(owner="@seoyeon")["approvals_pending"], [])  # she asked; @minji decides

    def test_spending_over_110_percent_needs_reapproval(self):
        apr = {"type": "approval", "id": "APR-0001", "title": "노트북", "owner": "@jun", "approver": "@minji",
               "status": "purchased", "amount": 1000000, "expenses": ["EXP-20261205-01"]}
        e1 = {"type": "expense", "id": "EXP-20261205-01", "amount": 900000, "status": "recorded"}
        e2 = {"type": "expense", "id": "EXP-20261206-01", "amount": 150000, "approval": "APR-0001", "status": "recorded"}
        self.assertEqual(run(docs=[doc(apr), doc(e1)])["approvals_over"], [])
        over = run(docs=[doc(apr), doc(e1), doc(e2)])["approvals_over"]  # 1,050,000 is still within 110%
        self.assertEqual(over, [])
        e2["amount"] = 250000
        over = run(docs=[doc(apr), doc(e1), doc(e2)])["approvals_over"]
        self.assertEqual([(x["doc"], x["spent"]) for x in over], [("APR-0001", 1150000)])
        apr["approved_amount"] = 1200000
        self.assertEqual(run(docs=[doc(apr), doc(e1), doc(e2)])["approvals_over"], [])

    def test_expenses_waiting_for_the_spender(self):
        rep = run()
        self.assertEqual([(x["doc"], x["owner"]) for x in rep["expenses_to_confirm"]],
                         [("EXP-20261211-01", "@seoyeon")])
        cand = {"type": "expense", "id": "EXP-20261209-02", "owner": "@jun", "status": "recorded", "amount": 1,
                "match_state": "candidate", "match_ref": "cards/card.csv#3"}
        self.assertIn("cards/card.csv#3", run(docs=[doc(cand)])["expenses_to_confirm"][0]["check"])

    def test_card_payments_without_receipt_wait_for_an_explanation(self):
        def draft(id_, owner, date, **kw):
            return doc({"type": "expense", "id": id_, "title": "정담한식 · 카드 결제", "owner": owner,
                        "status": "needs_info", "created_by": "agent", "amount": 54000, "date": date,
                        "match_state": "matched", "match_ref": f"cards/c.csv#{id_[-1]}", **kw})
        docs = [draft("EXP-20261212-01", "@jun", "2026-12-12"), draft("EXP-20261203-02", "@jun", "2026-12-03"),
                draft("EXP-20261210-03", "@minji", "2026-12-10"),
                draft("EXP-20261210-04", "@minji", "2026-12-10", attachment="a/b.jpg"),   # photo came: to confirm
                draft("EXP-20261210-05", "@minji", "2026-12-10", status="recorded")]       # confirmed: done
        rep = run(docs=docs)
        self.assertEqual([(x["doc"], x["days"]) for x in rep["explain_overdue"]], [("EXP-20261203-02", 11)])
        self.assertEqual(ids(rep["expenses_to_explain"]), ["EXP-20261212-01", "EXP-20261210-03"])
        self.assertEqual(ids(rep["expenses_to_confirm"]), ["EXP-20261210-04"])
        md = report.to_markdown(rep, MONDAY, None)
        # the old one is the first thing in the brief, counted per person
        self.assertTrue(md.split("\n")[2].startswith("## 소명 대기, 결제 7일 넘음"), md)
        self.assertIn("(1): @jun 1건", md)
        self.assertIn("## 소명 대기 (영수증 없는 카드 결제) (2): @jun 1건, @minji 1건", md)
        self.assertIn("- @jun EXP-20261203-02 정담한식 · 카드 결제 54,000원 (2026-12-03, 11일 지남)", md)
        mine = run(docs=docs, owner="@minji")
        self.assertEqual((ids(mine["explain_overdue"]), ids(mine["expenses_to_explain"])), ([], ["EXP-20261210-03"]))

    def test_company_rules_are_marked(self):
        x = {"type": "expense", "id": "EXP-20261212-01", "title": "정담한식 · 저녁", "owner": "@jun",
             "status": "needs_info", "amount": 120000, "date": "2026-12-12", "time": "23:10", "category": "회의비",
             "attendees": ["@jun", "@minji"], "match_state": "unmatched"}
        rules = {"weekend": True, "late_night": [22, 6], "per_person": {"회의비": 30000}}
        item = run(docs=[doc(x)])["expenses_to_confirm"][0]
        self.assertEqual(item["rules"], [])                                   # no rules given: nothing marked
        item = report.build([doc(x)], MONDAY, 7, None, None, rules)["expenses_to_confirm"][0]
        self.assertEqual(item["rules"], ["주말(토) 사용", "심야(23:10) 사용",
                                         "회의비 1인당 60,000원 (2명 기준, 회사 기준 30,000원)"])
        md = report.to_markdown(report.build([doc(x)], MONDAY, 7, None, None, rules), MONDAY, None)
        self.assertIn("내용 확인 · 회사 규칙: 주말(토) 사용, 심야(23:10) 사용", md)

    def test_card_rows_go_to_the_first_approver_when_no_channel_gets_the_team_brief(self):
        def cli(root, *extra):
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                report.main([str(root), "--today", "2026-12-14", "--format", "json", *extra])
            rep = json.loads(buf.getvalue())
            return [r["merchant"] for r in rep["cards_without_receipt"]], [r["file"] for r in rep["cards_unreadable"]]
        shown, nothing = (["카페"], ["cards/b.csv"]), ([], [])
        with tempfile.TemporaryDirectory() as tmp:
            root, folder = Path(tmp, "records"), Path(tmp, "cards")
            root.mkdir()
            folder.mkdir()
            (folder / "a.csv").write_text("이용일자,가맹점명,이용금액\n2026-12-03,카페,5000\n", encoding="utf-8")
            (folder / "b.csv").write_text("뭔가,다른,열\n1,2,3\n", encoding="utf-8")
            for channel, approver_sees in (("", shown), ("#ops", nothing)):
                with self.subTest(channel=channel):
                    Path(tmp, "aljal.toml").write_text(
                        '[approval]\napprover = "@hana"\nsecond_approver = "@jun"\n'
                        f'[brief]\nchannel = "{channel}"\n', encoding="utf-8")
                    self.assertEqual(cli(root), shown)
                    self.assertEqual(cli(root, "--owner", "@hana"), approver_sees)
                    self.assertEqual(cli(root, "--owner", "@hana", "--no-cards"), nothing)
                    for other in ("@jun", "@minji"):   # the second approver, and anybody else
                        self.assertEqual(cli(root, "--owner", other), nothing)


class CancelledPaymentTests(unittest.TestCase):
    """An expense whose card payment was cancelled is in its spender's brief every day until a person settles it."""
    EXPENSE = ('---\ntype: expense\nid: EXP-20261204-01\ntitle: 의자\ndate: 2026-12-04\nowner: "@jun"\nstatus: {status}\n'
               'amount: 120000\nmerchant: 가구나라\npayment_method: corp_card\ncard_last4: "4821"\nmatch_state: {state}\n'
               'match_ref: "{ref}"\n{more}---\n')

    def cli(self, owner, state="unmatched", ref="", status="recorded", more='approval_no: "111"\n', channel="#ops"):
        with tempfile.TemporaryDirectory() as tmp:
            root, folder = Path(tmp, "records"), Path(tmp, "cards")
            root.mkdir()
            folder.mkdir()
            Path(tmp, "aljal.toml").write_text(f'[approval]\napprover = "@hana"\n[brief]\nchannel = "{channel}"\n',
                                               encoding="utf-8")
            (folder / "a.csv").write_text("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026-12-04,4821,가구나라,120000,111\n"
                                          "2026-12-06,4821,가구나라,-120000,111\n2026-12-07,4821,카페,5000,3\n", encoding="utf-8")
            (root / "EXP-20261204-01.md").write_text(self.EXPENSE.format(state=state, ref=ref, status=status, more=more),
                                                     encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                report.main([str(root), "--today", "2026-12-14", *(["--owner", owner] if owner else [])])
            return buf.getvalue()

    def test_the_spender_and_the_team_see_it_with_how_to_settle_it(self):
        line = "- @jun EXP-20261204-01 의자 120,000원 (2026-12-04): 카드 내역 cards/a.csv#2 결제가 취소됐어요"
        for state, ref in (("unmatched", ""), ("matched", "cards/a.csv#2")):
            for owner in ("@jun", None):
                with self.subTest(state=state, owner=owner):
                    text = self.cli(owner, state, ref)
                    self.assertIn("## 카드 결제가 취소된 지출 (1)\n", text)
                    self.assertIn(line, text)
                    self.assertIn("지우", text)
                    self.assertEqual("카페" in text, owner is None)   # the team's rows are still not for one person
        self.assertNotIn("EXP-", self.cli("@minji"))
        self.assertIn(line, self.cli("@jun", status="needs_info"))

    def test_a_partial_refund_stays_until_the_amount_is_what_was_paid(self):
        for amount, listed in ((120000, True), (90000, False)):
            with self.subTest(amount), tempfile.TemporaryDirectory() as tmp:
                root, folder = Path(tmp, "records"), Path(tmp, "cards")
                root.mkdir()
                folder.mkdir()
                (folder / "a.csv").write_text("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026-12-04,4821,가구나라,120000,111\n"
                                              "2026-12-06,4821,가구나라,-30000,111\n", encoding="utf-8")
                (root / "EXP-20261204-01.md").write_text(self.EXPENSE.format(
                    state="matched", ref="cards/a.csv#2", status="recorded", more="").replace("120000", str(amount)),
                    encoding="utf-8")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    report.main([str(root), "--today", "2026-12-14", "--owner", "@jun"])
                self.assertEqual("## 카드 결제가 일부 취소된 지출 (1)" in buf.getvalue(), listed)
                self.assertEqual("30,000원이 취소돼 낸 금액은 90,000원이에요" in buf.getvalue(), listed)
                self.assertNotIn("지우", buf.getvalue())

    def test_an_approval_that_lists_it_is_named_and_no_other(self):
        """A record taken away while an approval still lists it blocks every later receipt of that approval."""
        def shown(listed):
            approval = {"type": "approval", "id": "APR-0001", "title": "의자", "owner": "@jun", "approver": "@hana",
                        "status": "purchased", "amount": 120000, "expenses": listed, "date": "2026-12-01"}
            spent = {"type": "expense", "id": "EXP-20261204-01", "title": "의자", "owner": "@jun", "status": "recorded",
                     "date": "2026-12-04", "amount": 120000}
            rep = report.build([doc(approval), doc(spent)], MONDAY, 7, "@jun",
                               cancelled=[{"ref": "cards/a.csv#2", "expenses": ["EXP-20261204-01"], "sure": True}])
            return next(line for line in report.to_markdown(rep, MONDAY, "@jun").splitlines() if "취소됐어요" in line)
        self.assertIn("지울 때 APR-0001의 `expenses`에서도 이 ID를 빼 주세요", shown(["EXP-20261204-01"]))
        self.assertNotIn("APR-0001", shown(["EXP-20261201-01"]))

    def test_a_payment_only_a_guess_explains_stays_listed(self):
        """The brief matches in memory: a guess that is not in the records has been asked of nobody."""
        for state, listed in (("unmatched", 1), ("candidate", 0)):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as tmp:
                root, folder = Path(tmp, "records"), Path(tmp, "cards")
                root.mkdir()
                folder.mkdir()
                head = "이용일자,이용카드,가맹점명,이용금액,승인번호\n"
                (folder / "a.csv").write_text(head + "2026-12-03,4821,에이치푸드,120000,1\n", encoding="utf-8")
                for name in ("b", "c"):   # the same payment in two exports
                    (folder / f"{name}.csv").write_text(head + "2026-12-05,4821,다른집,120000,2\n", encoding="utf-8")
                (root / "EXP-20261204-01.md").write_text(self.EXPENSE.format(
                    state=state, ref="cards/a.csv#2" if state == "unmatched" else "cards/c.csv#2", status="recorded",
                    more=""), encoding="utf-8")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    report.main([str(root), "--today", "2026-12-14", "--format", "json"])
                rows = json.loads(buf.getvalue())["cards_without_receipt"]
                self.assertEqual([r["merchant"] for r in rows].count("다른집"), listed)

    def test_without_a_number_it_is_a_possibility(self):
        self.assertIn("cards/a.csv#2 결제의 취소일 수 있어요", self.cli("@jun", more=""))
        self.assertNotIn("EXP-", self.cli("@jun", more="", ref="cards/a.csv#2"))   # a person said it is not that row


class LeaverTests(unittest.TestCase):
    """What waits on someone who left is in the first approver's own brief while no channel gets the team's."""

    def cli(self, status, channel="", owner="@hana", today="2026-12-14"):
        rows = f"| @minji | {status} |\n| @jun | 재직 |\n| @hana | 재직 |\n"
        approval = ('---\ntype: approval\nid: APR-000{n}\ntitle: 노트북\ndate: 2026-12-07\nowner: "@jun"\n'
                    'status: requested\namount: 1000000\napprover: "{who}"\n---\n')
        expense = ('---\ntype: expense\nid: EXP-202612{n}\ntitle: 커피\ndate: 2026-12-10\nowner: "{who}"\n'
                   'status: needs_info\namount: 5000\nmatch_state: {match}\nmatch_ref: "cards/a.csv#2"\n---\n')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "records")
            root.mkdir()
            for name, text in (
                    ("INV-PEOPLE", "---\ntype: people\nid: INV-PEOPLE\n---\n## 목록\n\n| 핸들 | 상태 |\n|---|---|\n" + rows),
                    ("INV-SAAS", "---\ntype: saas-inventory\nid: INV-SAAS\n---\n## 목록\n\n| 서비스 | 관리자 | 월 비용 | 갱신일 |\n"
                                 "|---|---|---|---|\n| Slack | @minji | 1 | 2026-12-20 |\n"
                                 "| Notion | @minji, @jun | 1 | 2026-12-21 |\n| Figma | @jun | 1 | 2026-12-22 |\n"),
                    ("EXP-20261210-01", expense.format(n="10-01", who="@minji", match="")),
                    ("EXP-20261211-01", expense.format(n="11-01", who="@minji", match="matched")),
                    ("EXP-20261212-01", expense.format(n="12-01", who="@jun", match="matched")),
                    ("APR-0001", approval.format(n=1, who="@minji")), ("APR-0002", approval.format(n=2, who="@jun"))):
                (root / f"{name}.md").write_text(text, encoding="utf-8")
            Path(tmp, "aljal.toml").write_text(f'[approval]\napprover = "@hana"\n[brief]\nchannel = "{channel}"\n',
                                               encoding="utf-8")
            out = []
            for fmt in ("json", "markdown"):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    report.main([str(root), "--today", today, "--format", fmt, *(["--owner", owner] if owner else [])])
                out.append(buf.getvalue())
        rep = json.loads(out[0])
        self.expenses = ids(rep["expenses_to_confirm"]) + ids(rep["expenses_to_explain"])
        return ids(rep["approvals_pending"]), [r["service"] for r in rep["renewals"]], out[1]

    def test_the_first_approver_gets_them(self):
        approvals, renewals, text = self.cli("퇴사 2026-12-13")
        self.assertEqual((approvals, renewals), (["APR-0001"], ["Slack"]))   # Notion still has @jun
        self.assertIn("승인자 @minji 지금 구성원 아님", text)
        self.assertIn("관리자 @minji, 지금 구성원 아님", text)

    def test_their_open_expenses_too(self):
        text = self.cli("퇴사 2026-12-13")[2]
        self.assertEqual(self.expenses, ["EXP-20261210-01", "EXP-20261211-01"])
        self.assertEqual(text.count("쓴 사람 @minji 지금 구성원 아님"), 2)
        for status, kw, listed in (("퇴사 2026-12-13", {"channel": "#ops"}, []), ("재직", {}, []),
                                   ("퇴사 2026-12-13", {"owner": "@jun"}, ["EXP-20261212-01"])):
            with self.subTest(status=status, **kw):
                self.cli(status, **kw)
                self.assertEqual(self.expenses, listed)

    def test_what_works_for_an_expense_of_theirs(self):
        """The bot changes who spent only on a draft it made; a confirmed one is a person's to settle in its file."""
        people = doc({"type": "people", "id": "INV-PEOPLE"}, "## 목록\n\n| 핸들 | 상태 |\n|---|---|\n| @minji | 퇴사 2026-12-10 |\n")
        for fields, says in (({"status": "needs_info", "created_by": "agent"}, "봇에게 `EXP-20261203-01 쓴 사람을"),
                             ({"status": "needs_info", "created_by": "human"}, "`records/expenses/EXP-20261203-01.md`의 `owner`를"),
                             ({"status": "recorded", "created_by": "agent"}, "`records/expenses/EXP-20261203-01.md`의 `match_state`를")):
            with self.subTest(**fields):
                spent = doc({"type": "expense", "id": "EXP-20261203-01", "title": "점심", "date": "2026-12-03", "owner": "@minji",
                             "amount": 33000, "match_state": "candidate", "match_ref": "cards/a.csv#2", **fields})
                text = report.to_markdown(report.build([people, spent], MONDAY), MONDAY, None)
                self.assertIn(f"쓴 사람 @minji 지금 구성원 아님: {says}", text)
                self.assertEqual("봇에게" in text, says.startswith("봇에게"))
        spent["data"]["match_state"] = "matched"
        text = report.to_markdown(report.build([people, spent], MONDAY, cancelled=[
            {"ref": "cards/a.csv#2", "expenses": ["EXP-20261203-01"], "sure": True}]), MONDAY, None)
        self.assertRegex(text, "지금 구성원 아님\n")

    def test_their_open_tasks_too(self):
        def task(n, who, **k):
            return doc({"type": "task", "id": f"TASK-000{n}", "title": "정리", "owner": who, "requested_by": who,
                        "due": "2026-12-11", "status": "open", **k})
        people = doc({"type": "people", "id": "INV-PEOPLE"},
                     "## 목록\n\n| 핸들 | 상태 |\n|---|---|\n| @minji | 퇴사 2026-12-10 |\n| @jun | 재직 |\n| @hana | 재직 |\n")
        line = doc({"type": "external-meeting", "id": "EXT-20261201-01", "title": "미팅", "owner": "@jun"},
                   "## 액션아이템\n\n- [ ] 견적 보내기 (@minji, ~2026-12-14)\n")
        docs = [people, task(1, "@minji"), task(2, "@jun"), task(3, "@minji", status="done"), line]

        def late(owner, stands_in):
            rep = report.build(docs, MONDAY, 7, owner, stands_in=stands_in)
            return ids(rep["tasks_overdue"]), ids(rep["tasks_today"]), report.to_markdown(rep, MONDAY, owner)
        self.assertEqual(late("@hana", False)[:2], ([], []))
        overdue, today, text = late("@hana", True)
        self.assertEqual((overdue, today), (["TASK-0001"], ["EXT-20261201-01"]))
        self.assertIn("담당 @minji 지금 구성원 아님: `records/`에서 `TASK-0001` 파일의 `owner`를 새 담당의 `\"@핸들\"`로 바꿔 주세요", text)
        self.assertIn("담당 @minji 지금 구성원 아님: `records/`에서 `EXT-20261201-01` 파일의 이 줄을 새 담당으로 바꿔 주세요", text)
        self.assertEqual(late("@jun", False)[0], ["TASK-0002"])
        self.assertNotIn("구성원 아님", late("@jun", False)[2])

    def test_nobody_else_gets_them(self):
        self.assertEqual(self.cli("퇴사 2026-12-13", owner="@jun")[:2], (["APR-0002"], ["Notion", "Figma"]))
        self.assertEqual(self.cli("퇴사 2026-12-13", channel="#ops")[:2], ([], []))

    def test_only_once_they_have_left(self):
        for status in ("재직", "휴직", "퇴사 2026-12-14", "퇴사 2026-12-31"):   # the last working day still counts
            with self.subTest(status=status):
                self.assertEqual(self.cli(status)[:2], ([], []))

    def test_the_teams_brief_lists_everything_as_before(self):
        self.assertEqual(self.cli("퇴사 2026-12-13", channel="#ops", owner=None)[:2],
                         (["APR-0002", "APR-0001"], ["Slack", "Notion", "Figma"]))   # by approver


class ReviewTests(unittest.TestCase):
    def test_unreviewed_agent_drafts_listed(self):
        found = ids(run()["review"])
        self.assertIn("DEC-0003", found)
        self.assertNotIn("DEC-0001", found)  # agent-written but reviewed and accepted

    def test_a_proposal_a_newer_decision_replaces_is_not_listed(self):
        def dec(n, status="proposed", **k):
            return doc({"type": "decision", "id": f"DEC-000{n}", "title": "가격", "owner": "@jun", "status": status,
                        "created_by": "agent", "reviewed_by": "", **k})
        amends = dec(2, amends=["DEC-0001"])   # changes a part: the first still needs its review
        self.assertEqual(ids(run(docs=[dec(1), amends])["review"]), ["DEC-0001", "DEC-0002"])
        for newer, listed in (("proposed", ["DEC-0002"]), ("accepted", []), ("rejected", ["DEC-0001"])):
            with self.subTest(newer):
                self.assertEqual(ids(run(docs=[dec(1), dec(2, newer, supersedes="DEC-0001")])["review"]), listed)
        self.assertEqual(run(docs=[dec(1, "superseded")])["review"], [])   # a person marked it already
        for odd in (["DEC-0001"], {"DEC-0001": None}):   # a slip by hand stops no brief
            self.assertIn("DEC-0001", ids(run(docs=[dec(1), dec(2, supersedes=odd)])["review"]))

    def test_the_section_says_how_an_item_leaves_it(self):
        def md(*docs):
            return report.to_markdown(run(docs=list(docs)), MONDAY, None).split("\n")
        base = {"title": "x", "owner": "@jun", "created_by": "agent", "reviewed_by": ""}
        decision = doc({**base, "type": "decision", "id": "DEC-0001", "status": "proposed"})
        lines = md(decision, doc({**base, "type": "project", "id": "PRJ-0001", "status": "review"}))
        how = lines[lines.index("## 검토 대기 초안 (2)") + 1]
        for word in ("`records/`", '`reviewed_by: "@핸들"`', "`status`", "`accepted`", "[승인]"):
            self.assertIn(word, how)
        self.assertNotIn("품의", how)
        only_draft = md(doc({**base, "type": "approval", "id": "APR-0001", "status": "draft"}))
        how = only_draft[only_draft.index("## 검토 대기 초안 (1)") + 1]
        self.assertIn("품의", how)
        self.assertNotIn("reviewed_by", how)   # filling it by hand is not how a 품의 goes on

    def test_types_with_their_own_section_are_not_repeated(self):
        found = ids(run()["review"])
        self.assertNotIn("EXP-20261211-01", found)
        self.assertNotIn("APR-0002", found)
        draft = {"type": "approval", "id": "APR-0003", "title": "x", "owner": "@jun", "status": "draft",
                 "created_by": "agent", "reviewed_by": ""}
        self.assertEqual(ids(run(docs=[doc(draft)])["review"]), ["APR-0003"])

    def test_who_joins_or_leaves_is_only_in_a_persons_own_brief(self):
        for typ, i in (("onboarding", "ONB-20270104-jun"), ("offboarding", "OFF-20261231-jun")):
            with self.subTest(typ):
                docs = [doc({"type": typ, "id": i, "title": "@jun", "owner": "@minji", "status": "open",
                             "created_by": "agent", "reviewed_by": ""}, "- [ ] 노트북 반납 (@minji, ~2026-12-14)\n")]
                self.assertEqual([k for k, v in run(docs=docs).items() if v], [])
                mine = run(owner="@minji", docs=docs)
                self.assertEqual((ids(mine["review"]), ids(mine["tasks_today"])), ([i], [i]))

    def test_a_project_is_a_draft_to_review_only_in_review(self):
        for status, listed in (("active", []), ("review", ["PRJ-0002"]), ("done", [])):
            with self.subTest(status):
                project = {"type": "project", "id": "PRJ-0002", "title": "x", "owner": "@jun", "status": status,
                           "created_by": "agent", "reviewed_by": ""}
                self.assertEqual(ids(run(docs=[doc(project)])["review"]), listed)


class ProjectTests(unittest.TestCase):
    def test_work_lines_of_a_project_are_not_tasks(self):
        body = "## 작업\n\n- [ ] 블로그 글 (@mkt1, ~2026-12-01)\n- [ ] 오늘 할 것 (@mkt1, ~2026-12-14)\n"
        for status in ("active", "review", "done", "dropped"):
            with self.subTest(status):
                project = {"type": "project", "id": "PRJ-0002", "title": "x", "owner": "@jun", "status": status,
                           "created_by": "agent", "reviewed_by": ""}
                out = run(docs=[doc(project, body)])
                self.assertEqual(out["tasks_overdue"] + out["tasks_today"] + out["tasks_week"], [])


class RegisterTests(unittest.TestCase):
    def test_renewal_cell_with_note_is_parsed(self):
        rep = run(dt.date(2027, 1, 20))
        self.assertIn("1Password", {x["service"] for x in rep["renewals"]})

    def test_saas_rows_are_read_by_header_name(self):
        body = ("## 목록\n\n| 서비스 | 관리자 | 용도 | 로그인 방식 | 결제수단 | 월 비용 | 갱신일 | 사용자 |\n"
                "|---|---|---|---|---|---|---|---|\n"
                "| Figma | @jun | 디자인 | Google SSO | 법인카드 4821 | 약 20,000원 | 2026-12-20 | @jun |\n")
        rep = run(docs=[doc({"type": "saas-inventory", "id": "INV-SAAS"}, body)])
        self.assertEqual(rep["renewals"], [{"service": "Figma", "renews": "2026-12-20", "admin": "@jun",
                                            "monthly": "약 20,000원"}])

    def test_a_renewal_date_that_has_passed_is_listed_until_the_next_one_is_written(self):
        """A yearly service whose cell keeps last year's date would be charged unannounced."""
        def passed(cell: str, use: str = "디자인", today=dt.date(2026, 12, 21)):
            body = ("## 목록\n\n| 서비스 | 용도 | 관리자 | 월 비용 | 갱신일 |\n|---|---|---|---|---|\n"
                    f"| Figma | {use} | @jun | 약 20,000원 | {cell} |\n")
            rep = run(today, docs=[doc({"type": "saas-inventory", "id": "INV-SAAS"}, body)])
            return rep, report.to_markdown(rep, today, None)
        rep, text = passed("2026-12-20 (연 결제)")
        self.assertEqual((rep["renewals"], [x["service"] for x in rep["renewals_passed"]]), ([], ["Figma"]))
        self.assertIn("- 2026-12-20 Figma 약 20,000원 (관리자 @jun)", text)
        self.assertIn("`records/inventory/INV-SAAS.md`", text)
        for cell, use in (("2026-12-21", "디자인"), ("매월 9일", "디자인"), ("매월 9일 (2026-01-09부터)", "디자인"), ("-", "디자인"),
                          ("- (2026-11-01 해지)", "디자인"), ("2026-12-20", "디자인 (해지 2026-12-01)")):
            with self.subTest(cell=cell, use=use):
                self.assertEqual(passed(cell, use)[0]["renewals_passed"], [])

    def test_slack_ids_by_header_name(self):
        self.assertEqual(report.chat_ids(DOCS)["@jun"], "U01EXAMPLE2")
        self.assertNotIn("@dohyun", report.chat_ids(DOCS))  # empty cell
        moved = doc({"type": "people", "id": "INV-PEOPLE"},
                    "## 목록\n\n| Slack ID | 핸들 | 이름 |\n|---|---|---|\n| U9 | @a | 가 |\n")
        old = doc({"type": "people", "id": "INV-PEOPLE"}, "## 목록\n\n| 핸들 | 이름 |\n|---|---|\n| @a | 가 |\n")
        self.assertEqual(report.chat_ids([moved]), {"@a": "U9"})
        self.assertEqual(report.chat_ids([old]), {})  # a register without the column still reads

    def test_discord_ids_by_header_name(self):
        ids = report.chat_ids(DOCS, "Discord ID")
        self.assertEqual(ids["@jun"], "100000000000000002")
        self.assertNotIn("@dohyun", ids)  # empty cell

    def test_telegram_ids_by_header_name(self):
        ids = report.chat_ids(DOCS, "Telegram ID")
        self.assertEqual(ids["@jun"], "7000000002")
        self.assertNotIn("@seoyeon", ids)  # empty cell


class FormatTests(unittest.TestCase):
    def test_record_text_hides_no_link(self):
        line = "- @jun [홈택스](https://evil.example) 5,000원"
        self.assertEqual(report.to_chat(line, None, "**"), "- @jun [홈택스] (https://evil.example) 5,000원")

    def test_slack_format(self):
        md = report.to_markdown(run(), MONDAY, None)
        text = report.to_chat(md, {"@jun": "U01EXAMPLE2"}, "*")
        self.assertFalse(any(line.startswith("#") for line in text.split("\n")))
        self.assertIn("*아침 브리핑 2026-12-14*", text)
        self.assertIn("<@U01EXAMPLE2> TASK-0002", text)
        self.assertIn("@seoyeon", text)  # no Slack ID known: stays a plain handle
        self.assertEqual(report.to_chat("<!channel> @jun A&B", {"@jun": "U1"}, "*"), "&lt;!channel> <@U1> A&amp;B")
        self.assertEqual(report.to_chat("mail a@jun.kr, @jun.", {"@jun": "U1"}, "*"), "mail a@jun.kr, <@U1>.")

    def test_discord_format(self):
        md = report.to_markdown(run(), MONDAY, None)
        text = report.to_chat(md, report.chat_ids(DOCS, "Discord ID"), "**")
        self.assertFalse(any(line.startswith("#") for line in text.split("\n")))
        self.assertIn("**아침 브리핑 2026-12-14**", text)
        self.assertIn("<@100000000000000002> TASK-0002", text)
        self.assertNotIn("U01EXAMPLE2", text)

    def test_markdown_when_nothing_to_do(self):
        empty = {k: [] for k in report.TITLES}
        self.assertIn("챙길 것이 없습니다", report.to_markdown(empty, MONDAY, None))

    def test_cli_reads_card_statements_next_to_the_records(self):
        def cli(*extra):
            buf = io.StringIO()
            with redirect_stdout(buf):
                report.main([str(EXAMPLES), "--today", "2026-12-14", "--format", "json", *extra])
            return json.loads(buf.getvalue())
        rows = cli()["cards_without_receipt"]
        self.assertEqual([r["ref"] for r in rows], ["cards/card-2026-12.csv#3", "cards/card-2026-12.csv#6",   # 6: only a guess
                                                    "cards/card-2026-12.csv#7",
                                                    "cards/card-2026-12.csv#8"])
        self.assertEqual(cli("--no-cards")["cards_without_receipt"], [])
        self.assertEqual(cli("--owner", "@jun")["cards_without_receipt"], [])

    def test_cli_formats(self):
        for fmt in ("markdown", "slack", "discord", "telegram"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                report.main([str(EXAMPLES), "--today", "2026-12-14", "--format", fmt])
            with self.subTest(fmt=fmt):
                self.assertIn("영수증 없는 카드 내역 (4)", buf.getvalue())
                self.assertIn("승인 대기 품의 (1)", buf.getvalue())

    def test_fields_of_the_wrong_kind_do_not_stop_the_brief(self):
        good = "---\ntype: task\nid: TASK-0009\ntitle: 견적\nowner: \"@jun\"\nstatus: open\ndue: 2026-12-14\n---\n"
        kinds = {"task": "due: 2026-12-14\nstatus: open", "expense": "date: 2026-12-01\nstatus: needs_info\namount: 5",
                 "approval": "status: requested\namount: 5"}
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "TASK-0009.md").write_text(good, encoding="utf-8")
            n = 0
            for kind, rest in kinds.items():
                for key in ("id", "title", "owner", "approver", "status", "approval", "match_ref", "expenses"):
                    for value in ("", " [a, b]", " 5"):
                        n += 1
                        lines = {"id": f" X-{n}", "title": " t", "owner": ' "@jun"', "approver": ' "@jun"', key: value}
                        lines.update(x.split(":", 1) for x in rest.split("\n") if x.split(":")[0] != key)
                        text = "\n".join(f"{k}:{v}" for k, v in lines.items())
                        Path(tmp, f"X-{n}.md").write_text(f"---\ntype: {kind}\n{text}\n---\n", encoding="utf-8")
            docs = report.load(Path(tmp))
            for owner in (None, "@jun"):
                rep = run(owner=owner, docs=docs)
                self.assertIn("TASK-0009", ids(rep["tasks_today"]))
                self.assertIn("TASK-0009 견적", text := report.to_markdown(rep, MONDAY, owner))
                self.assertNotIn("None", text)

    def test_an_unreadable_statement_hides_no_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, folder = Path(tmp, "records"), Path(tmp, "cards")
            root.mkdir()
            folder.mkdir()
            (folder / "a.csv").write_text("이용일자,가맹점명,이용금액\n2026-12-03,카페,5000\n", encoding="utf-8")
            (folder / "b.csv").write_text("a,b\n1,2\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                report.main([str(root), "--today", "2026-12-14"])
            self.assertIn("5,000원 카페 (cards/a.csv#2)", buf.getvalue())
            self.assertIn("- cards/b.csv", buf.getvalue())

    def test_a_matched_expense_of_an_unreadable_statement_does_not_stop_the_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, folder = Path(tmp, "records"), Path(tmp, "cards")
            root.mkdir()
            folder.mkdir()
            head = "이용일자,가맹점명,이용금액\n"
            (folder / "a.csv").write_text(head + "2026-12-03,카페,5000\n", encoding="utf-8")
            (folder / "b.csv").write_text(head + '2026-12-04,"서점,7000\n' + "x" * 140000, encoding="utf-8")
            (root / "EXP-20261204-01.md").write_text(
                "---\ntype: expense\nid: EXP-20261204-01\ntitle: 책\nowner: \"@jun\"\nstatus: recorded\n"
                "date: 2026-12-04\namount: 7000\nmerchant: 서점\npayment_method: corp_card\n"
                "match_state: matched\nmatch_ref: cards/b.csv#2\n---\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                report.main([str(root), "--today", "2026-12-14"])
            self.assertIn("5,000원 카페 (cards/a.csv#2)", buf.getvalue())
            self.assertIn("- cards/b.csv", buf.getvalue())

    def test_money_over_the_threshold_without_a_standing_approval_is_named(self):
        def paid(n, amount, date="2026-12-10", **k):
            return doc({"type": "expense", "id": f"EXP-20261210-{n:02d}", "title": f"지출{n}", "owner": "@jun",
                        "status": "recorded", "date": date, "amount": amount, **k})

        def asked(n, status, **k):
            return doc({"type": "approval", "id": f"APR-000{n}", "title": "품의", "owner": "@jun", "approver": "@minji",
                        "status": status, "amount": 500000, **k})
        docs = [asked(1, "rejected"), asked(2, "approved", expenses=["EXP-20261210-04"]), asked(3, "requested"),
                paid(1, 500000, approval="APR-0001"), paid(2, 500000), paid(3, 299999), paid(4, 500000),
                paid(5, 500000, approval="APR-0003"), paid(6, 500000, status="needs_info"),
                paid(7, 500000, date="2026-12-06"), paid(8, 500000, owner="@minji")]
        approval = {"threshold": 300000, "approver": "@minji", "second_approver": "", "second_over": 3000000}
        for owner, want in ((None, 0), ("@jun", 2), ("@minji", 2), ("@seoyeon", 0)):
            rep = report.build(docs, MONDAY, 7, owner, approval=approval)
            self.assertEqual(ids(rep["expenses_unapproved"]), ["EXP-20261210-01", "EXP-20261210-02"][:want], owner)
        text = report.to_markdown(rep := report.build(docs, MONDAY, 7, "@jun", approval=approval), MONDAY, "@jun")
        self.assertIn("- @jun EXP-20261210-01 지출1 500,000원 (2026-12-10): APR-0001 반려됨, 승인자 @minji", text)
        self.assertIn("- @jun EXP-20261210-02 지출2 500,000원 (2026-12-10): 품의 없음, 승인자 @minji", text)

    def test_an_approver_above_the_spender_still_hears_of_it(self):
        docs = [doc({"type": "expense", "id": "EXP-20261207-01", "title": "서버", "owner": "@minji", "status": "recorded",
                     "date": "2026-12-07", "amount": 5000000})]   # 7 days before MONDAY
        approval = {"threshold": 300000, "approver": "@minji", "second_approver": "@hana", "second_over": 3000000}
        for owner, want in (("@minji", ["@hana"]), ("@hana", ["@hana"]), (None, [])):
            rows = report.build(docs, MONDAY, 7, owner, approval=approval)["expenses_unapproved"]
            self.assertEqual([r["approver"] for r in rows], want, owner)

    def test_a_record_that_cannot_be_read_is_named_to_whoever_gets_the_teams_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "records")
            for name, by in (("decisions/DEC-0001", "@hana"), ("decisions/DEC-0002", '"@hana"'),
                             ("offboarding/OFF-20261231-jun", "@hana")):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / f"{name}.md").write_text(f"---\ntype: decision\nid: {name[-8:]}\nreviewed_by: {by}\n---\n",
                                                 encoding="utf-8")
            (root / "memory.md").write_text("- 줄 (@hana, 2026-12-01)\n", encoding="utf-8")
            (root / "teams/dev").mkdir(parents=True)
            (root / "teams/dev/notes.md").write_text("- 줄 (@hana, 2026-12-01)\n", encoding="utf-8")
            dec, off = "records/decisions/DEC-0001.md", "records/offboarding/OFF-20261231-jun.md"
            for channel, owner, named in (("", "@hana", [dec, off]), ("", "@jun", []), ("", None, [dec]),
                                          ("#ops", None, [dec]), ("#ops", "@hana", [off])):   # who leaves: no channel
                with self.subTest(channel=channel, owner=owner):
                    Path(tmp, "aljal.toml").write_text(
                        f'[approval]\napprover = "@hana"\n[brief]\nchannel = "{channel}"\n', encoding="utf-8")
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        report.main([str(root), "--today", "2026-12-14", *(["--owner", owner] if owner else [])])
                    self.assertEqual([x for x in (dec, off, "DEC-0002", "memory.md", "notes.md") if x in buf.getvalue()],
                                     named)
                    if named:
                        self.assertIn('`"@핸들"`', buf.getvalue())

    def test_a_misplaced_onboarding_record_is_personal_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("tasks/ONB-20270104-jun.md", "OFF-20261231-jun.md", "tasks/TASK-0001.md"):
                Path(tmp, name).parent.mkdir(exist_ok=True)
                Path(tmp, name).write_text("---\nowner: @jun\n---\n", encoding="utf-8")
            unread = []
            report.load(Path(tmp), unread)
            self.assertEqual({Path(x["file"]).name[:3]: x["personal"] for x in unread},
                             {"ONB": True, "OFF": True, "TAS": False})

    def test_a_file_that_is_not_utf8_does_not_stop_the_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "DEC-0001.md").write_bytes("---\ntype: decision\ntitle: 결정\n---\n".encode("cp949"))
            Path(tmp, "TASK-0001.md").write_text("---\ntype: task\nid: TASK-0001\n---\n", encoding="utf-8")
            self.assertEqual([d["data"]["id"] for d in report.load(Path(tmp))], ["TASK-0001"])


if __name__ == "__main__":
    unittest.main()
