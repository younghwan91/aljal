"""Card statement by DM -> drafts for card payments without a receipt -> one card each for whoever spent.

Runs against this repository's real scripts (match.py, suggest.py, new.py, validate.py, report.py),
through the Slack adapter and the Discord adapter, into the same core.
"""
import json
import subprocess
import sys
import threading
import time
import unittest
from types import SimpleNamespace

from bot import cards, expense_chase, expense_checks, l1, match_ask
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import Change, RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_JUN
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, Ack, press, submit
from bot.tests.test_main import IMAGE, FakeAgent

JUN, MINJI, SEO = "U0JUN", "U0MINJI", "U0SEO"
STATEMENT = ("예시랩 법인카드 이용내역\n"
             "이용일자,이용카드,가맹점명,이용금액,승인번호\n"
             '2026.12.03,****-****-****-4821,정담한식,"54,000",30000001\n'      # @jun's card, known shop
             '2026.12.05,****-****-****-4821,새가게,"12,000",30000002\n'        # @jun's card, new shop
             '2026.12.04,****-****-****-4821,모두싸인,"33,000",30099999\n'      # already recorded (personal_card)
             '2026.12.06,****-****-****-1111,카카오T택시,"18,700",30000003\n'   # shared card: ask
             '2026.12.07,****-****-****-9999,어딘가,"5,000",30000004\n'         # nobody knows
             '2026.12.02,****-****-****-1111,택시,"8,000",30000005\n')          # explains a receipt


def expense(id_, owner, merchant, card, *, amount=10000, method="corp_card", category="여비교통비", approval_no=None,
            attendees=None, purpose="택시"):
    f = {"type": "expense", "id": id_, "title": f"{merchant} · 지출", "date": f"2026-{id_[8:10]}-{id_[10:12]}",
         "owner": owner, "status": "recorded", "created_by": "human", "reviewed_by": owner, "amount": amount,
         "merchant": merchant, "payment_method": method, "card_last4": card, "evidence": "card_slip",
         "category": category, "match_state": "unmatched", "match_ref": ""}
    if approval_no:
        f["approval_no"] = approval_no
    if attendees:
        f["attendees"] = attendees
    return f, f"# {merchant} · 지출\n\n## 용도\n\n{purpose}\n"


def seed(root):
    for f, body in (
        expense("EXP-20261201-01", "@jun", "정담 한식", "4821", category="회의비", attendees=["@jun", "@minji"],
                purpose="주간 회의 점심"),
        expense("EXP-20261204-01", "@jun", "모두싸인", "4821", amount=33000, method="personal_card",
                category="지급수수료", approval_no="30099999", purpose="전자계약"),
        expense("EXP-20261202-01", "@minji", "택시", "1111", amount=8000, approval_no="30000005"),
        expense("EXP-20261130-01", "@jun", "택시", "1111", amount=9000),
    ):
        fakes.write_record(root, "expenses", f, body)


def fix_behaviour(tb):
    """The agent of the [고칠게요] path: fills the purpose from the person's words."""
    if tb.ctx.flow == "receipt_fix":
        _, body = tb.store.read("EXP-20261205-01")
        tb.update_record({"id": "EXP-20261205-01", "fields": {"category": "회의비", "attendees": ["@jun"]},
                          "body": body.replace(expense_chase.PURPOSE_UNKNOWN, "거래처 미팅 커피")})


# the L1 answer for the photo of EXP-20261206-01 (카카오T택시 18,700원 on 12/06, card 1111)
ATTACH = fakes.expense_answer(title="카카오T택시 · 택시", date="2026-12-06", amount=18700, merchant="카카오T택시",
                              card_last4="1111", approval_no="30000003", category="여비교통비", purpose="택시")


class SlackChaseTests(unittest.TestCase):
    def setUp(self):
        fakes.keep_imports(self)
        self.root = fakes.real_repo()
        seed(self.root)
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        self.questions = PendingQuestions()
        config = lambda: load_app_config(self.root)
        self.agent = FakeAgent(self.store, self.people, config, self.questions, fix_behaviour)
        self.files = {}
        self.messenger = SlackMessenger(self.slack, "UBOT", fetch=lambda url: self.files.get(url, IMAGE))
        self.state = State(self.root / ".aljal/state.db")
        self.actions = Actions(self.store, self.people, self.messenger, self.state, config,
                               clock=fakes.fixed_clock(hour=14, minute=30))
        self.actions.background = lambda job: job()
        settings = Settings("x", "y", self.root, receipt_model="claude-haiku-5-5")
        self.l1 = fakes.FakeL1(settings, {"receipt_attach": ATTACH})
        self.sec = Secretary(settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, config, l1_runner=self.l1)
        self.asked = []
        self.answer = "1111 @minji, 9999는 모름"
        self.sec.chase.ask = lambda route, q: self.asked.append(q) or self.answer

    def upload(self, data: bytes, name="card-2026-12.csv", user=SEO, ts="1796605200.000100", channel="D1"):
        url = f"https://files.example/{ts}"
        self.files[url] = data
        event = {"type": "message", "subtype": "file_share", "channel": channel, "channel_type": "im", "user": user,
                 "text": "", "ts": ts, "files": [{"id": "F" + ts, "name": name, "mimetype": "text/csv",
                                                  "filetype": name.rsplit(".", 1)[-1], "url_private": url}]}
        return self.sec.on_message(self.messenger.incoming(event))

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]

    def cards_to(self, channel):
        return [p for p in self.slack.posts_to(channel) if p.get("blocks")]

    @staticmethod
    def buttons(post):
        return [e["action_id"] for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]]

    def test_a_card_of_someone_who_left_is_asked_about(self):
        """Nobody can confirm a draft in the name of a person who is gone, although every receipt so far is theirs."""
        fakes.set_status(self.root, "@jun", "퇴사 2020-01-01")
        for answer, owner in (("4821 @jun", None), ("4821 @minji", "@minji")):
            with self.subTest(answer=answer):
                self.asked.clear()
                self.answer = answer
                self.upload(STATEMENT.encode("cp949"), ts=f"17966052{len(answer):02d}.000100")
                self.assertRegex(self.asked[0], r"끝 4821 \d건 \(지난 기록: @jun\)")
                found = self.store.read("EXP-20261203-01")
                self.assertEqual(found and found[0]["owner"], owner)

    def test_statement_to_one_card_per_payment(self):
        self.assertEqual(self.upload(STATEMENT.encode("cp949")), "card_statement")
        csv = sorted((self.root / "cards").glob("*.csv"))
        self.assertEqual(len(csv), 1)
        ref = f"cards/{csv[0].name}"
        # the known receipt is matched (row 8), and only match_state/match_ref changed on it
        self.assertEqual((self.doc("EXP-20261202-01")["match_state"], self.doc("EXP-20261202-01")["match_ref"]),
                         ("matched", f"{ref}#8"))
        # asked once about the cards nobody (or several people) used
        self.assertEqual(len(self.asked), 1)
        self.assertIn("끝 1111 1건 (지난 기록:", self.asked[0])
        self.assertIn("끝 9999 1건", self.asked[0])
        known = self.doc("EXP-20261203-01")
        self.assertEqual((known["owner"], known["status"], known["created_by"], known["evidence"]),
                         ("@jun", "needs_info", "agent", "none"))
        self.assertEqual((known["category"], known["attendees"], known["card_last4"], known["approval_no"]),
                         ("회의비", ["@jun", "@minji"], "4821", "30000001"))
        self.assertEqual((known["match_state"], known["match_ref"]), ("matched", f"{ref}#3"))
        self.assertIn("주간 회의 점심", self.store.read("EXP-20261203-01")[1])
        new_shop = self.doc("EXP-20261205-01")
        self.assertEqual(new_shop["category"], "기타")
        self.assertIn("(확인 필요)", self.store.read("EXP-20261205-01")[1])
        self.assertEqual(self.doc("EXP-20261206-01")["owner"], "@minji")      # from the uploader's answer
        self.assertIsNone(self.store.read("EXP-20261204-02"))                  # the recorded approval: skipped
        self.assertIsNone(self.store.read("EXP-20261207-01"))                  # unknown card: left for the brief
        # one card per payment, to whoever spent; [이대로 확정] only when nothing is missing
        jun = self.cards_to("DU0JUN")
        self.assertEqual([self.buttons(c) for c in jun],
                         [[cards.EXPENSE_CONFIRM, cards.EXPENSE_PHOTO, cards.EXPENSE_NO_RECEIPT],
                          [cards.EXPENSE_PHOTO, cards.EXPENSE_NO_RECEIPT]])
        self.assertIn("영수증이 없는 카드 결제예요", jun[0]["text"] + jun[0]["blocks"][0]["text"]["text"])
        intro = [p for p in self.slack.posts_to("DU0JUN") if not p.get("blocks")][0]["text"]
        self.assertIn("@seoyeon님이 올린 카드 내역에서 영수증이 없는 결제 2건", intro)
        self.assertIn("1건은 지난번 같은 가맹점의 확정 기록으로", intro)
        self.assertEqual(len(self.cards_to("DU0MINJI")), 1)
        summary = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("영수증과 맞춘 결제 1건", summary)
        self.assertIn("@jun 2건, @minji 1건", summary)
        self.assertIn("이미 기록된 결제 1건", summary)
        self.assertIn("쓴 사람을 몰라 남긴 결제 1건 (카드 9999)", summary)
        # everything is committed and valid; the statement file went in with it
        self.assertEqual(fakes.git_status(self.root), "")
        self.assertEqual(self.store.run_script("validate.py", "records").returncode, 0)
        # the brief: 소명 대기 per person; paid more than 7 days ago goes to the top
        brief = json.loads(self.store.run_script("report.py", "--format", "json", "--today", "2026-12-13").stdout)
        self.assertEqual([x["doc"] for x in brief["explain_overdue"]], ["EXP-20261203-01", "EXP-20261205-01"])
        self.assertEqual([x["doc"] for x in brief["expenses_to_explain"]], ["EXP-20261206-01"])
        # left for a person: the unknown card, and the approval recorded as a personal card on a corporate statement
        self.assertEqual([r["merchant"] for r in brief["cards_without_receipt"]], ["모두싸인", "어딘가"])
        # the same file again finds nothing new
        self.asked.clear()
        self.upload(STATEMENT.encode("cp949"), ts="1796605999.000100")
        self.assertEqual(len(list((self.root / "cards").glob("*.csv"))), 1)
        again = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("영수증 없는 결제 2건", again)          # the recorded approval and the unknown card
        self.assertNotIn("소명 카드를 보냈어요", again)
        self.assertEqual(len(self.cards_to("DU0JUN")), 2)

    def test_the_uploader_says_it_was_them(self):
        self.answer = "저예요"
        self.upload(STATEMENT.encode("utf-8"))
        self.assertEqual([self.doc(i)["owner"] for i in ("EXP-20261206-01", "EXP-20261207-01")], ["@seoyeon"] * 2)
        self.assertNotIn("쓴 사람을 몰라", self.slack.posts_to("D1")[-1]["text"])

    def test_payments_left_over_name_the_brief_that_lists_them(self):
        path = self.root / "aljal.toml"
        path.write_text(path.read_text(encoding="utf-8").replace('channel = "#ops"', 'channel = ""'), encoding="utf-8")
        self.answer = "모름"
        self.upload(STATEMENT.encode("utf-8"))
        self.assertIn("@minji의 아침 브리핑", self.asked[0])
        self.assertIn("@minji의 아침 브리핑", self.slack.posts_to("D1")[-1]["text"])

    def test_one_closed_dm_does_not_stop_the_others_cards(self):
        fakes.refuse(self.slack, "chat_postMessage", {"DU0JUN"})
        self.upload(STATEMENT.encode("cp949"))
        self.assertTrue(self.cards_to("DU0MINJI"))
        self.assertIn("카드를 보내지 못했어요", self.slack.posts_to("D1")[-1]["text"])

    def test_a_question_that_was_not_posted_waits_for_nothing(self):
        del self.sec.chase.ask
        self.sec.chase.ask = self.sec.chase._ask
        fakes.refuse(self.slack, "chat_postMessage", {"D1"})
        with self.assertRaises(RuntimeError):
            self.upload(STATEMENT.encode("cp949"))
        self.assertFalse(self.questions.waiting("D1", None, SEO))

    def test_confirm_as_is_records_it(self):
        self.upload(STATEMENT.encode("utf-8"))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261203-01", MINJI)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261203-01", JUN)), "ok")
        d = self.doc("EXP-20261203-01")
        self.assertEqual((d["status"], d["reviewed_by"]), ("recorded", "@jun"))
        closed = self.slack.named("chat_update")[-1]
        self.assertIn("영수증이 없는 카드 결제예요", closed["blocks"][0]["text"]["text"])
        self.assertIn("확인됨 — @jun", closed["blocks"][-1]["elements"][0]["text"])

    def test_no_receipt_reason_then_the_agent_fills_what_is_missing(self):
        self.upload(STATEMENT.encode("utf-8"))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_NO_RECEIPT, "EXP-20261205-01", MINJI)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_NO_RECEIPT, "EXP-20261205-01", JUN)), "modal")
        view = self.slack.named("views_open")[-1]["view"]
        self.assertEqual(view["callback_id"], cards.VIEW_NO_RECEIPT)
        self.assertIn("용도", view["blocks"][0]["label"]["text"])
        forged = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_NO_RECEIPT, "EXP-20261205-01", MINJI, "x", forged)),
                         "denied")
        self.assertEqual(forged.calls[0]["response_action"], "errors")
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_NO_RECEIPT, "EXP-20261205-01", JUN,
                                                     "분실했어요. 거래처 미팅 커피")), "ok")
        doc, body = self.store.read("EXP-20261205-01")
        self.assertIn("영수증 없음: 분실했어요. 거래처 미팅 커피", body)
        self.assertEqual((doc["status"], doc["evidence"], doc["category"]), ("needs_info", "none", "회의비"))
        flow, prompt, _ = self.agent.runs[-1]
        self.assertEqual(flow, "receipt_fix")
        self.assertIn("분실했어요", prompt)
        fresh = self.cards_to("DU0JUN")[-1]       # the fixed draft's new card offers the confirm
        self.assertEqual(self.buttons(fresh)[0], cards.EXPENSE_CONFIRM)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, "EXP-20261205-01", JUN)), "ok")
        self.assertEqual(self.store.run_script("validate.py", "records").returncode, 0)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_reason_without_anything_missing_needs_no_agent(self):
        self.upload(STATEMENT.encode("utf-8"))
        runs = len(self.agent.runs)
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_NO_RECEIPT, "EXP-20261203-01", JUN, "분실")), "ok")
        self.assertEqual(len(self.agent.runs), runs)
        update = self.slack.named("chat_update")[-1]
        self.assertIn(cards.EXPENSE_CONFIRM, [e["action_id"] for b in update["blocks"] if b["type"] == "actions"
                                              for e in b["elements"]])
        self.assertIn("영수증 없음: 분실", self.store.read("EXP-20261203-01")[1])

    def test_photo_button_attaches_the_next_photo(self):
        self.upload(STATEMENT.encode("utf-8"))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_PHOTO, "EXP-20261206-01", JUN)), "denied")
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_PHOTO, "EXP-20261206-01", MINJI)), "ok")
        self.assertIn("사진을 기다려요", self.slack.named("chat_update")[-1]["blocks"][-1]["elements"][0]["text"])
        photo = {"type": "message", "subtype": "file_share", "channel": "DU0MINJI", "channel_type": "im",
                 "user": MINJI, "text": "", "ts": "1796609999.000100",
                 "files": [{"id": "F9", "name": "r.jpg", "mimetype": "image/jpeg", "filetype": "jpg",
                            "url_private": "https://files.example/photo"}]}
        self.assertEqual(self.sec.on_message(self.messenger.incoming(photo)), "receipt")
        doc = self.doc("EXP-20261206-01")
        self.assertTrue(doc["attachment"].startswith("attachments/receipts/2026/12/"))
        self.assertEqual((doc["evidence"], doc["approval_no"], doc["amount"]), ("card_slip", "30000003", 18700))
        self.assertEqual([r[0] for r in self.l1.runs], ["receipt_attach"])   # no second expense
        self.assertEqual(self.agent.runs, [])
        self.assertEqual(self.l1.ctxs[0].attachment, doc["attachment"])   # the image goes with the request
        self.assertIn("`EXP-20261206-01`에 영수증 내용을 반영했어요", self.slack.posts_to("DU0MINJI")[-1]["text"])
        self.assertEqual(len(self.store.all_of("expense")), 7)
        fresh = self.cards_to("DU0MINJI")[-1]          # now the ordinary receipt card
        self.assertEqual(self.buttons(fresh), [cards.EXPENSE_CONFIRM, cards.EXPENSE_FIX])
        self.assertIsNone(self.state.photo_wait(MINJI))
        self.assertEqual(fakes.git_status(self.root), "")
        # the next photo is an ordinary receipt again
        self.files["https://files.example/other"] = b"another receipt"
        other = dict(photo, ts="1796610999.000100", files=[dict(photo["files"][0], id="F10",
                                                                url_private="https://files.example/other")])
        self.sec.on_message(self.messenger.incoming(other))
        self.assertEqual(self.l1.runs[-1][0], "receipt")

    def receipt_after_the_statement(self, csv_no="01234567", more="", text="", **answer):
        """(the bot's reply, the receipt's own expense or None): @jun's receipt sent without [사진 보낼게요]."""
        self.answer = "@jun"
        self.upload(("이용일자,이용카드,가맹점명,이용금액,승인번호\n"
                     f"2026.12.03,****-****-****-4821,스타벅스코리아,12000,{csv_no}\n" + more).encode())
        before = {e["id"] for e in self.store.all_of("expense")}
        self.l1.answers["receipt"] = fakes.expense_answer(**{
            "title": "스타벅스 · 커피", "date": "2026-12-03", "amount": 12000, "merchant": "스타벅스 강남점",
            "card_last4": "4821", "approval_no": "01234567", "category": "복리후생비", "purpose": "커피", **answer})
        self.files["https://files.example/late"] = b"a late receipt"
        self.sec.on_message(self.messenger.incoming(
            {"type": "message", "subtype": "file_share", "channel": "DU0JUN", "channel_type": "im", "user": JUN,
             "text": text, "ts": "1796609999.000100",
             "files": [{"id": "F9", "name": "r.jpg", "mimetype": "image/jpeg", "filetype": "jpg",
                        "url_private": "https://files.example/late"}]}))
        made = [e for e in self.store.all_of("expense") if e["id"] not in before]
        return self.slack.posts_to("DU0JUN")[-1]["text"], made[0] if made else None

    def test_the_same_approval_number_is_one_payment_however_it_is_written(self):
        for name, args in {"zero dropped": {"csv_no": "1234567"}, "masked card": {"card_last4": None}}.items():
            with self.subTest(name):
                self.setUp()
                reply, made = self.receipt_after_the_statement(**args)
                self.assertIsNone(made)
                self.assertIn("이미 `EXP-20261203-01`", reply)
                self.assertIn("[사진 보낼게요]", reply)

    def test_a_receipt_that_may_be_a_statement_payment_warns_on_the_card_and_in_the_reply(self):
        for name, args in {"no number read": {}, "the day before, masked": {"card_last4": None, "date": "2026-12-02"}}.items():
            with self.subTest(name):
                self.setUp()
                reply, made = self.receipt_after_the_statement(approval_no=None, **args)
                card = json.dumps(self.cards_to("DU0JUN")[-1]["blocks"], ensure_ascii=False)
                for text in (reply, card):
                    self.assertIn("`EXP-20261203-01`", text)
                    self.assertIn("같은 결제일 수 있어요", text)
                    self.assertIn("[사진 보낼게요]", text)
                self.assertIn(made["id"], card)
                self.assertIn(cards.EXPENSE_CONFIRM, self.buttons(self.cards_to("DU0JUN")[-1]))   # still recordable
                self.assertFalse(self.doc("EXP-20261203-01").get("attachment"))

    LIST = "승인일자,카드번호,가맹점명,승인금액,승인번호\n2026-12-03,****-4821,이마트 성수점,33000,41000001\n"
    BILL = "이용일자,이용카드,가맹점명,이용금액\n"

    def drafted(self, *texts):
        """The drafts made from the statements, sent one after the other."""
        before = {e["id"] for e in self.store.all_of("expense")}
        for n, text in enumerate(texts):
            self.upload(text.encode(), ts=f"17966053{n:02d}.000100")
        return sorted(e["id"] for e in self.store.all_of("expense") if e["id"] not in before)

    def test_the_bill_after_the_approval_list_makes_no_second_draft(self):
        bill = self.BILL + "2026.12.03,****-4821,이마트,33000\n"
        for files in ((self.LIST, bill), (bill, self.LIST)):
            with self.subTest(files[0][:4]):
                self.setUp()
                self.assertEqual(self.drafted(*files), ["EXP-20261203-01"])

    def test_a_payment_the_bill_tells_differently_is_drafted_with_a_warning(self):
        for row, made in (("2026.12.03,****-4821,에스에스지,33000", "EXP-20261203-02"),
                          ("2026.12.07,****-4821,이마트 성수점,33000", "EXP-20261207-01")):
            with self.subTest(row):
                self.setUp()
                self.assertEqual(self.drafted(self.LIST, self.BILL + row + "\n"), ["EXP-20261203-01", made])
                card = json.dumps(self.cards_to("DU0JUN")[-1]["blocks"], ensure_ascii=False)
                self.assertIn("다른 카드 내역으로 적은 `EXP-20261203-01` (이마트 성수점, 2026-12-03)과(와) 같은 결제일 수 있어요", card)
                self.assertIn("↔ `EXP-20261203-01`", self.slack.posts_to("D1")[-1]["text"])
                self.assertIn("`EXP-20261203-01`", expense_checks.twin_line(self.store, {**self.doc(made), "attachment": "x"}))
                doc, body = self.store.read("EXP-20261203-01")
                fakes.write_record(self.root, "expenses", {**doc, "status": "recorded", "reviewed_by": "@jun"}, body)
                self.assertIn(f"`{made}` 기록 파일을 지워", expense_checks.twin_line(self.store, self.doc(made)))

    def test_the_receipt_of_a_bills_draft_is_told_when_its_number_comes(self):
        f, body = expense("EXP-20261203-01", "@jun", "이마트 성수점", "4821", amount=36000, approval_no="41000001")
        fakes.write_record(self.root, "expenses", f, body)   # 3,000 paid with points
        self.drafted(self.BILL + "2026.12.03,****-4821,이마트 성수점,33000\n")
        self.assertEqual(expense_checks.twin_line(self.store, self.doc(self.B)), "")
        self.upload(self.LIST.encode(), ts="1796606300.000100")
        self.assertIn(f"`{self.A}` ↔ `{self.B}`", self.slack.posts_to("D1")[-1]["text"])
        redrawn = [k for n, k in self.slack.calls if n == "chat_update"][-1]
        self.assertIn(f"`{self.A}` (이마트 성수점, 36,000원, 2026-12-03)", json.dumps(redrawn["blocks"], ensure_ascii=False))

    def test_a_cancellation_that_may_be_a_payments_is_told_on_its_card_and_in_the_brief(self):
        numbers = "이용일자,카드번호,가맹점명,이용금액,승인번호,거래구분\n"
        for name, (no, back) in {"no numbers": ("", ""), "masked": ("4100****", "4100****"), "only one": ("41000001", "")}.items():
            for later in (False, True):
                for status in ("needs_info", "recorded") if later else ("needs_info",):
                    with self.subTest(name, later=later, status=status):
                        self.setUp()
                        pay, gone = f"20261203,4821,코레일,59800,{no},승인\n", f"20261205,4821,코레일,59800,{back},취소\n"
                        self.assertEqual(self.drafted(numbers + pay + ("" if later else gone)), [self.A])
                        if status == "recorded":
                            doc, body = self.store.read(self.A)
                            fakes.write_record(self.root, "expenses", {**doc, "status": status, "reviewed_by": "@jun"}, body)
                        if later:
                            self.upload((numbers + gone).encode(), ts="1796606300.000100")
                        shown = [k for n, k in self.slack.calls if k.get("blocks") and self.A in str(k["blocks"])][-1]
                        self.assertIn("취소일 수 있는 행이 있어요 (2026-12-05, 59,800원)", json.dumps(shown["blocks"], ensure_ascii=False))
                        brief = self.store.run_script("report.py", "--today", "2026-12-15", "--owner", "@jun").stdout
                        self.assertRegex(brief, rf"{self.A} .*#\d 행이 이 결제의 취소일 수 있어요")

    def test_a_deleted_expense_settles_the_cancellation_for_good(self):
        """Two like payments, one cancelled: the deleted one was it. The other's card and the brief are quiet, no draft again."""
        head, pay = "이용일자,카드번호,가맹점명,이용금액,거래구분\n", "20261203,4821,코레일,59800,승인\n"
        rows = head + pay * 2 + "20261205,4821,코레일,59800,취소\n"
        self.assertEqual(self.drafted(rows), [self.A, self.B])
        self.assertIn("취소일 수", match_ask.cancel_line(self.store, self.doc(self.B)))
        self.assertTrue(self.store.write([Change(doc_id=self.A, remove=True)], "records: delete").ok)
        self.assertEqual(match_ask.cancel_line(self.store, self.doc(self.B)), "")
        self.upload((rows + "20261207,4821,새가게,8000,승인\n").encode(), ts="1796606300.000100")
        self.assertEqual(sorted(e["id"] for e in self.store.all_of("expense") if e.get("merchant") in ("코레일", "새가게")),
                         [self.B, "EXP-20261207-01"])
        brief = self.store.run_script("report.py", "--today", "2026-12-15").stdout
        self.assertNotIn("취소일 수", brief)
        self.assertNotIn("영수증 없는 카드 내역", brief)

    def test_two_drafts_of_one_payment_from_before_name_each_other(self):
        self.drafted(self.LIST)
        doc, body = self.store.read("EXP-20261203-01")
        (self.root / "cards/bill.csv").write_text(self.BILL + "2026.12.03,****-4821,이마트 성수점,33000\n", encoding="utf-8")
        fakes.write_record(self.root, "expenses", {**{k: v for k, v in doc.items() if k != "approval_no"},
                                                   "id": "EXP-20261203-02", "match_ref": "cards/bill.csv#2"}, body)
        for mine, other in ((self.A, self.B), (self.B, self.A)):
            self.assertIn(f"`{other}`", expense_checks.twin_line(self.store, self.doc(mine)))

    def test_a_dash_is_no_approval_number(self):
        head = self.LIST.splitlines()[0] + "\n"
        rows = "2026-12-03,****-4821,KT통신,33000,-\n2026-12-04,****-4821,한국전력,55000,-\n"
        made = self.drafted(head + rows, head + "2026-12-10,****-4821,도시가스,66000,-\n")
        self.assertEqual([self.doc(i)["merchant"] for i in made], ["KT통신", "한국전력", "도시가스"])

    def send_photo(self, data=b"a late receipt", ts="1796620000.000100", user=JUN):
        """The person's photo in the DM; the bot's replies to it."""
        self.files[f"https://files.example/{ts}"] = data
        before = len(self.slack.posts_to("D" + user))
        self.sec.on_message(self.messenger.incoming(
            {"type": "message", "subtype": "file_share", "channel": "D" + user, "channel_type": "im", "user": user,
             "text": "", "ts": ts, "files": [{"id": "F" + ts, "name": "r.jpg", "mimetype": "image/jpeg",
                                              "filetype": "jpg", "url_private": f"https://files.example/{ts}"}]}))
        return "\n".join(p["text"] for p in self.slack.posts_to("D" + user)[before:])

    A, B = "EXP-20261203-01", "EXP-20261203-02"

    def warned(self, csv_no="", read=None, **answer):
        """Statement draft A, its receipt sent without the button (B, with a warning), then A's button."""
        f, body = expense("EXP-20261120-01", "@jun", "스타벅스코리아", "4821", category="복리후생비", purpose="팀 커피")
        fakes.write_record(self.root, "expenses", f, body)
        reply, made = self.receipt_after_the_statement(csv_no=csv_no, **answer)
        self.assertEqual(made["id"], self.B)
        self.assertIn("같은 결제일 수 있어요", reply)
        self.l1.answers["receipt_attach"] = {**self.l1.answers["receipt"], **(read or {})}
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_PHOTO, self.A, JUN)), "ok")

    def script(self, name, *args):
        return subprocess.run([sys.executable, str(self.root / "scripts" / name), *args], capture_output=True,
                              text=True, cwd=self.root).stdout

    def test_the_same_photo_after_the_button_makes_the_two_drafts_one_payment(self):
        self.warned()     # the statement has no approval number, the receipt has one
        reply = self.send_photo()
        self.assertIn(f"`{self.B}`은(는) `{self.A}`와(과) 같은 결제라서 지우고", reply)
        self.assertNotIn("not updated", reply)
        self.assertIsNone(self.store.read(self.B))
        a = self.doc(self.A)
        self.assertEqual((a["evidence"], a["approval_no"], bool(a["attachment"])), ("card_slip", "01234567", True))
        self.assertTrue((self.root / a["attachment"]).is_file())
        gone = fakes._git(self.root, "log", "--diff-filter=D", "--name-only", "--format=%H").split()
        self.assertEqual(gone[1:], [f"records/expenses/{self.B}.md"])
        self.assertIn(f"{self.A}.md", fakes._git(self.root, "show", "--name-only", "--format=", gone[0]))
        self.assertIn(f"`{self.A}`와(과) 같은 결제", json.dumps(self.slack.named("chat_update"), ensure_ascii=False))
        self.assertIsNone(self.state.card(self.B))        # a later record may get this id
        fresh = next(e for b in self.cards_to("DU0JUN")[-1]["blocks"] if b["type"] == "actions" for e in b["elements"]
                     if e["action_id"] == cards.EXPENSE_CONFIRM)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, fresh["value"], JUN)), "ok")
        same = [e for e in self.store.all_of("expense") if e["amount"] == 12000]
        self.assertEqual([(e["id"], e["status"]) for e in same], [(self.A, "recorded")])
        self.assertIn(", ok", self.script("validate.py", "records"))
        self.assertIn("챙길 것이 없습니다", self.script("report.py", "--today", "2026-12-08"))
        self.assertEqual(fakes.git_status(self.root), "")

    def test_a_new_photo_with_the_same_approval_does_the_same(self):
        self.warned()
        self.assertIn("같은 결제라서 지우고", self.send_photo(b"taken again"))
        self.assertIsNone(self.store.read(self.B))
        self.assertTrue(self.doc(self.A)["attachment"])

    def test_a_new_photo_without_the_same_approval_leaves_the_draft_and_names_it(self):
        """Two equal coffees of one day at one shop differ only by what a photo may not show."""
        for name, (first, read) in {"another number": ("01234567", {"approval_no": "7654321"}),
                                    "no number on either": (None, {}), "none on the second": ("01234567", {"approval_no": None}),
                                    "none on the first": (None, {"approval_no": "01234567"})}.items():
            with self.subTest(name):
                self.setUp()
                self.warned(approval_no=first, read=read)
                reply = self.send_photo(b"another cup")
                self.assertIsNotNone(self.store.read(self.B))
                self.assertIn(f"`{self.B}`은(는) 그대로", reply)
                self.assertTrue(self.doc(self.A)["attachment"])

    def test_a_receipt_over_another_amount_with_the_same_number_joins_its_payment(self):
        """Points or a refund: the receipt says 15,000, the card paid 12,000, and the receipt hides the card's digits."""
        for data in (b"a late receipt", b"taken again"):
            with self.subTest(data=data):
                self.setUp()
                self.warned("01234567", card_last4=None, amount=15000, vat=1363)
                card = json.dumps(self.cards_to("DU0JUN")[-1]["blocks"], ensure_ascii=False)
                self.assertIn("회사가 낸 돈은 카드에서 나간 12,000원이에요", card)
                reply = self.send_photo(data)
                self.assertIn(f"`{self.B}`은(는) `{self.A}`와(과) 같은 결제라서 지우고", reply)
                self.assertIn("영수증은 15,000원인데 회사가 낸 돈은 카드에서 나간 12,000원이라", reply)
                self.assertIsNone(self.store.read(self.B))
                a = self.doc(self.A)
                self.assertEqual((a["amount"], a.get("vat"), a["evidence"], bool(a["attachment"])), (12000, None, "card_slip", True))

    def test_the_expense_a_question_about_another_line_is_on_is_not_merged_away(self):
        """One order, two payments with one approval number: 12,000 is a draft, the question is about 18,000."""
        for data in (b"a late receipt", b"taken again"):
            with self.subTest(data=data):
                self.setUp()
                self.warned("01234567", card_last4=None, amount=30000)
                self.assertTrue(self.store.update(self.B, {"match_state": "candidate", "match_ref": "cards/other.csv#2"}).ok)
                reply = self.send_photo(data)
                self.assertIsNotNone(self.store.read(self.B))
                self.assertIn("카드 내역이 맞는지 먼저 답해 주셔야 해서", reply)

    def test_the_payment_confirmed_before_its_receipt_came_is_named(self):
        self.answer = "@jun"
        self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.03,****4821,스타벅스코리아,12000,01234567\n".encode())
        self.assertTrue(self.store.update(self.A, {"status": "recorded", "reviewed_by": "@jun"}).ok)
        reply, made = self.receipt_after_the_statement(card_last4=None, amount=15000)
        self.assertIn(f"이미 적은 `{self.A}`", reply)
        self.assertIn(f"관리자에게 `{made['id']}` 기록 파일을", reply)

    def test_the_draft_names_the_receipt_with_its_number_on_a_card_called_personal(self):
        for status, how in (("needs_info", "[사진 보낼게요]를 누른 뒤"), ("recorded", "의 금액도 고쳐 달라고")):
            with self.subTest(status):
                self.setUp()
                f, body = expense("EXP-20261203-01", "@jun", "스타벅스", None, amount=15000, method="personal_card",
                                  approval_no="01234567")
                fakes.write_record(self.root, "expenses", {**f, "status": status}, body)
                self.answer = "@jun"
                self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.03,****4821,스타벅스코리아,12000,01234567\n".encode())
                card = json.dumps(self.cards_to("DU0JUN")[-1]["blocks"], ensure_ascii=False)
                self.assertIn("`EXP-20261203-01` (스타벅스, 15,000원", card)
                self.assertIn(how, card)

    def edit(self, doc_id, purpose=None, **fields):
        """What [고칠게요] leaves: the person's words, committed."""
        _, body = self.store.read(doc_id)
        res = self.store.update(doc_id, fields, body=l1.with_purpose(body, purpose) if purpose else None)
        self.assertTrue(res.ok, res.errors)

    def test_what_the_person_wrote_on_the_removed_draft_moves_with_the_photo(self):
        for data in (b"a late receipt", b"taken again"):
            with self.subTest(data=data):
                self.setUp()
                self.warned()
                self.edit(self.B, "한빛정밀 계약 미팅 커피", category="기업업무추진비", attendees=["@jun", "@minji"],
                          counterparty="한빛정밀", vat=1000)
                reply = self.send_photo(data)
                self.assertIsNone(self.store.read(self.B))
                doc, body = self.store.read(self.A)
                self.assertEqual((doc["category"], doc["attendees"], doc["counterparty"], doc["vat"]),
                                 ("기업업무추진비", ["@jun", "@minji"], "한빛정밀", 1000))
                self.assertIn("한빛정밀 계약 미팅 커피", body)
                self.assertNotIn("팀 커피", body)            # the guess from the last time
                for told in ("기업업무추진비", "@minji", "한빛정밀 계약 미팅 커피", "부가세 1000"):
                    self.assertIn(told, reply)
                self.assertEqual(len(fakes._git(self.root, "log", "--diff-filter=D", "--format=%H").split()), 1)

    def test_the_words_sent_with_the_first_photo_move_too(self):
        self.warned(text="한빛정밀 미팅, 민지랑", purpose="한빛정밀 미팅", category="회의비", attendees=["@jun", "@minji"],
                    from_message=["purpose", "category", "attendees"], read={"from_message": []})
        self.send_photo()
        doc, body = self.store.read(self.A)
        self.assertEqual((doc["category"], doc["attendees"]), ("회의비", ["@jun", "@minji"]))
        self.assertIn("한빛정밀 미팅", body)

    def test_words_on_both_drafts_that_differ_keep_both(self):
        for name, on_a, on_b, also in (("purpose", {"purpose": "팀 간식"}, {"purpose": "거래처 커피"}, "팀 간식"),
                                       ("category", {"category": "소모품비"}, {"category": "회의비"}, "소모품비")):
            for data in (b"a late receipt", b"taken again"):
                with self.subTest(name, data=data):
                    self.setUp()
                    self.warned()
                    self.edit(self.A, **on_a)
                    self.edit(self.B, **on_b)
                    before = self.store.read(self.B)
                    reply = self.send_photo(data)
                    self.assertEqual(self.store.read(self.B), before)
                    self.assertIn(f"`{self.B}`", reply)
                    self.assertIn(also, reply)
                    self.assertEqual(self.doc(self.A).get("category"), on_a.get("category", "복리후생비"))

    def test_what_only_the_kept_draft_says_stays(self):
        self.warned(purpose="(확인 필요)")
        self.edit(self.A, "팀 간식", attendees=["@jun"])
        self.send_photo()
        self.assertIsNone(self.store.read(self.B))
        self.assertIn("팀 간식", self.store.read(self.A)[1])
        self.assertEqual(self.doc(self.A)["attendees"], ["@jun"])

    def test_a_section_the_person_added_keeps_the_draft(self):
        self.warned()
        _, body = self.store.read(self.B)
        self.assertTrue(self.store.update(self.B, {}, body=body + "\n## 메모\n\n사람이 적은 말\n").ok)
        self.assertIn(f"`{self.B}`", self.send_photo())
        self.assertIsNotNone(self.store.read(self.B))

    def test_what_a_person_or_a_record_holds_on_to_is_never_removed(self):
        def confirmed():
            self.assertTrue(self.store.update(self.B, {"status": "recorded", "reviewed_by": "@jun"}).ok)

        def approval():
            made = self.store.create("approval", title="커피", owner="@jun", date="2026-12-01", fields={
                "amount": 12000, "approver": "@minji", "payment_method": "corp_card"}, body="## 목적\n\n커피\n\n## 품목\n\n| 품명 | 수량 | 단가 | 금액 |\n|---|---|---|---|\n| 커피 | 1 | 12000 | 12000 |\n\n## 첨부\n\n없음\n")
            self.assertTrue(made.ok, made.errors)
            self.assertTrue(self.store.update(self.B, {"approval": made.id}).ok)
            fakes.write_record(self.root, "approvals", dict(APPROVAL, id="APR-0099", owner="@jun"), APPROVAL_BODY)
            self.assertTrue(self.store.update(self.A, {"approval": "APR-0099"}).ok)

        def referred():
            body = self.store.read("EXP-20261201-01")[1]
            self.assertTrue(self.store.update("EXP-20261201-01", {}, body=body + f"\n{self.B} 참고\n").ok)

        def uncommitted():
            path = self.store.path_of(self.B)
            path.write_text(path.read_text(encoding="utf-8") + "\n손으로 적은 말\n", encoding="utf-8")
        for hold in (confirmed, approval, referred, uncommitted):
            for data in (b"a late receipt", b"taken again"):
                with self.subTest(hold.__name__, data=data):
                    self.setUp()
                    self.warned()
                    hold()
                    reply = self.send_photo(data)
                    self.assertIsNotNone(self.store.read(self.B))
                    self.assertIn(f"`{self.B}`", reply)
                    for english in ("already", "not updated", "duplicate", "records/"):
                        self.assertNotIn(english, reply)
                    self.assertEqual(bool(self.doc(self.A).get("attachment")), data == b"taken again")

    def test_the_approval_of_the_removed_draft_moves_to_the_one_that_stays(self):
        """The approval names the removed one in `expenses` and in its text, as [사후 품의 올리기] writes it."""
        for on_a in (False, True):
            for data in (b"a late receipt", b"taken again"):
                with self.subTest(on_a=on_a, data=data):
                    self.setUp()
                    self.warned()
                    fakes.write_record(self.root, "approvals", dict(APPROVAL, id="APR-0099", owner="@jun", expenses=[self.B]),
                                       APPROVAL_BODY + f"\n사후 품의: 이미 결제했다 (`{self.B}`).\n")
                    for i in (self.B, self.A)[:1 + on_a]:
                        self.assertTrue(self.store.update(i, {"approval": "APR-0099"}).ok)
                    reply = self.send_photo(data)
                    self.assertIn("같은 결제라서 지우고", reply)
                    self.assertEqual("품의 `APR-0099`" in reply, not on_a)
                    self.assertIsNone(self.store.read(self.B))
                    self.assertEqual(self.doc(self.A)["approval"], "APR-0099")
                    apr, body = self.store.read("APR-0099")
                    self.assertEqual(apr["expenses"], [self.A])
                    self.assertIn(f"(`{self.A}`)", body)
                    self.assertIn(", ok", self.script("validate.py", "records"))
                    self.assertEqual(fakes.git_status(self.root), "")

    def test_two_different_approvals_keep_both_drafts_and_are_named(self):
        self.warned()
        for i, apr in ((self.A, "APR-0098"), (self.B, "APR-0099")):
            fakes.write_record(self.root, "approvals", dict(APPROVAL, id=apr, owner="@jun"), APPROVAL_BODY)
            self.assertTrue(self.store.update(i, {"approval": apr}).ok)
        reply = self.send_photo()
        self.assertIn("APR-0098", reply)
        self.assertIn("APR-0099", reply)
        self.assertIsNotNone(self.store.read(self.B))

    def test_a_photo_that_cannot_be_read_again_or_is_no_receipt_changes_nothing(self):
        for name, answer in {"no receipt": fakes.not_an_expense(), "failed": l1.L1Error("지금은 읽지 못해요.")}.items():
            with self.subTest(name):
                self.setUp()
                self.warned()
                self.l1.answers["receipt_attach"] = answer
                self.send_photo()
                self.assertIsNotNone(self.store.read(self.B))
                self.assertTrue((self.root / self.doc(self.B)["attachment"]).is_file())
                self.assertFalse(self.doc(self.A).get("attachment"))
                self.assertEqual(self.state.photo_wait(JUN), self.A)

    def test_the_receipt_of_another_payment_is_not_moved(self):
        self.warned(approval_no=None)
        self.assertTrue(self.store.update(self.B, {"card_last4": "1111"}).ok)   # corrected with [고칠게요]
        self.assertIn(f"이미 등록된 영수증이에요 (`{self.B}`)", self.send_photo())
        self.assertIsNotNone(self.store.read(self.B))

    def test_another_payment_is_not_warned_about(self):
        for name, args in {"another amount": {"amount": 12500}, "another card": {"card_last4": "1111"},
                           "four days later": {"date": "2026-12-07"}, "cash": {"text": "현금으로 냈어요", "payment_method": "cash",
                                                                              "from_message": ["payment_method"]},
                           "another number": {"approval_no": "7654321"}}.items():
            with self.subTest(name):
                self.setUp()
                reply, made = self.receipt_after_the_statement(**{"approval_no": None, **args})
                self.assertIsNotNone(made)
                self.assertNotIn("같은 결제일 수 있어요", reply)

    def test_two_equal_coffees_on_one_day_stay_two_payments(self):
        self.receipt_after_the_statement(more="2026.12.03,****-****-****-4821,스타벅스코리아,12000,7654321\n",
                                         approval_no="55555555")
        same = [e for e in self.store.all_of("expense") if e["amount"] == 12000]
        self.assertEqual(sorted(str(e["approval_no"]) for e in same), ["01234567", "55555555", "7654321"])

    def test_a_payment_recorded_with_masked_card_digits_is_not_drafted_from_the_statement(self):
        f, body = expense("EXP-20261205-07", "@jun", "새 가게 본점", "4821", amount=12000, method="personal_card",
                          approval_no="030000002")
        del f["card_last4"]
        fakes.write_record(self.root, "expenses", f, body)
        self.upload(STATEMENT.encode())
        self.assertIsNone(self.store.read("EXP-20261205-01"))
        summary = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("이미 기록된 결제 2건", summary)
        self.assertNotIn("기록하지 못한", summary)

    def test_an_old_double_is_told_in_korean(self):
        """Records from before validate.py compared approvals this way: [맞아요] on one, and a statement for one."""
        for i, no, status in (("EXP-20261110-01", "01234567", "recorded"), ("EXP-20261110-02", "1234567", "needs_info")):
            f, body = expense(i, "@jun", "스타벅스", "4821", amount=12000, category="복리후생비", approval_no=no)
            if status == "needs_info":
                f.update(status=status, created_by="agent", reviewed_by="")
            fakes.write_record(self.root, "expenses", f, body)
        self.actions.send_card("EXP-20261110-02")
        value = next(e["value"] for b in self.cards_to("DU0JUN")[-1]["blocks"] if b["type"] == "actions"
                     for e in b["elements"] if e["action_id"] == cards.EXPENSE_CONFIRM)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_CONFIRM, value, JUN)), "invalid")
        told = json.dumps(self.slack.calls[-1], ensure_ascii=False, default=str)
        self.answer = "@jun"
        self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.11.10,****-4821,스타벅스,12000,1234567\n".encode())
        for text in (told, self.slack.posts_to("D1")[-1]["text"]):
            if "맞춰 봤어요" in text:
                continue
            self.assertIn("`EXP-20261110-01`", text)
            self.assertIn("같은 카드 승인", text)
            self.assertNotIn("duplicate", text)

    def test_foreign_payments_without_a_won_amount_are_told(self):
        self.upload("이용일자,이용카드,가맹점명,이용금액,해외이용금액(US$)\n2026.12.04,****-4821,OPENAI,,20.00\n"
                    "2026.12.05,****-4821,AWS,0,41.10\n".encode())
        text = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("2건은 기록하지 않았어요", text)
        self.assertIn("2행 2026-12-04 OPENAI 빈칸", text)
        self.assertIn("3행 2026-12-05 AWS 0", text)

    def test_the_purpose_sent_with_a_photo_keeps_the_rest_of_the_body(self):
        body = ("# 택시\n\n## 용도\n\n모름\n부분취소된 1,000원을 뺀 금액이에요.\n영수증 없음: 분실\n\n"
                "## 메모\n\n사람이 적은 말\n")
        new = l1.with_purpose(body, "한빛정밀 미팅", receipt=True)
        self.assertEqual(new, "# 택시\n\n## 용도\n\n한빛정밀 미팅\n부분취소된 1,000원을 뺀 금액이에요.\n\n"
                              "## 메모\n\n사람이 적은 말\n")

    def test_the_receipt_of_a_partly_refunded_payment_is_its_receipt(self):
        self.upload(STATEMENT.encode("utf-8"))
        doc, body = self.store.read("EXP-20261206-01")
        body = body.replace("## 용도\n\n", "## 용도\n\n부분취소된 3,000원을 뺀 금액이에요.\n")
        self.assertTrue(self.store.update("EXP-20261206-01", {"amount": 15700}, body=body).ok)
        self.actions.on_click(press(cards.EXPENSE_PHOTO, "EXP-20261206-01", MINJI))
        self.l1.answers["receipt_attach"] = {**ATTACH, "vat": 1700}
        photo = {"type": "message", "subtype": "file_share", "channel": "DU0MINJI", "channel_type": "im",
                 "user": MINJI, "text": "", "ts": "1796609999.000100",
                 "files": [{"id": "F9", "name": "r.jpg", "mimetype": "image/jpeg", "filetype": "jpg",
                            "url_private": "https://files.example/photo"}]}
        self.sec.on_message(self.messenger.incoming(photo))
        doc = self.doc("EXP-20261206-01")
        self.assertEqual((doc["evidence"], doc["amount"]), ("card_slip", 15700))
        self.assertFalse(doc.get("vat"))   # the receipt's is that of the whole payment

    def test_a_photo_that_disagrees_with_the_statement_changes_nothing(self):
        self.upload(STATEMENT.encode("utf-8"))
        self.actions.on_click(press(cards.EXPENSE_PHOTO, "EXP-20261206-01", MINJI))
        self.l1.answers["receipt_attach"] = {**ATTACH, "amount": 17000}
        photo = {"type": "message", "subtype": "file_share", "channel": "DU0MINJI", "channel_type": "im",
                 "user": MINJI, "text": "", "ts": "1796609999.000100",
                 "files": [{"id": "F9", "name": "r.jpg", "mimetype": "image/jpeg", "filetype": "jpg",
                            "url_private": "https://files.example/photo"}]}
        self.sec.on_message(self.messenger.incoming(photo))
        doc = self.doc("EXP-20261206-01")
        self.assertEqual(doc["evidence"], "none")                         # unchanged
        self.assertTrue(doc["attachment"])                                # the photo itself is attached
        self.assertIn("카드 내역과 달라서", self.slack.posts_to("DU0MINJI")[-1]["text"])
        self.assertEqual(fakes.git_status(self.root), "")

    # ------------------------------------------------------------------ whose card it is

    def change_owner(self, doc_id, new, user=MINJI):
        """`<id> 쓴 사람을 <new>로 바꿔 줘` in a DM: the agent's update, then the cards."""
        ctx = RunContext(flow="ask", requester=self.people.handle_for(user), requester_user=user, channel="D" + user,
                         thread=None, today=self.sec.config().today(), private=True)
        r = self.sec.toolbox(ctx).update_record({"id": doc_id, "fields": {"owner": new}})
        self.assertNotIn("is_error", r)
        return self.sec._send_cards(ctx)

    def edits_to(self, channel):
        return [c for c in self.slack.named("chat_update") if c["channel"] == channel]

    def test_a_changed_spender_gets_the_card_and_the_old_one_loses_its_buttons(self):
        self.upload(STATEMENT.encode())
        self.assertEqual(len(self.cards_to("DU0MINJI")), 1)
        self.assertEqual(self.change_owner("EXP-20261203-01", "@minji"), [])
        self.assertEqual(self.buttons(self.cards_to("DU0MINJI")[-1])[-2:], [cards.EXPENSE_PHOTO, cards.EXPENSE_NO_RECEIPT])
        (old,) = self.edits_to("DU0JUN")
        self.assertEqual(self.buttons(old), [])
        self.assertIn("쓴 사람이 @minji(으)로 바뀌었어요", json.dumps(old["blocks"], ensure_ascii=False))
        # changed again, to someone and back in one run: nothing moved
        ctx = SimpleNamespace(created=[], updated=["EXP-20261203-01"], handed={"EXP-20261203-01": "@minji"})
        self.sec._send_cards(ctx)
        self.assertEqual(len(self.cards_to("DU0MINJI")), 2)

    def test_an_expense_of_someone_who_left_reaches_its_new_spender(self):
        self.upload(STATEMENT.encode())
        fakes.set_status(self.root, "@jun", "퇴사 2020-01-01")
        self.assertEqual(self.change_owner("EXP-20261203-01", "@minji"), [])
        self.assertEqual(self.edits_to("DU0JUN"), [])          # what changed is not for them
        self.assertIn("EXP-20261203-01", json.dumps(self.cards_to("DU0MINJI")[-1]["blocks"]))
        self.assertIn(cards.EXPENSE_PHOTO, self.buttons(self.cards_to("DU0MINJI")[-1]))

    def test_a_receipt_of_a_payment_drafted_for_someone_else_says_whose_and_what_to_do(self):
        self.upload(STATEMENT.encode())
        self.l1.answers["receipt"] = {**ATTACH, "date": "2026-12-03", "amount": 54000, "merchant": "정담한식",
                                      "card_last4": "4821", "approval_no": "30000001"}
        reply = self.send_photo(user=MINJI)
        self.assertIn("@jun의 지출", reply)
        self.assertIn("`EXP-20261203-01 쓴 사람을 @minji로 바꿔 줘`", reply)
        self.change_owner("EXP-20261203-01", "@minji")
        reply = self.send_photo(user=MINJI, data=b"again", ts="1796620001.000100")
        self.assertNotIn("바꿔 줘", reply)
        self.assertIn("[사진 보낼게요]", reply)

    # ------------------------------------------------------------------ the approval of a purchase

    def approved(self):
        fakes.write_record(self.root, "approvals", {**APPROVAL, "owner": "@jun", "status": "approved",
                                                    "approved_amount": 640000, "decided_by": "@minji",
                                                    "decided_at": "2026-12-01 10:00", "reviewed_by": "@minji"}, APPROVAL_BODY)
        self.answer = "@jun"
        self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.05,****-4821,하늘전자,640000,41000001\n".encode())
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_PHOTO, "EXP-20261205-01", JUN)), "ok")

    def read_as(self, **answer):
        self.l1.answers["receipt_attach"] = self.l1.answers["receipt"] = fakes.expense_answer(**{
            "title": "모니터", "date": "2026-12-05", "amount": 640000, "merchant": "하늘전자", "card_last4": "4821",
            "approval_no": "41000001", "category": "소모품비", "purpose": "모니터", **answer})

    def test_the_photo_of_an_approved_purchase_is_linked_to_its_approval(self):
        self.approved()
        self.read_as(approval="APR-0001")
        self.send_photo()
        self.assertEqual(self.doc("EXP-20261205-01")["approval"], "APR-0001")
        self.assertIn("APR-0001", self.l1.runs[-1][1])       # the same candidates as for a receipt sent directly

    def test_an_approval_that_is_not_theirs_is_not_linked_and_one_already_set_stays(self):
        self.approved()
        self.read_as(approval="APR-0099")
        self.assertIn("`APR-0099`은(는) @jun의 승인된 품의가 아니라서", self.send_photo())
        self.assertFalse(self.doc("EXP-20261205-01").get("approval"))
        self.setUp()
        self.approved()
        self.assertTrue(self.store.update("EXP-20261205-01", {"approval": "APR-0001"}).ok)
        self.read_as(approval="APR-0099")
        self.assertNotIn("APR-0099", self.send_photo())
        self.assertEqual(self.doc("EXP-20261205-01")["approval"], "APR-0001")

    # ------------------------------------------------------------------ the photo of another payment

    def waits(self, more=""):
        self.answer = "@jun"
        self.upload(("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.01,****-4821,이마트,63200,11110001\n" + more).encode())
        self.first = next(e["id"] for e in self.store.all_of("expense") if e["amount"] == 63200)
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_PHOTO, self.first, JUN)), "ok")

    COUPANG = {"title": "쿠팡", "date": "2026-12-05", "amount": 34900, "merchant": "쿠팡", "approval_no": "22220002"}

    def test_the_photo_of_another_payment_becomes_its_own_expense(self):
        for name, args in {"another day": {"merchant": "이마트"}, "another shop": {"date": "2026-12-01"}}.items():
            with self.subTest(name):
                self.setUp()
                self.waits()
                self.read_as(**{**self.COUPANG, **args})
                reply = self.send_photo()
                self.assertIn(f"`{self.first}`(이마트 63,200원, 2026-12-01)와(과) 승인번호가 달라 다른 결제", reply)
                (made,) = [e for e in self.store.all_of("expense") if e["amount"] == 34900]
                self.assertTrue(made["attachment"])
                self.assertFalse(self.doc(self.first).get("attachment"))
                self.assertEqual(self.state.photo_wait(JUN), self.first)
                self.assertEqual(fakes.git_status(self.root), "")
                self.read_as(date="2026-12-01", amount=63200, merchant="이마트", approval_no="11110001")
                self.send_photo(b"the right one", ts="1796620001.000100")
                self.assertTrue(self.doc(self.first)["attachment"])

    def test_the_photo_of_another_waiting_payment_goes_there(self):
        for name, (day, amount) in {"another day": ("05", 34900), "same day": ("01", 34900),
                                    "same day and amount": ("01", 63200)}.items():
            with self.subTest(name):
                self.setUp()
                self.waits(f"2026.12.{day},****-4821,쿠팡,{amount},22220002\n")
                (right,) = [e["id"] for e in self.store.all_of("expense") if e.get("approval_no") == "22220002"]
                self.first = next(e["id"] for e in self.store.all_of("expense") if e.get("approval_no") == "11110001")
                self.read_as(**{**self.COUPANG, "date": f"2026-12-{day}", "amount": amount})
                reply = self.send_photo()
                self.assertIn(f"승인번호가 같은 `{right}`에 붙일게요", reply)
                self.assertEqual((self.doc(right)["evidence"], bool(self.doc(right)["attachment"])), ("card_slip", True))
                self.assertFalse(self.doc(self.first).get("attachment"))
                self.assertEqual(self.state.photo_wait(JUN), self.first)
                self.assertEqual([r[0] for r in self.l1.runs], ["receipt_attach"])

    def test_a_newer_press_is_not_undone_by_a_photo_still_being_read(self):
        self.waits("2026.12.05,****-4821,교보문고,9900,33330003\n")
        (newer,) = [e["id"] for e in self.store.all_of("expense") if e["amount"] == 9900]
        for name, answer in {"another payment": fakes.expense_answer(**self.COUPANG),
                             "no receipt": fakes.not_an_expense("고양이 사진이에요.")}.items():
            with self.subTest(name):
                self.actions.on_click(press(cards.EXPENSE_PHOTO, self.first, JUN))

                def read(prompt, ctx, answer=answer):
                    self.assertEqual(self.actions.on_click(press(cards.EXPENSE_PHOTO, newer, JUN)), "ok")
                    return answer
                self.l1.answers["receipt_attach"] = read
                self.l1.answers["receipt"] = answer
                reply = self.send_photo(name.encode(), ts=f"17966{len(name):05d}.000100")
                self.assertNotIn("계속 기다려요", reply)
                self.assertEqual(self.state.photo_wait(JUN), newer)

    def test_a_wrong_and_the_right_photo_in_one_message(self):
        for no in ("11110001", None):
            with self.subTest(no):
                self.setUp()
                self.waits()
                right = fakes.expense_answer(date="2026-12-01", amount=63200, merchant="이마트", approval_no=no)
                answers = [fakes.expense_answer(**self.COUPANG), right]
                self.l1.answers["receipt_attach"] = lambda prompt, ctx, answers=answers: answers.pop(0)
                self.l1.answers["receipt"] = fakes.expense_answer(**self.COUPANG)
                files = []
                for n in "12":
                    url = f"https://files.example/two-{n}"
                    self.files[url] = b"photo " + n.encode()
                    files.append({"id": n, "name": f"{n}.jpg", "mimetype": "image/jpeg", "filetype": "jpg", "url_private": url})
                before = len(self.store.all_of("expense"))
                self.sec.on_message(self.messenger.incoming(
                    {"type": "message", "subtype": "file_share", "channel": "DU0JUN", "channel_type": "im", "user": JUN,
                     "text": "", "ts": "1796620000.000100", "files": files}))
                self.assertTrue(self.doc(self.first)["attachment"])
                self.assertEqual(len(self.store.all_of("expense")), before + 1)
                self.assertIsNone(self.state.photo_wait(JUN))

    def test_a_photo_that_may_be_its_receipt_is_attached_as_before(self):
        same = {"date": "2026-12-01", "amount": 63200, "merchant": "이마트", "approval_no": "11110001"}
        for name, args in {
                "amount misread": {"amount": 63000}, "date misread": {"date": "2025-12-01"},
                "approval misread": {"approval_no": "77777777"},
                "part of it, posted later": {"amount": 30000, "date": "2026-11-30", "approval_no": None},
                "order at a shop paid by another name": {"amount": 70000, "date": "2026-11-29", "approval_no": None,
                                                         "merchant": "오피스디포"},
                "points used, a payment agency on the statement": {"amount": 65200, "date": "2026-11-20", "approval_no": None,
                                                                    "merchant": "오피스디포"},
                "deposit at the same shop": {"amount": 200000, "date": "2026-12-20", "approval_no": None,
                                             "merchant": "이마트 성수점"},
                "approval and amount misread": {"approval_no": "77777777", "amount": 6320},
                "both misread, same approval": {"amount": 6320, "date": "2026-01-12"},
                "foreign": {"amount": None, "currency": "USD", "date": "2026-11-20", "merchant": "AWS",
                            "approval_no": "99"}}.items():
            with self.subTest(name):
                self.setUp()
                self.waits()
                before = len(self.store.all_of("expense"))
                self.read_as(**{**same, **args})
                reply = self.send_photo()
                self.assertNotIn("다른 결제로 보고", reply)
                self.assertTrue(self.doc(self.first)["attachment"])
                self.assertEqual(len(self.store.all_of("expense")), before)
                self.assertIsNone(self.state.photo_wait(JUN))

    def test_refusals(self):
        full = STATEMENT.replace("****-****-****-4821", "1234-5678-9012-4821")
        self.upload(full.encode("utf-8"))
        self.assertIn("card number is not masked", self.slack.posts_to("D1")[-1]["text"])
        self.assertFalse(list((self.root / "cards").glob("*.csv")))       # not kept, not committed
        self.upload(b"x", name="card.xlsx", ts="2.2")
        self.assertIn("다른 이름으로 저장 > CSV", self.slack.posts_to("D1")[-1]["text"])
        self.assertEqual(fakes.git_status(self.root), "")
        self.assertEqual(self.agent.runs, [])

    def test_the_question_waits_for_the_uploaders_next_message(self):
        self.sec.chase.ask = self.sec.chase._ask
        worker = threading.Thread(target=self.upload, args=(STATEMENT.encode("utf-8"),))
        worker.start()
        fakes.wait_until(lambda: self.questions.waiting("D1", None, SEO) and self.slack.posts_to("D1")
                         and "카드 내역에서 누가 썼는지" in self.slack.posts_to("D1")[-1]["text"], 60)
        self.assertIn("<@U0SEO> 카드 내역에서 누가 썼는지", self.slack.posts_to("D1")[-1]["text"])
        reply = {"type": "message", "channel": "D1", "channel_type": "im", "user": SEO, "text": "1111 <@U0MINJI>",
                 "ts": "1796605300.000100"}
        self.assertEqual(self.sec.on_message(self.messenger.incoming(reply)), "answer")
        worker.join(60)
        self.assertEqual(self.doc("EXP-20261206-01")["owner"], "@minji")

    def test_card_line_shows_company_rules_and_its_time(self):
        with open(self.root / "aljal.toml", "a", encoding="utf-8") as f:
            f.write("\n[expense_rules]\nweekend = true\nlate_night = [22, 6]\n")
        timed = STATEMENT.replace("이용일자,", "이용일시,").replace("2026.12.05,", "2026.12.05 23:40,")
        self.upload(timed.encode("utf-8"))
        self.assertEqual(self.doc("EXP-20261205-01")["time"], "23:40")
        text = self.cards_to("DU0JUN")[1]["blocks"][0]["text"]["text"]
        self.assertIn("회사 규칙 확인: 주말(토) 사용, 심야(23:40) 사용", text)
        self.assertNotIn("회사 규칙", self.cards_to("DU0JUN")[0]["blocks"][0]["text"]["text"])   # a Thursday lunch

    def test_what_could_not_be_read_or_paired_is_told(self):
        self.upload(("이용일자,이용카드,가맹점명,이용금액,승인번호,통화\n"
                     "2026.12.05,****4821,OPENAI,20.00,31000001,USD\n12/05,****4821,카페,5000,31000002,KRW\n"
                     "2026.12.05,****4821,하늘전자,90000,31000003,KRW\n"
                     "2026.12.06,****4821,하늘전자,-90000,31000009,KRW\n").encode())
        self.assertEqual([d["merchant"] for d in self.store.all_of("expense") if d["status"] == "needs_info"],
                         ["하늘전자"])
        text = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("읽지 못한 2건", text)
        self.assertIn("2행 2026-12-05 OPENAI 20.00 (통화 칸: USD)", text)
        self.assertIn("3행 12/05 카페 5000", text)
        self.assertIn("어느 결제의 취소인지 확실하지 않은 1건", text)
        self.assertIn("5행 2026-12-06 하늘전자 90,000원 ↔ 4행", text)
        self.assertNotIn("취소된 승인", text)

    def test_an_expense_paid_and_cancelled_in_the_same_statement_is_told(self):
        rows = ("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.02,****1111,택시,8000,{no}\n"
                "2026.12.03,****1111,택시,-8000,{no}\n")
        self.upload(rows.format(no="30000005").encode())
        self.assertIn("결제가 취소됐는데 지출로 남아 있는 1건 (사람이 확인해 주세요): `EXP-20261202-01`", self.slack.posts_to("D1")[-1]["text"])
        self.assertTrue(self.store.update("EXP-20261202-01", {"approval_no": None}).ok)
        self.upload(rows.format(no="77").encode(), ts="1796605300.000100")
        text = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("취소된 결제일 수 있는 지출 1건 (사람이 확인해 주세요): `EXP-20261202-01` (2행)", text)
        self.assertNotIn("지출로 남아 있는", text)

    def test_a_partial_refund_of_a_recorded_expense_is_told_with_both_amounts(self):
        self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.02,****1111,택시,8000,30000005\n"
                    "2026.12.03,****1111,택시,-3000,30000005\n".encode())
        self.assertIn("결제가 일부 취소돼 금액을 고쳐야 하는 지출 1건 (사람이 확인해 주세요): `EXP-20261202-01` 8,000원 → 5,000원",
                      self.slack.posts_to("D1")[-1]["text"])

    def test_a_partly_cancelled_payment_is_told(self):
        self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호,승인상태,취소금액\n"
                    '2026.12.05,****4821,하늘전자,"900,000",31000001,부분취소,"100,000"\n'.encode())
        text = self.slack.posts_to("D1")[-1]["text"]
        self.assertIn("2행 2026-12-05 하늘전자 900,000원 (부분취소, 남은 금액 확인 필요)", text)
        self.assertNotIn("취소된 승인", text)

    def test_a_large_card_payment_offers_the_late_approval(self):
        self.upload("이용일자,이용카드,가맹점명,이용금액,승인번호\n2026.12.05,****4821,새가게,900000,31\n".encode())
        post = self.cards_to("DU0JUN")[0]
        self.assertEqual(self.buttons(post)[-1], cards.EXPENSE_LATE_APPROVAL)
        self.assertIn("연결된 품의가 없어요", str(post["blocks"]))
        self.assertEqual(self.actions.on_click(press(cards.EXPENSE_LATE_APPROVAL, "EXP-20261205-01", JUN)), "ok")
        self.assertEqual(self.store.read("APR-0001")[0]["status"], "requested")
        self.assertNotIn(cards.EXPENSE_LATE_APPROVAL, self.buttons(self.slack.named("chat_update")[-1]))

    def test_unanswered_question_leaves_the_unknown_cards(self):
        self.answer = None
        self.upload(STATEMENT.encode("utf-8"))
        self.assertIsNone(self.store.read("EXP-20261206-01"))
        self.assertIn("쓴 사람을 몰라 남긴 결제 2건 (카드 1111, 9999)", self.slack.posts_to("D1")[-1]["text"])


class HelperTests(unittest.TestCase):
    def test_parse_owners(self):
        ok = lambda h: h in ("@jun", "@minji")
        self.assertEqual(expense_chase.parse_owners("1111 @minji, 9999 @kim", ["1111", "9999"], ok), {"1111": "@minji"})
        self.assertEqual(expense_chase.parse_owners("@jun 이에요.", ["4821"], ok), {"4821": "@jun"})
        self.assertEqual(expense_chase.parse_owners("@jun @minji", ["4821"], ok), {})
        self.assertEqual(expense_chase.parse_owners("모름", ["4821"], ok), {})
        self.assertEqual(expense_chase.parse_owners("1111 @minji, 9999는 모름", ["9999"], ok), {})   # names another card
        self.assertEqual(expense_chase.parse_owners(None, ["4821"], ok), {})

    def test_parse_owners_takes_me_only_as_the_whole_answer(self):
        def parse(answer, cards=("4821",)):
            return expense_chase.parse_owners(answer, list(cards), lambda h: h in ("@jun", "@minji"), "@jun")
        for me in ("저", "저요", "저요!", "저예요.", "저에요", "나", "나야", "제가", "제가요", "제가 썼어요", "내가 썼어", "접니다",
                   "저입니다", "본인", "본인이요", "다 저예요", "전부 제가 썼습니다", " 저요 ㅎㅎ"):
            self.assertEqual(parse(me), {"4821": "@jun"}, me)
        self.assertEqual(parse("다 저예요", ("4821", "1111")), {"4821": "@jun", "1111": "@jun"})
        for other in ("저 아니에요", "저는 몰라요", "저도 모름", "제가 안 썼어요", "나중에요", "저희 팀이요", "저요?", "저랑 @minji @jun",
                      "4821 저요", "모름"):
            self.assertEqual(parse(other), {}, other)
        self.assertEqual(parse("@minji"), {"4821": "@minji"})

    def test_with_reason_replaces_an_earlier_one(self):
        body = "\n# t\n\n## 용도\n\n점심\n영수증 없음: 처음\n\n## 메모\n\nx\n"
        out = expense_chase.with_reason(body, "분실")
        self.assertIn("## 용도\n\n점심\n영수증 없음: 분실\n\n## 메모", out)
        self.assertNotIn("처음", out)
        self.assertIn("## 용도\n\n영수증 없음: 분실\n", expense_chase.with_reason("# t\n", "분실"))

    def test_missing(self):
        doc = {"category": "회의비"}
        self.assertEqual(expense_chase.missing(doc, "## 용도\n\n주간 회의\n"), [])
        self.assertEqual(expense_chase.missing(doc, f"## 용도\n\n{expense_chase.PURPOSE_UNKNOWN}\n"), ["용도"])
        self.assertEqual(expense_chase.missing({}, "## 용도\n\n영수증 없음: 분실\n"), ["계정", "용도"])


class DiscordChaseTests(unittest.TestCase):
    def setUp(self):
        from bot import discord_adapter
        import concurrent.futures
        self.root = fakes.real_repo()
        seed(self.root)
        self.store = RecordStore(self.root)
        self.people = People(self.root, platform="discord")
        config = lambda: load_app_config(self.root)
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.addCleanup(pool.shutdown, wait=False)
        self.client = fd.FakeClient()
        self.messenger = discord_adapter.DiscordMessenger(self.client, lib=fd.LIB, pool=pool,
                                                          fetch=lambda url: STATEMENT.encode("cp949"), timeout=10)
        self.messenger.bind(self.loop.loop, "700000000000000001")
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state-discord.db"),
                               config, clock=fakes.fixed_clock(hour=14, minute=30))
        self.actions.background = lambda job: job()
        self.messenger.confirm_for = self.actions.confirm_for
        questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, config, questions, fix_behaviour)
        self.sec = Secretary(Settings("", "", self.root, messenger="discord"), self.store, self.people,
                             self.messenger, self.agent, self.actions, questions, config)
        self.sec.chase.ask = lambda route, q: "1111 @minji"

    def test_csv_dm_cards_and_the_reason_form(self):
        msg = fd.message(D_JUN, "", attachments=[fd.attachment("card.csv", "text/csv; charset=utf-8")])
        self.assertEqual(self.sec.on_message(self.messenger.incoming(msg)), "card_statement")
        posts = [p for p in self.client.posts_to(fd.dm_of(D_JUN)) if p.view]
        self.assertEqual([b.custom_id for b in posts[1].view.children],
                         ["aljal:expense_photo:EXP-20261205-01", "aljal:expense_no_receipt:EXP-20261205-01"])
        channel, message = self.actions.state.card("EXP-20261205-01")
        opened = fd.FakeInteraction("aljal:expense_no_receipt:EXP-20261205-01", D_JUN, channel, message)
        self.loop.run(self.messenger.on_interaction(opened, self.actions))
        modal = opened.named("send_modal")[0]["modal"]           # a form: answered with the modal, not deferred
        self.assertEqual(modal.custom_id, f"aljal-form:no_receipt_reason:EXP-20261205-01:{channel}:{message}")
        self.assertLessEqual(len(modal.custom_id), 100)
        done = fd.modal_submit(modal.custom_id, D_JUN, channel, "분실했어요. 거래처 미팅 커피", message)
        self.loop.run(self.messenger.on_interaction(done, self.actions))
        self.assertIn("영수증 없음: 분실했어요", self.store.read("EXP-20261205-01")[1])
        self.assertEqual(self.agent.runs[-1][0], "receipt_fix")


if __name__ == "__main__":
    unittest.main()
