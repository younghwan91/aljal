"""[개발 시작] (bot/dev_start.py): the confirm card, the one request file, and the news in its thread."""
import json
import re

from bot import cards, dev_start, repo_tools
from bot.messenger import Click
from bot.tests import fakes
from bot.tests.fakes import D_JUN, D_MINJI
from bot.tests.test_team_mode import LEADS, TeamBase

TASK = {"type": "task", "id": "TASK-0901", "title": "상태 화면에 갱신 시각 표시", "date": "2026-12-07", "owner": "@minji",
        "status": "open", "created_by": "agent", "reviewed_by": "@minji", "requested_by": "@minji", "due": "2026-12-11",
        "source": "discord", "quote": "한빛정밀이 물어봄"}
BODY = "# 제목\n\n## 할 일\n\n오른쪽 위에 표시\n\n## 완료 기준\n\n- 회색 글씨\n"
URL = "https://github.com/younghwan91/orca-glance/pull/12"


class DevStartTests(TeamBase):
    def setUp(self):
        super().setUp()
        toml = self.root / "aljal.toml"                        # the template's, with the example's teams
        toml.write_text(re.sub(r"(?m)^repos = \[\]", 'repos = ["orca-glance"]', toml.read_text(encoding="utf-8")),
                        encoding="utf-8")
        fakes.write_record(self.root, "tasks", dict(TASK), BODY)
        self.build()
        self.dev = self.bot.actions.dev
        self.folder = self.root / ".aljal/dev"
        self.posted, self.private, self.updated = [], [], []
        m = self.bot.actions.messenger
        m.post = lambda ch, content, reply_to=None: self.posted.append((ch, content))
        m.reply_private = lambda click, text: self.private.append(text)
        m.update = lambda ch, msg, card: self.updated.append(card)
        m.open_thread = lambda ch, msg, name: "777"

    def press(self, action, value, user=D_MINJI):
        return self.bot.actions._click(Click(action, value, user, LEADS, "555"))

    def confirm(self) -> str:
        self.press(cards.DEV_ASK, "TASK-0901")
        return self.posted[-1][1].buttons[0].value

    def requests(self):
        return [json.loads(p.read_text()) for p in sorted((self.folder / "requests").glob("*.json"))]

    def event(self, seq, kind, text="", url="", job=None):
        job = job or self.dev.jobs._rows("1 = 1")[-1]["id"]
        (self.folder / f"events/{job}-{seq}.json").write_text(
            json.dumps({"id": job, "seq": seq, "kind": kind, "text": text, "url": url}))

    def test_the_card_shows_what_is_handed_over_and_the_press_hands_over_just_that(self):
        value = self.confirm()
        channel, card = self.posted[0]
        self.assertEqual(channel, LEADS)                      # no Dev team is on: the leads channel
        self.assertEqual(self.press(cards.DEV_GO, value), "ok")
        (r,) = self.requests()
        self.assertEqual((r["task"], r["repo"]), ("TASK-0901", "orca-glance"))
        self.assertIn(r["text"], card.lines[-1])
        self.assertIn("회색 글씨", r["text"])
        self.assertNotIn("한빛정밀", json.dumps(r, ensure_ascii=False))
        self.assertEqual(self.bot.actions.store.read("TASK-0901")[0]["status"], "doing")

    def test_two_presses_make_one_request(self):
        value = self.confirm()
        self.press(cards.DEV_GO, value)
        self.assertEqual(self.press(cards.DEV_GO, value), "refused")
        self.assertEqual(len(self.requests()), 1)

    def test_a_task_changed_after_the_card_is_shown_again_and_not_started(self):
        value = self.confirm()
        self.bot.actions.store.update("TASK-0901", {}, body=BODY.replace("회색", "빨간"))
        self.press(cards.DEV_GO, value)
        self.assertFalse((self.folder / "requests").exists())
        self.assertIn("빨간", self.updated[-1].lines[-1])
        self.press(cards.DEV_GO, "TASK-0901|orca-glance")     # a forged value without a stamp
        self.assertFalse((self.folder / "requests").exists())

    def test_who_and_what_is_refused(self):
        value = self.confirm()
        self.assertEqual(self.press(cards.DEV_GO, value, D_JUN), "refused")   # an owner, not of this task
        self.assertEqual(self.press(cards.DEV_GO, value.replace("orca-glance", "aljal")), "refused")
        for body, word in ((BODY + "x" * 4000, "3,000자"), (BODY.replace("회색 글씨", "4111 1111 1111 1111"), "비밀값")):
            with self.subTest(word):
                self.bot.actions.store.update("TASK-0901", {}, body=body)
                self.press(cards.DEV_ASK, "TASK-0901")
                self.assertIn(word, self.private[-1])
        self.assertFalse((self.folder / "requests").exists())

    def test_the_words_in_the_channel_show_the_card_without_a_model_call(self):
        self.send(self.leads("TASK-0901 개발 시작"))
        self.assertIn("개발을 시작할까요", self.posted[-1][1].text)
        self.send(self.leads("TASK-0901 개발 시작", user=D_JUN))
        self.assertIn(dev_start.NOT_OWNER, str(self.posted[-1][1]))
        self.assertEqual(self.turns(), [])

    def test_the_button_is_on_the_owners_card_only_while_it_can_start(self):
        def has(**changes):
            card = self.bot.actions.task_card({**TASK, **changes}, BODY)
            return cards.DEV_ASK in [b.action_id for b in card.buttons]
        self.assertTrue(has())
        self.assertFalse(has(status="proposed"))
        self.assertFalse(has(owner="@seoyeon"))

    def test_news_is_posted_once_in_the_thread(self):
        self.press(cards.DEV_GO, self.confirm())
        self.event(1, "started", "TASK-0901-ab12cd")
        self.event(2, "question", "어느 색으로 할까요?")
        self.event(10, "done", "자동 검사: 2개 모두 통과", URL)
        self.posted.clear()
        self.assertEqual(self.dev.poll(), 3)
        self.assertEqual({ch for ch, _ in self.posted}, {"777"})
        self.assertIn("TASK-0901-ab12cd", self.posted[0][1])
        self.assertIn(URL, self.posted[2][1])
        self.event(2, "question", "again")                     # posted already
        self.assertEqual(self.dev.poll(), 0)
        self.assertEqual(self.bot.actions.store.read("TASK-0901")[0]["status"], "doing")   # a person sets done

    def test_a_failed_post_is_tried_again(self):
        self.press(cards.DEV_GO, self.confirm())
        self.event(1, "started", "x")
        post, self.bot.actions.messenger.post = self.bot.actions.messenger.post, None
        with self.assertRaises(TypeError):
            self.dev.poll()
        self.bot.actions.messenger.post = post
        self.assertEqual(self.dev.poll(), 1)

    def test_strange_events_are_dropped_and_a_strange_address_is_not_shown(self):
        self.press(cards.DEV_GO, self.confirm())
        self.event(1, "started", job="ffffffffffff")
        (self.folder / "events/x.json").write_text("{")
        self.event(1, "done", "", "https://evil.example/pull/1")
        self.assertEqual(self.dev.poll(), 1)
        self.assertNotIn("evil", self.posted[-1][1])
        self.assertEqual(list((self.folder / "events").iterdir()), [])

    def test_without_the_host_program_the_person_is_told_and_nothing_starts_later(self):
        self.press(cards.DEV_GO, self.confirm())
        job = self.dev.jobs.active("TASK-0901")
        self.dev.jobs.set(job["id"], at=0)
        self.dev.poll()
        self.assertEqual(self.posted[-1][1], dev_start.NO_RUNNER)
        self.assertEqual(self.requests(), [])
        self.assertIsNone(self.dev.jobs.active("TASK-0901"))

    def test_the_staffs_tools_cannot_reach_the_folder(self):
        self.assertIn(".aljal", repo_tools.BLOCKED_DIRS)


class OffTests(TeamBase):
    def test_off_by_default(self):
        self.build()
        card = self.bot.actions.task_card(TASK, BODY)
        self.assertNotIn(cards.DEV_ASK, [b.action_id for b in card.buttons])
