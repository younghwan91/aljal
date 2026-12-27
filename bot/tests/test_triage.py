"""Meeting triage: action items without owner or deadline become a button card for the uploader.

Unit tests for the helpers, the agent's list_open_items tool, then the whole path on Slack
(Secretary -> card -> clicks -> TASK) and on Discord (custom ids, the typed-deadline form), and
once against the real validator.
"""
import datetime as dt
import json
import threading
import unittest

from bot import cards, triage
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import Settings, load_app_config
from bot.main import Secretary
from bot.people import People
from bot.slack_adapter import SlackMessenger, blocks, click
from bot.store import RecordStore, State
from bot.tests import fake_discord as fd
from bot.tests import fakes
from bot.tests.fakes import D_MINJI, D_SEO
from bot.tests.test_actions import Ack, press, submit
from bot.tests.test_discord import DiscordBase
from bot.tests.test_main import FakeAgent, dm_photo

MEETING = {"type": "meeting", "id": "MTG-20261207-01", "title": "주간 회의", "date": "2026-12-07", "owner": "@minji",
           "status": "draft", "created_by": "agent", "reviewed_by": "", "attendees": ["@minji", "@jun", "@seoyeon"],
           "decisions": [], "tasks": []}
MEETING_BODY = ("# 주간 회의\n\n## 목적\n\n이번 주 일 나누기\n\n## 안건\n\n1. 가격\n\n## 논의\n\n### 가격\n\n"
                "- 경쟁사 가격 조사 (기한 미정, @jun 자원)\n- 고객 인터뷰 대상 정리 (담당 미정)\n"
                "- 사무실 이전 알아보기 (담당 미정, 기한 미정)\n\n## 결정사항\n\n- 없음\n\n## 액션아이템\n\n- 없음\n")
ITEMS = [
    {"title": "경쟁사 가격 조사하기", "owner": "@jun", "quote": "그건 제가 알아볼게요"},
    {"title": "고객 인터뷰 대상 정리하기", "due": "2026-12-18", "due_text": "다음 주까지"},
    {"title": "사무실 이전 알아보기"},
]
TUESDAY = dt.date(2026, 12, 8)
MINJI, JUN, SEO = "U0MINJI", "U0JUN", "U0SEO"


def text_of(result: dict) -> str:
    return result["content"][0]["text"]


class OutsideTests(unittest.TestCase):
    def test_a_task_picked_from_a_meeting_made_from_a_transcript_keeps_its_line(self):
        for line in ("", cards.OUTSIDE_LINE):
            with self.subTest(line):
                root = fakes.make_repo()
                fakes.write_record(root, "meetings", MEETING, MEETING_BODY.replace("## 목적", f"{line}\n\n## 목적", 1))
                store, people = RecordStore(root), People(root)
                actions = Actions(store, people, SlackMessenger(fakes.FakeSlack()), State(root / ".aljal/state.db"),
                                  lambda: load_app_config(root))
                items = actions.triage.book.save(MEETING["id"], "@minji", [{"title": "가격 조사하기"}])
                due = (dt.date.today() + dt.timedelta(days=5)).isoformat()
                for action, choice in ((cards.TRIAGE_OWNER, "@jun"), (cards.TRIAGE_DUE, due)):
                    self.assertEqual(actions.triage.apply(items[0], action, choice, "@minji", "", ""), ("ok", []))
                self.assertEqual(cards.outside(store.read("TASK-0001")[1]), bool(line))
                self.assertEqual(cards.outside(store.read(MEETING["id"])[1]), bool(line))


class HelperTests(unittest.TestCase):
    def test_friday_buttons(self):
        self.assertEqual(triage.fridays(dt.date(2026, 12, 7)),
                         [("이번 주 금 (12/11)", dt.date(2026, 12, 11)), ("다음 주 금 (12/18)", dt.date(2026, 12, 18))])
        self.assertEqual(triage.fridays(dt.date(2026, 12, 11))[0][1], dt.date(2026, 12, 11))   # Friday itself
        self.assertEqual(triage.fridays(dt.date(2026, 12, 13)),                                # Sunday
                         [("다음 주 금 (12/18)", dt.date(2026, 12, 18)), ("다다음 주 금 (12/25)", dt.date(2026, 12, 25))])

    def test_action_item_copy(self):
        line = "- [ ] 경쟁사 가격 조사하기 (@jun, ~2026-12-11)"
        out = triage.add_action_item(MEETING_BODY, line)
        self.assertTrue(out.endswith("## 액션아이템\n\n" + line + "\n"))
        self.assertNotIn("## 액션아이템\n\n- 없음", out)
        self.assertIn("## 결정사항\n\n- 없음\n", out)                      # other sections untouched
        two = triage.add_action_item(out, "- [ ] 둘째 (@seoyeon, ~2026-12-18)")
        self.assertIn(line + "\n- [ ] 둘째 (@seoyeon, ~2026-12-18)\n", two)
        middle = MEETING_BODY.replace("## 액션아이템\n\n- 없음\n", "## 액션아이템\n\n- [ ] a (@jun, ~2026-12-11)\n\n## 메모\n\nx\n")
        self.assertIn("- [ ] a (@jun, ~2026-12-11)\n" + line + "\n\n## 메모\n", triage.add_action_item(middle, line))
        self.assertTrue(triage.add_action_item("# t\n\n## 논의\n\n- x\n", line).endswith(f"## 액션아이템\n\n{line}\n"))

    def test_button_values(self):
        self.assertEqual(triage.parse_value("MTG-20261207-01|2|@jun"), ("MTG-20261207-01", 2, "@jun"))
        self.assertEqual(triage.parse_value("MTG-20261207-01|2"), ("MTG-20261207-01", 2, ""))
        self.assertIsNone(triage.parse_value("MTG-20261207-01"))
        self.assertIsNone(triage.parse_value("MTG-20261207-01|x|@jun"))


class OpenItemsToolTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        ctx = RunContext(flow="transcript", requester="@seoyeon", requester_user=SEO, channel="D1", thread=None,
                         today=TUESDAY)
        self.tb = Toolbox(self.store, People(self.root), load_app_config(self.root), ctx, PendingQuestions())
        r = self.tb.create_record({"type": "meeting", "title": "주간 회의", "owner": "@minji", "date": "2026-12-07",
                                   "fields": {"attendees": ["@minji", "@jun"]}, "body": MEETING_BODY})
        self.assertNotIn("is_error", r, text_of(r))

    def test_items_are_noted_for_the_card(self):
        r = self.tb.list_open_items({"meeting": "MTG-20261207-01", "items": ITEMS})
        self.assertNotIn("is_error", r, text_of(r))
        self.assertIn("@seoyeon one card", text_of(r))
        noted = self.tb.ctx.open_items["MTG-20261207-01"]
        self.assertEqual([(i["title"], i["volunteer"], i["owner"], i["due"]) for i in noted],
                         [("경쟁사 가격 조사하기", "@jun", "@jun", ""), ("고객 인터뷰 대상 정리하기", "", "", "2026-12-18"),
                          ("사무실 이전 알아보기", "", "", "")])

    def test_refusals(self):
        bad = {
            "not a record you made in this run": {"meeting": "MTG-20261201-01", "items": ITEMS},
            "INV-PEOPLE": {"meeting": "MTG-20261207-01", "items": [{"title": "x", "owner": "@nobody"}]},
            "create a task": {"meeting": "MTG-20261207-01", "items": [{"title": "x", "owner": "@jun",
                                                                      "due": "2026-12-11"}]},
            "YYYY-MM-DD": {"meeting": "MTG-20261207-01", "items": [{"title": "x", "due": "금요일"}]},
            "title is required": {"meeting": "MTG-20261207-01", "items": [{"owner": "@jun"}]},
            "at most 10": {"meeting": "MTG-20261207-01", "items": [{"title": f"x{i}"} for i in range(11)]},
            "must be a list": {"meeting": "MTG-20261207-01", "items": "x"},
        }
        for words, args in bad.items():
            with self.subTest(words=words):
                r = self.tb.list_open_items(args)
                self.assertTrue(r.get("is_error"))
                self.assertIn(words, text_of(r))
        self.assertEqual(self.tb.ctx.open_items, {})

    def test_external_meetings_have_no_open_items(self):
        r = self.tb.create_record({"type": "external-meeting", "title": "한빛정밀 · 도입", "owner": "@minji",
                                   "date": "2026-12-07", "fields": {"company": "한빛정밀", "attendees": ["@minji"]},
                                   "body": "## 목적\n\n도입"})
        self.assertNotIn("is_error", r, text_of(r))
        r = self.tb.list_open_items({"meeting": "EXT-20261207-01", "items": ITEMS})
        self.assertIn("external meeting", text_of(r))


class SlackTriageTests(unittest.TestCase):
    """Upload -> agent -> card for the uploader -> clicks -> TASKs linked to the meeting."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.people = People(self.root)
        self.slack = fakes.FakeSlack()
        config = lambda: load_app_config(self.root)
        self.messenger = SlackMessenger(self.slack, "UBOT", fetch=lambda url: "민지: 시작할게요".encode("utf-8"))
        self.actions = Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config,
                               clock=fakes.fixed_clock(day=8, hour=9))
        questions = PendingQuestions()

        def minutes(tb):
            tb.create_record({"type": "meeting", "title": "주간 회의", "owner": "@minji", "date": "2026-12-07",
                              "fields": {"attendees": ["@minji", "@jun", "@seoyeon"]}, "body": MEETING_BODY})
            tb.list_open_items({"meeting": "MTG-20261207-01", "items": ITEMS})
        self.agent = FakeAgent(self.store, self.people, config, questions, minutes)
        sec = Secretary(Settings("x", "y", self.root), self.store, self.people, self.messenger, self.agent,
                        self.actions, questions, config)
        upload = dm_photo(user=SEO)
        upload["files"] = [{"id": "F8", "name": "weekly.vtt", "mimetype": "text/vtt", "filetype": "vtt",
                            "url_private": "https://files.example/F8"}]
        self.assertEqual(sec.on_message(self.messenger.incoming(upload)), "transcript")

    def card(self) -> dict:
        """The triage card as last drawn (first post, then its updates)."""
        updates = self.slack.named("chat_update")
        return updates[-1] if updates else self.slack.posts_to("DU0SEO")[0]

    def buttons(self) -> list[dict]:
        acts = [b for b in self.card()["blocks"] if b["type"] == "actions"]
        return acts[0]["elements"] if acts else []

    def card_text(self) -> str:
        return self.card()["blocks"][0]["text"]["text"]

    def click(self, action_id, value, user=SEO):
        return self.actions.on_click(press(action_id, value, user, channel="DU0SEO", ts="1001.000100"))

    def test_card_goes_to_the_uploader_with_one_item_at_a_time(self):
        posts = self.slack.posts_to("DU0SEO")
        self.assertEqual(len(posts), 1)
        self.assertIn("MTG-20261207-01", posts[0]["text"])
        self.assertIn("transcript 끝", self.slack.posts_to("D1")[-1]["text"])     # the agent's reply came first
        text = self.card_text()
        self.assertIn("*1. 경쟁사 가격 조사하기* ← 지금 정할 일", text)
        self.assertIn("담당: @jun (자원)   기한: 고르기 전", text)
        self.assertIn("> 그건 제가 알아볼게요", text)
        self.assertIn("\n3. 사무실 이전 알아보기", text)
        els = self.buttons()
        self.assertEqual([e["text"]["text"] for e in els],
                         ["@minji", "@jun", "@seoyeon", "@hana", "이번 주 금 (12/11)", "다음 주 금 (12/18)",
                          "직접 입력", "버림"])
        self.assertEqual([e.get("style") for e in els[:4]], [None, "primary", None, None])   # the volunteer
        ids = [e["action_id"] for e in els]
        self.assertEqual(len(ids), len(set(ids)))                     # Slack refuses repeated action_ids
        self.assertEqual(ids[:2], ["triage_owner", "triage_owner.1"])
        self.assertEqual(els[1]["value"], "MTG-20261207-01|1|@jun")
        self.assertEqual(els[4]["value"], "MTG-20261207-01|1|2026-12-11")
        self.assertEqual(click({"actions": [{"action_id": "triage_owner.3", "value": "v"}], "user": {"id": SEO},
                                "channel": {"id": "D"}, "message": {"ts": "1"}}).action_id, "triage_owner")
        self.assertEqual(fakes.git_status(self.root), "")

    def test_only_the_uploader_or_the_meeting_owner(self):
        before = fakes.git_log(self.root)
        self.assertEqual(self.click(cards.TRIAGE_DUE, "MTG-20261207-01|1|2026-12-11", JUN), "denied")
        self.assertEqual(self.click(cards.TRIAGE_DROP, "MTG-20261207-01|3", "U0STRANGER"), "denied")
        refusal = self.slack.named("chat_postEphemeral")[0]["text"]
        self.assertIn("@seoyeon 또는 @minji만", refusal)
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertEqual(self.slack.named("chat_update"), [])
        self.assertEqual(self.actions.triage.find("MTG-20261207-01|1").state, "open")
        # the meeting owner may finish it too
        self.assertEqual(self.click(cards.TRIAGE_DROP, "MTG-20261207-01|3", MINJI), "ok")

    def test_two_items_picked_at_once_both_link_to_the_meeting(self):
        clicks = [(cards.TRIAGE_DUE, "MTG-20261207-01|1|2026-12-11"), (cards.TRIAGE_OWNER, "MTG-20261207-01|2|@hana")]
        threads = [threading.Thread(target=self.click, args=c) for c in clicks]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(self.store.read("MTG-20261207-01")[0]["tasks"]), ["TASK-0001", "TASK-0002"])

    def test_a_stop_before_the_meeting_link_does_not_make_the_task_twice(self):
        write, calls = self.store.write, []

        def stops(changes, message):
            calls.append(message)
            if len(calls) == 2:            # the task is committed, the meeting does not name it yet
                raise SystemExit("killed")
            return write(changes, message)
        self.store.write = stops
        with self.assertRaises(SystemExit):
            self.click(cards.TRIAGE_DUE, "MTG-20261207-01|1|2026-12-11")
        self.store.write = write
        self.assertEqual([t["id"] for t in self.store.all_of("task")], ["TASK-0001"])
        self.assertEqual(self.click(cards.TRIAGE_DUE, "MTG-20261207-01|1|2026-12-11"), "ok")
        self.assertEqual([t["id"] for t in self.store.all_of("task")], ["TASK-0001"])
        self.assertEqual(self.store.read("MTG-20261207-01")[0]["tasks"], ["TASK-0001"])
        self.assertEqual(len(self.slack.posts_to("DU0JUN")), 1)

    def test_owner_and_deadline_make_a_linked_task(self):
        # item 1: the volunteer is preselected, so a deadline completes it
        self.assertEqual(self.click(cards.TRIAGE_DUE, "MTG-20261207-01|1|2026-12-11"), "ok")
        task = self.store.read("TASK-0001")[0]
        self.assertEqual((task["owner"], task["due"], task["source"], task["requested_by"], task["status"]),
                         ("@jun", "2026-12-11", "MTG-20261207-01", "@seoyeon", "proposed"))
        self.assertEqual((task["quote"], task["date"], task["created_by"]), ("그건 제가 알아볼게요", "2026-12-07", "agent"))
        meeting, body = self.store.read("MTG-20261207-01")
        self.assertEqual(meeting["tasks"], ["TASK-0001"])
        self.assertIn("## 액션아이템\n\n- [ ] 경쟁사 가격 조사하기 (@jun, ~2026-12-11)\n", body)
        jun_card = self.slack.posts_to("DU0JUN")
        self.assertEqual(len(jun_card), 1)                            # the usual task card for the new owner
        self.assertEqual(jun_card[0]["blocks"][-1]["elements"][0]["action_id"], "task_accept")
        text = self.card_text()
        self.assertIn("1. 경쟁사 가격 조사하기 → `TASK-0001` @jun, ~2026-12-11", text)
        self.assertIn("*2. 고객 인터뷰 대상 정리하기* ← 지금 정할 일", text)
        self.assertIn("기한: 2026-12-18 (다음 주까지)", text)
        self.assertIn("TASK-0001`를 만들어 @jun에게 보냈어요", self.card()["blocks"][-1]["elements"][0]["text"])
        self.assertEqual([e.get("style") for e in self.buttons()][4:6], [None, "primary"])   # 12/18 preselected

        # item 2: the deadline came from the meeting; an owner without a Slack ID still gets the TASK
        self.assertEqual(self.click(cards.TRIAGE_OWNER, "MTG-20261207-01|2|@hana"), "ok")
        task = self.store.read("TASK-0002")[0]
        self.assertEqual((task["owner"], task["due"], task["due_text"]), ("@hana", "2026-12-18", "다음 주까지"))
        self.assertIn("업무 카드는 보내지 못했어요", self.card()["blocks"][-1]["elements"][0]["text"])
        self.assertEqual(self.store.read("MTG-20261207-01")[0]["tasks"], ["TASK-0001", "TASK-0002"])

        # item 3: pick an owner, type a deadline in the form
        self.assertEqual(self.click(cards.TRIAGE_OWNER, "MTG-20261207-01|3|@seoyeon"), "ok")
        self.assertIsNone(self.store.read("TASK-0003"))               # owner alone is not enough
        self.assertIn("담당: @seoyeon   기한: 고르기 전", self.card_text())
        self.assertEqual(self.click(cards.TRIAGE_DUE_ASK, "MTG-20261207-01|3"), "modal")
        view = self.slack.named("views_open")[0]["view"]
        self.assertEqual(view["callback_id"], cards.VIEW_TRIAGE_DUE)
        self.assertEqual(json.loads(view["private_metadata"])["id"], "MTG-20261207-01|3")
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TRIAGE_DUE, "MTG-20261207-01|3", SEO, "언젠가", ack)),
                         "invalid")
        self.assertEqual(ack.calls[0]["response_action"], "errors")
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TRIAGE_DUE, "MTG-20261207-01|3", SEO, "2026-12-01",
                                                     ack)), "invalid")
        self.assertIn("지난 날짜", ack.calls[0]["errors"]["text"])
        ack = Ack()
        self.assertEqual(self.actions.on_form(submit(cards.VIEW_TRIAGE_DUE, "MTG-20261207-01|3", SEO,
                                                     "다음 주 수요일까지", ack)), "ok")
        self.assertEqual(ack.calls, [{}])
        task = self.store.read("TASK-0003")[0]
        self.assertEqual((task["owner"], task["due"], task["due_text"]), ("@seoyeon", "2026-12-16", "다음 주 수요일까지"))
        self.assertEqual(self.buttons(), [])                          # all done: the card closes
        self.assertIn("모두 정리했어요.", self.card_text())
        self.assertEqual(self.click(cards.TRIAGE_DROP, "MTG-20261207-01|1"), "stale")
        self.assertEqual(fakes.git_status(self.root), "")

    def test_drop_and_forged_values(self):
        self.assertEqual(self.click(cards.TRIAGE_DROP, "MTG-20261207-01|1"), "ok")
        self.assertIn("1. 경쟁사 가격 조사하기 → 버림", self.card_text())
        self.assertEqual(self.click(cards.TRIAGE_OWNER, "MTG-20261207-01|2|@nobody"), "invalid")
        self.assertEqual(self.click(cards.TRIAGE_DUE, "MTG-20261207-01|2|2026-12-01"), "invalid")   # past
        self.assertEqual(self.click(cards.TRIAGE_DUE, "MTG-20261207-09|1|2026-12-11"), "missing")
        self.assertIsNone(self.store.read("TASK-0001"))
        self.assertFalse(self.store.read("MTG-20261207-01")[0].get("tasks"))


class DiscordTriageTests(DiscordBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "meetings", dict(MEETING), MEETING_BODY)
        items = [{**i, "volunteer": i.get("owner", "")} for i in ITEMS]
        self.assertEqual(self.actions.triage.offer("MTG-20261207-01", items, "@seoyeon", D_SEO), "sent")
        self.card = self.client.posts_to(fd.dm_of(D_SEO))[0]

    def test_custom_ids_and_the_typed_deadline_form(self):
        ids = [b.custom_id for b in self.card.view.children]
        self.assertEqual(ids[:2], ["aljal:triage_owner:MTG-20261207-01|1|@minji",
                                   "aljal:triage_owner:MTG-20261207-01|1|@jun"])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(len(i) <= 100 for i in ids))
        self.assertEqual(self.adapter.parse_custom_id(ids[1]), ("aljal", ["triage_owner", "MTG-20261207-01|1|@jun"]))
        channel, msg = fd.dm_of(D_SEO), str(self.card.id)

        # someone else is refused by the same handler
        other = self.interact(fd.FakeInteraction(ids[0], fakes.D_JUN, channel, msg))
        self.assertIn("@seoyeon 또는 @minji만", other.named("followup")[0]["content"])

        ask = next(i for i in ids if i.startswith("aljal:triage_due_ask:"))
        opened = self.interact(fd.FakeInteraction(ask, D_SEO, channel, msg))
        modal = opened.named("send_modal")[0]["modal"]           # answered with the form, not deferred
        self.assertEqual(modal.custom_id, f"aljal-form:triage_due_text:MTG-20261207-01|1:{channel}:{msg}")
        done = self.interact(fd.modal_submit(modal.custom_id, D_SEO, channel, "12/24", msg))
        self.assertEqual(done.calls[0][0], "defer")
        task = self.doc("TASK-0001")                              # volunteer @jun + typed deadline
        self.assertEqual((task["owner"], task["due"], task["due_text"], task["requested_by"]),
                         ("@jun", "2026-12-24", "12/24", "@seoyeon"))
        self.assertEqual(self.client.posts_to(fd.dm_of(fakes.D_JUN))[0].view.children[0].custom_id,
                         "aljal:task_accept:TASK-0001")
        edit = self.client.edits[-1]
        self.assertEqual((str(edit.channel), str(edit.id)), (channel, msg))
        self.assertIn("**2. 고객 인터뷰 대상 정리하기** ← 지금 정할 일", edit.embed.description)

        drop = next(b.custom_id for b in edit.view.children if b.custom_id.startswith("aljal:triage_drop:"))
        self.assertEqual(drop, "aljal:triage_drop:MTG-20261207-01|2")
        clicked = self.interact(fd.FakeInteraction(drop, D_MINJI, channel, msg))   # the meeting owner
        self.assertEqual(clicked.calls[0][0], "defer")
        self.assertIn("2. 고객 인터뷰 대상 정리하기 → 버림", self.client.edits[-1].embed.description)


@unittest.skipUnless((fakes.REPO / "schemas" / "task.schema.json").exists(), "task schema not on this branch")
class RealValidatorTests(unittest.TestCase):
    def test_triage_writes_pass_the_real_validator(self):
        root = fakes.real_repo()
        store = RecordStore(root)
        slack = fakes.FakeSlack()
        actions = Actions(store, People(root), SlackMessenger(slack), State(root / ".aljal/state.db"),
                          lambda: load_app_config(root), clock=fakes.fixed_clock(day=8, hour=9))
        fakes.write_record(root, "meetings", dict(MEETING), MEETING_BODY)
        items = [{**i, "volunteer": i.get("owner", "")} for i in ITEMS]
        self.assertEqual(actions.triage.offer("MTG-20261207-01", items, "@seoyeon", SEO), "sent")
        self.assertEqual(actions.on_click(press(cards.TRIAGE_DUE, "MTG-20261207-01|1|2026-12-11", SEO)), "ok")
        self.assertEqual(actions.on_click(press(cards.TRIAGE_OWNER, "MTG-20261207-01|2|@seoyeon", SEO)), "ok")
        self.assertEqual(store.read("MTG-20261207-01")[0]["tasks"], ["TASK-0001", "TASK-0002"])
        proc = store.run_script("validate.py", "records")
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertEqual(fakes.git_status(root), "")


if __name__ == "__main__":
    unittest.main()
