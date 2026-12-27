"""카드 내역의 이 결제가 맞나요? [맞아요] [아니에요] on an expense whose card line is a guess (match_ask.py).

Runs against this repository's real scripts, through the Slack adapter.
"""
import unittest
from unittest import mock

from bot import cards, match_ask
from bot.scheduler import Scheduler
from bot.tests import fakes
from bot.tests import test_chase as tc
from bot.tests.test_actions import press

LUNCH = "EXP-20261203-01"
HEAD = "이용일자,이용카드,가맹점명,이용금액,승인번호\n"
ROW = "2026.12.03,****4821,(주)에이치푸드,9000,41000001\n"
YES, NO = cards.EXPENSE_MATCH_YES, cards.EXPENSE_MATCH_NO


class MatchAskTests(tc.SlackChaseTests):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "expenses", *tc.expense(LUNCH, "@jun", "할매국밥", "4821", amount=9000, purpose="점심"))

    def ask(self, text=HEAD + ROW, ts="1796605200.000100"):
        """The statement is read; the question the spender got."""
        self.upload(text.encode(), ts=ts)
        asked = self.questions_to("DU0JUN")
        return asked[-1] if asked else None

    def questions_to(self, channel):
        return [p for p in self.cards_to(channel) if YES in self.buttons(p)]

    def value(self, post, action=YES):
        return next(e["value"] for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]
                    if e["action_id"] == action)

    def state_of(self, doc_id=LUNCH):
        doc = self.doc(doc_id)
        return doc["match_state"], doc["match_ref"].rsplit("#", 1)[-1], doc["status"]

    def click(self, post, action, user=tc.JUN):
        return self.actions.on_click(press(action, self.value(post, action), user, "DU0JUN", "1.1"))

    def scheduler(self, **clock):
        s = Scheduler(self.store, self.people, self.messenger, self.state, self.sec.config, clock=fakes.fixed_clock(**clock))
        return s

    def test_a_no_for_a_misread_receipt_names_the_draft_it_may_be(self):
        "Two equal lunches of one day; the receipt's number was read as neither's."
        twins = HEAD + ROW + ROW.replace("41000001", "41000002")
        for status in ("recorded", "needs_info"):
            with self.subTest(status):
                self.setUp()
                self.assertTrue(self.store.update(LUNCH, {"merchant": "(주)에이치푸드", "approval_no": "41000007", "status": status}).ok)
                post = self.ask(twins)
                asked = self.state_of()[1]
                self.assertEqual(self.click(post, NO), "ok")
                other = next(e for e in self.store.all_of("expense") if e["merchant"] == "(주)에이치푸드" and e["id"] != LUNCH
                             and not e["match_ref"].endswith(f"#{asked}"))
                said = [p["text"] for p in self.slack.posts_to("DU0JUN") if "같은 결제일 수 있어요" in p["text"]]
                self.assertEqual(len(said), 1)
                self.assertIn(f"`{other['id']}`", said[0])
                self.assertEqual(said[0].count("EXP-"), 2 if status == "recorded" else 1)   # not the payment they refused
                self.assertEqual("관리자에게" in said[0], status == "recorded")

    def test_the_spender_is_asked_and_yes_settles_it(self):
        post = self.ask()
        self.assertEqual(self.buttons(post), [YES, NO])
        shown = str(post["blocks"])
        for part in (LUNCH, "할매국밥", "에이치푸드", "9,000원", "2026-12-03", "2행"):
            self.assertIn(part, shown)
        self.assertIn("후보 1건", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(self.click(post, YES, tc.MINJI), "denied")
        self.assertEqual(self.state_of(), ("candidate", "2", "recorded"))
        self.assertEqual(self.click(post, YES), "ok")
        self.assertEqual(self.state_of(), ("matched", "2", "recorded"))
        self.assertEqual(self.buttons(self.slack.named("chat_update")[-1]), [])
        for action in (YES, NO):   # a second press changes nothing
            self.assertEqual(self.click(post, action), "stale")
        self.assertEqual(self.state_of(), ("matched", "2", "recorded"))
        self.ask(ts="1796605300.000100")
        self.assertEqual(len(self.questions_to("DU0JUN")), 1)
        self.assertEqual([d for d in self.store.all_of("expense") if d["status"] == "needs_info"], [])

    POINTS = "2026.12.03,****4821,이마트,27000,41001000\n"

    def points(self, status="recorded", text=None, **fields):
        """A receipt over 30,000 without card digits; the statement has its number with 27,000. The question."""
        self.assertTrue(self.store.update(LUNCH, {"merchant": "이마트", "amount": 30000, "approval_no": "41001000",
                                                  "card_last4": None, "vat": 2727, "status": status, **fields}).ok)
        return self.ask(HEAD + (text or self.POINTS))

    def test_the_same_number_with_another_amount_is_asked_and_yes_sets_what_was_charged(self):
        for status in ("recorded", "needs_info"):
            with self.subTest(status):
                self.setUp()
                post = self.points(status)
                self.assertIn("[맞아요]를 누르면 지출 금액을 27,000원으로 고쳐요 (적어 둔 부가세는 비워요)", str(post["blocks"]))
                self.assertEqual(self.doc(LUNCH)["amount"], 30000)
                self.assertEqual(self.click(post, YES), "ok")
                doc = self.doc(LUNCH)
                self.assertEqual((*self.state_of(), doc["amount"], doc.get("vat")), ("matched", "2", status, 27000, None))
                self.ask(HEAD + self.POINTS, ts="1796605300.000100")
                self.assertEqual(len(self.questions_to("DU0JUN")), 1)
                self.assertEqual([e["id"] for e in self.store.all_of("expense") if e.get("approval_no") == "41001000"], [LUNCH])
                last = self.cards_to("DU0JUN")[-1]
                self.assertEqual("27,000원" in str(last["blocks"]) and cards.EXPENSE_CONFIRM in self.buttons(last),
                                 status == "needs_info")

    def test_the_same_card_digits_with_another_amount_are_asked_about_too(self):
        for action, amount in ((YES, 27000), (NO, 30000)):
            with self.subTest(action):
                self.setUp()
                post = self.points(card_last4="4821")
                self.assertIn("지출 금액을 27,000원으로 고쳐요", str(post["blocks"]))
                self.assertEqual(self.click(post, action), "ok")
                self.assertEqual(self.doc(LUNCH)["amount"], amount)
                self.ask(HEAD + self.POINTS, ts="1796605300.000100")
                self.assertEqual(len(self.questions_to("DU0JUN")), 1)
                self.assertEqual([e["id"] for e in self.store.all_of("expense") if e.get("approval_no") == "41001000"], [LUNCH])
        self.assertIn(f"승인번호와 카드가 `{LUNCH}`과(와) 같아서", "".join(p["text"] for p in self.slack.posts_to("DU0JUN")))

    def test_a_payment_skipped_as_recorded_names_the_expense_with_another_amount(self):
        for amount, named in ((30000, True), (27000, False)):
            with self.subTest(amount=amount):
                self.setUp()
                self.points(card_last4="4821", payment_method="personal_card", amount=amount)
                said = self.slack.posts_to("D1")[-1]["text"]
                self.assertIn("이미 기록된 결제 1건", said)
                self.assertEqual(f"`{LUNCH}` 30,000원 (카드에서 나간 금액 27,000원)" in said, named)

    def test_what_was_charged_is_less_a_refund_in_another_statement(self):
        post = self.points()
        self.upload((HEAD + "2026.12.05,****4821,이마트,-7000,41001000\n").encode(), ts="1796605300.000100")
        self.assertEqual(self.click(post, YES), "stale")   # its card said 27,000
        self.assertEqual(self.doc(LUNCH)["amount"], 30000)
        self.assertIn("20,000원으로 고쳐요", str(self.slack.named("chat_update")[-1]["blocks"]))

    def test_a_yes_that_passes_the_threshold_puts_the_late_approval_on_the_confirmation_card(self):
        big = self.POINTS.replace("27000", "330000")
        for has_card in (True, False):
            with self.subTest(has_card=has_card):
                self.setUp()
                if has_card:
                    self.state.set_card(LUNCH, "DU0JUN", "9.9")
                post = self.points(text=big, amount=290000, category="소모품비")
                self.assertEqual(self.click(post, YES), "ok")
                calls = self.slack.named("chat_update") if has_card else self.cards_to("DU0JUN")
                shown = [c for c in calls if cards.EXPENSE_LATE_APPROVAL in self.buttons(c)]
                self.assertEqual(len(shown), 1)
                self.assertEqual(shown[0].get("ts") == "9.9", has_card)
                self.assertIn("330,000원", str(shown[0]["blocks"]))
                channel, ts = self.state.card(LUNCH)
                self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, self.value(shown[0], cards.EXPENSE_LATE_APPROVAL),
                                                             tc.JUN, channel, ts)), "ok")
                self.assertEqual(self.doc(self.doc(LUNCH)["approval"])["amount"], 330000)

    def test_a_payment_cancelled_before_the_press_is_told_and_gives_no_amount(self):
        def later(_):
            self.upload((HEAD + "2026.12.05,****4821,이마트,-27000,41001000\n").encode(), ts="1796605300.000100")

        def replaced(path):
            path.write_text(HEAD + "2026.12.03,****4821,이마트,-27000,41001000\n", encoding="utf-8")

        def marked(path):
            path.write_text(HEAD.strip() + ",취소여부\n" + self.POINTS.strip() + ",취소\n", encoding="utf-8")
        for cancel in (later, replaced, marked):
            with self.subTest(cancel.__name__):
                self.setUp()
                post = self.points()
                cancel(next((self.root / "cards").glob("*.csv")))
                if cancel is later:   # nobody pressed yet
                    self.assertIn(f"{LUNCH} ", self.brief("카드 결제가 취소된 지출"))
                self.assertEqual(self.click(post, YES), "stale")
                redrawn = self.slack.named("chat_update")[-1]
                self.assertIn("취소된 결제로 나와요", str(redrawn["blocks"]))
                self.assertNotIn("고쳐요", str(redrawn["blocks"]))
                self.assertNotIn("-27,000원", str(redrawn["blocks"]))
                self.assertEqual(self.click(redrawn, YES), "ok")
                self.assertEqual((self.state_of()[0], self.doc(LUNCH)["amount"], self.doc(LUNCH)["vat"]), ("matched", 30000, 2727))
                if cancel is later:
                    self.assertIn(f"{LUNCH} ", self.brief("카드 결제가 취소된 지출"))

    def brief(self, title):
        text = self.store.run_script("report.py", "--today", "2026-12-09").stdout
        return text.partition(f"## {title}")[2].partition("\n## ")[0]

    def test_a_line_that_cannot_be_compared_any_more_is_not_called_the_same_amount(self):
        for name, text, says in (("gone", None, "카드 내역 파일을 읽을 수 없어"),
                                 ("another payment", HEAD + "2026.12.04,****4821,택시,8000,41002222\n", "다른 결제가 적혀 있어요")):
            with self.subTest(name):
                self.setUp()
                post = self.points()
                path = next((self.root / "cards").glob("*.csv"))
                path.write_text(text, encoding="utf-8") if text else path.unlink()
                self.assertEqual(self.click(post, YES), "stale")
                shown = str(self.slack.named("chat_update")[-1]["blocks"])
                self.assertIn(says, shown)
                self.assertNotIn("금액은 같은데", shown)

    def test_the_amount_written_is_the_one_the_card_showed(self):
        post, real, seen = self.points(), match_ask.look, []

        def look(store, doc):   # a refund is read right after the card was checked
            seen.append(1)
            line = real(store, doc)
            return line if len(seen) == 1 else {**line, "charged": 20000}
        with mock.patch.object(match_ask, "look", look):
            self.assertEqual(self.click(post, YES), "ok")
        self.assertEqual(self.doc(LUNCH)["amount"], 27000)

    def test_no_to_the_same_number_leaves_two_payments_and_the_amount(self):
        self.assertEqual(self.click(self.points(merchant="신세계"), NO), "ok")
        self.assertEqual((self.state_of(), self.doc(LUNCH)["amount"]), (("unmatched", "2", "recorded"), 30000))
        self.ask(HEAD + self.POINTS, ts="1796605300.000100")
        self.assertEqual(len(self.questions_to("DU0JUN")), 1)
        self.assertEqual([e["amount"] for e in self.store.all_of("expense") if e["status"] == "needs_info"], [27000])
        self.assertNotIn("같은 결제일 수 있어요", str(self.cards_to("DU0JUN")[-1]["blocks"]))

    def test_no_stays_a_no_and_the_payment_is_asked_about_as_one_without_a_receipt(self):
        post = self.ask()
        self.assertEqual(self.click(post, NO, tc.MINJI), "denied")
        self.assertEqual(self.click(post, NO), "ok")
        self.assertEqual(self.state_of(), ("unmatched", "2", "recorded"))

        def drafts():
            return [(d["merchant"], d["amount"], d["owner"], d["match_state"], d["match_ref"][-2:])
                    for d in self.store.all_of("expense") if d["status"] == "needs_info"]
        self.assertEqual(drafts(), [("(주)에이치푸드", 9000, "@jun", "matched", "#2")])
        self.assertIn(cards.EXPENSE_NO_RECEIPT, self.buttons(self.cards_to("DU0JUN")[-1]))
        self.assertEqual(self.click(post, YES), "stale")
        self.ask(ts="1796605300.000100")                                        # the same file again
        self.ask(HEAD + "2026.12.01,****4821,서점,3000,41000009\n" + ROW, ts="1796605400.000100")   # a longer export
        self.assertEqual(self.state_of(), ("unmatched", "2", "recorded"))
        self.assertEqual([d for d in drafts() if d[0] != "서점"], [("(주)에이치푸드", 9000, "@jun", "matched", "#2")])
        self.assertEqual(len(self.questions_to("DU0JUN")), 1)
        brief = self.store.run_script("report.py", "--owner", "@jun", "--today", "2026-12-08").stdout
        self.assertNotIn("이 맞는지", brief)

    def test_another_approval_number_is_asked_about_and_either_answer_leaves_one_expense_per_payment(self):
        """The same lunch two days running, or one number misread from the photo: only the spender knows."""
        for action, payments in ((YES, 1), (NO, 2)):
            with self.subTest(action):
                self.setUp()
                self.assertTrue(self.store.update(LUNCH, {"approval_no": "41000002", "merchant": "에이치푸드"}).ok)
                post = self.ask()
                self.assertIn("승인번호가 달라서 여쭤봐요 (지출 41000002, 카드 내역 41000001)", str(post["blocks"]))
                self.assertEqual(self.click(post, action), "ok")
                lunches = [d for d in self.store.all_of("expense") if "에이치푸드" in d["merchant"]]
                self.assertEqual(len(lunches), payments)

    def test_a_refused_payment_nobody_owns_stays_in_the_brief(self):
        fakes.write_record(self.root, "expenses", *tc.expense("EXP-20261129-01", "@minji", "서점", "4821", amount=7000))
        self.assertEqual(self.click(self.ask(), NO), "ok")
        self.assertEqual([d for d in self.store.all_of("expense") if d["status"] == "needs_info"], [])
        self.assertIn("'영수증 없는 카드 내역'", self.slack.posts_to("DU0JUN")[-1]["text"])
        self.assertIn("에이치푸드", self.store.run_script("report.py", "--today", "2026-12-08").stdout)

    def test_a_refused_payment_another_expense_explains_is_asked_about_there(self):
        fakes.write_record(self.root, "expenses", *tc.expense("EXP-20261204-02", "@jun", "분식집", "4821", amount=9000))
        self.assertEqual(self.click(self.ask(), NO), "ok")
        self.assertEqual(self.state_of("EXP-20261204-02"), ("candidate", "2", "recorded"))
        self.assertIn("EXP-20261204-02", str(self.questions_to("DU0JUN")[-1]["blocks"]))
        self.assertEqual([d for d in self.store.all_of("expense") if d["status"] == "needs_info"], [])

    def test_yes_to_a_payment_another_expense_has_changes_nothing(self):
        post = self.ask()
        ref = self.doc(LUNCH)["match_ref"]
        self.assertTrue(self.store.update("EXP-20261130-01", {"match_state": "matched", "match_ref": ref}).ok)
        self.assertEqual(self.click(post, YES), "stale")
        self.assertIn("EXP-20261130-01", self.slack.named("chat_postEphemeral")[-1]["text"])
        self.assertEqual(self.state_of()[0], "candidate")

    def test_a_card_from_before_the_expense_changed_decides_nothing(self):
        post = self.ask()
        self.assertTrue(self.store.update(LUNCH, {"amount": 9500}).ok)
        self.assertEqual(self.click(post, YES), "stale")
        self.assertEqual(self.state_of()[0], "candidate")
        self.assertEqual(self.buttons(self.slack.named("chat_update")[-1]), [YES, NO])

    def test_one_that_waited_from_before_is_asked_once_with_the_brief(self):
        self.ask()
        self.slack.calls.clear()
        with self.state._db() as db:
            db.execute("DELETE FROM sent")
        self.scheduler(day=8, hour=8, minute=30).morning_brief()
        self.assertEqual(len(self.questions_to("DU0JUN")), 1)
        self.scheduler(day=9, hour=8, minute=30).morning_brief()
        self.assertEqual(len(self.questions_to("DU0JUN")), 1)

    def test_a_no_holds_with_a_match_py_from_before_it_knew_refusals(self):
        script = self.root / "scripts/match.py"
        new = script.read_text(encoding="utf-8")
        old = new.replace('if e.state != "unmatched" or not e.ref:', "if True:")
        self.assertNotEqual(old, new)
        for holder, drafts in (("@minji", 0), (None, 1)):   # the card is shared: nobody to ask, the row stays free
            with self.subTest(drafts=drafts):
                self.setUp()
                script = self.root / "scripts/match.py"
                script.unlink()
                script.write_text(old, encoding="utf-8")
                if holder:
                    fakes.write_record(self.root, "expenses",
                                       *tc.expense("EXP-20261129-01", holder, "서점", "4821", amount=7000))
                self.assertEqual(self.click(self.ask(), NO), "ok")
                self.assertEqual(self.state_of(), ("unmatched", "2", "recorded"))
                self.ask(ts="1796605300.000100")
                self.assertEqual(self.state_of(), ("unmatched", "2", "recorded"))
                self.assertEqual(len([d for d in self.store.all_of("expense") if d["status"] == "needs_info"]), drafts)

    def test_the_card_of_a_refused_payment_is_not_offered_as_the_same_one(self):
        self.assertTrue(self.store.update(LUNCH, {"status": "needs_info", "reviewed_by": ""}).ok)
        fakes.write_record(self.root, "expenses", *tc.expense("EXP-20261129-01", "@jun", "서점", "4821", amount=7000))
        self.assertEqual(self.click(self.ask(), NO), "ok")
        self.assertEqual(len([d for d in self.store.all_of("expense") if d["merchant"] == "(주)에이치푸드"]), 1)
        self.assertNotIn("같은 결제일 수 있어요", str(self.actions.expense_view(*self.store.read(LUNCH))[0]))

    def share_the_card(self):
        """Nobody is its one holder any more: a payment on it is drafted for nobody."""
        fakes.write_record(self.root, "expenses", *tc.expense("EXP-20261129-01", "@minji", "서점", "4821", amount=7000))

    def test_a_no_to_one_payment_hides_no_other(self):
        self.share_the_card()
        self.ask()
        self.ask(HEAD + "2026.12.05,****4821,다른집,9000,41000005\n", ts="1796605300.000100")
        self.assertEqual(self.click(self.questions_to("DU0JUN")[-1], NO), "ok")
        brief = self.store.run_script("report.py", "--today", "2026-12-08").stdout
        self.assertIn("다른집", brief)
        self.assertIn("에이치푸드", brief)

    def test_yes_to_a_payment_another_expense_has_in_an_overlapping_file_changes_nothing(self):
        post = self.ask()
        fakes.write_record(self.root, "expenses", *tc.expense("EXP-20261203-09", "@jun", "에이치푸드", "4821", amount=9000))
        self.ask(HEAD + "2026.12.01,****4821,서점,3000,49\n" + ROW, ts="1796605300.000100")
        self.assertEqual(self.state_of("EXP-20261203-09"), ("matched", "3", "recorded"))
        self.assertEqual(self.click(post, YES), "stale")
        self.assertEqual(self.state_of()[0], "candidate")
        self.assertIn("EXP-20261203-09", self.slack.named("chat_postEphemeral")[-1]["text"])

    def test_yes_to_one_of_two_equal_payments_of_a_file(self):
        coffee = "2026.12.03,****4821,(주)에이치푸드,9000,\n"
        fakes.write_record(self.root, "expenses", *tc.expense("EXP-20261203-09", "@jun", "에이치푸드", "4821", amount=9000))
        post = self.ask(HEAD + coffee * 2)
        self.assertEqual(self.state_of("EXP-20261203-09")[0], "matched")
        self.assertEqual(self.click(post, YES), "ok")

    def test_no_to_a_payment_cancelled_in_a_later_file(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                self.setUp()
                if shared:
                    self.share_the_card()
                post = self.ask()
                self.ask(HEAD + "2026.12.06,****4821,(주)에이치푸드,-9000,41000001\n", ts="1796605300.000100")
                (self.root / "cards/broken.csv").write_text("a,b\n1,2\n", encoding="utf-8")   # stops nothing
                self.assertEqual(self.click(post, NO), "ok")
                self.assertEqual([d for d in self.store.all_of("expense") if d["status"] == "needs_info"], [])
                said = self.slack.posts_to("DU0JUN")[-1]["text"]
                self.assertIn("취소됐거나", said)
                self.assertNotIn("브리핑", said)

    def test_the_brief_is_not_named_when_an_older_match_py_hides_the_payment(self):
        self.share_the_card()
        script = self.root / "scripts/match.py"
        text = script.read_text(encoding="utf-8")
        script.unlink()
        script.write_text(text.replace('if e.state != "unmatched" or not e.ref:', "if True:")
                          .replace('"unasked": unasked,', ""), encoding="utf-8")
        self.assertEqual(self.click(self.ask(), NO), "ok")
        said = self.slack.posts_to("DU0JUN")[-1]["text"]
        self.assertIn("누가 썼는지 몰라서", said)
        self.assertNotIn("브리핑", said)

    def test_two_refusals_both_hold(self):
        self.share_the_card()
        self.click(self.ask(), NO)
        self.click(self.ask(HEAD + "2026.12.05,****4821,다른집,9000,41000005\n", ts="1796605300.000100"), NO)
        self.ask(ts="1796605400.000100")   # the first statement again
        self.assertNotIn("후보", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(self.state_of()[0], "unmatched")
        self.assertEqual(len(self.questions_to("DU0JUN")), 2)
        self.assertIn("에이치푸드", self.store.run_script("report.py", "--today", "2026-12-08").stdout)
        # match.py run by hand does not know the first no: the guess is in the brief, so it has a card again
        self.store.run_script("match.py", *sorted(f"cards/{p.name}" for p in (self.root / "cards").glob("*.csv")
                                                  if "에이치푸드" in p.read_text(encoding="utf-8")))
        self.store.refresh() if hasattr(self.store, "refresh") else None
        self.assertEqual(self.state_of()[0], "candidate")
        self.scheduler(day=9, hour=8, minute=30).morning_brief()
        self.assertEqual(len(self.questions_to("DU0JUN")), 3)

    def test_a_few_questions_a_day(self):
        rows = HEAD
        for i in range(7):
            fakes.write_record(self.root, "expenses", *tc.expense(f"EXP-20261204-1{i}", "@jun", f"{'가나다라마바사'[i] * 3}집", "4821",
                                                                  amount=20000 + i))
            rows += f"2026.12.04,****4821,{'아자차카타파하'[i] * 3},{20000 + i},5100000{i}\n"
        self.ask(rows)
        self.assertEqual(len(self.questions_to("DU0JUN")), 5)
        self.assertIn("후보 7건 (쓴 사람에게 5건을 물어봤어요. 나머지는 하루 5건씩 아침 브리핑 때 물어볼게요)",
                      self.slack.posts_to("D1")[-1]["text"])
        self.scheduler(day=8, hour=8, minute=30).morning_brief()   # the same day
        self.assertEqual(len(self.questions_to("DU0JUN")), 5)
        self.scheduler(day=9, hour=8, minute=30).morning_brief()
        self.assertEqual(len(self.questions_to("DU0JUN")), 7)

    def test_the_statement_read_again_between_the_no_and_its_draft_makes_one_draft(self):
        nameless = HEAD + ROW.replace("41000001", "")   # no approval number the store could tell a double by
        post, held = self.ask(nameless), []
        self.actions.background = held.append
        self.assertEqual(self.click(post, NO), "ok")
        owners = self.sec.chase._owners

        def meanwhile(*args):
            held.pop()()
            return owners(*args)
        self.sec.chase._owners = meanwhile
        self.ask(nameless, ts="1796605300.000100")
        self.assertEqual(held, [])
        self.assertEqual(len([d for d in self.store.all_of("expense") if d["status"] == "needs_info"]), 1)

    def test_an_expense_still_to_confirm_is_asked_about_too(self):
        self.assertTrue(self.store.update(LUNCH, {"status": "needs_info", "reviewed_by": ""}).ok)
        self.assertEqual(self.click(self.ask(), YES), "ok")
        self.assertEqual(self.state_of(), ("matched", "2", "needs_info"))


# the inherited tests run in test_chase.py
for name in [n for n in dir(tc.SlackChaseTests) if n.startswith("test_")]:
    setattr(MatchAskTests, name, None)
del name


if __name__ == "__main__":
    unittest.main()
