"""Slack behind the real Bolt app, without a network: who waits for whom, and rate limits."""
import asyncio
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest import mock

from slack_bolt import App, BoltRequest
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.web import SlackResponse

from bot import cards, slack_adapter
from bot.actions import Actions
from bot.agent import AgentOutcome, PendingQuestions, Toolbox
from bot.config import Settings, load_app_config
from bot.limits import GatedAgent
from bot.main import Secretary
from bot.messenger import Card
from bot.people import People
from bot.store import RecordStore, State
from bot.tests import fakes
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, EXPENSE


def bolt_app() -> App:
    return App(token="xoxb-test", token_verification_enabled=False)


def auth_test(client, **kw):
    return SlackResponse(client=client, http_verb="POST", api_url="", req_args={}, headers={}, status_code=200,
                         data={"ok": True, "user_id": "UBOT", "bot_id": "B1", "team_id": "T1", "bot_user_id": "UBOT"})


class BusyTests(unittest.TestCase):
    """Runs that wait for an answer must not keep that answer, or anyone's click, from being handled."""

    def setUp(self):
        patch = mock.patch.object(WebClient, "auth_test", auth_test)
        patch.start()
        self.addCleanup(patch.stop)
        self.root = fakes.make_repo()
        self.store, people = RecordStore(self.root), People(self.root)
        self.slack, questions = fakes.FakeSlack(), PendingQuestions()
        config = lambda: load_app_config(self.root)
        settings = Settings("xoxb-test", "xapp-test", self.root)
        self.heard = heard = []

        class Agent:
            def run(_, prompt, ctx, model=None):
                got = asyncio.run(Toolbox(self.store, people, config(), ctx, questions, 30)
                                  .ask_user({"question": "금액이 얼마예요?"}))
                heard.append((ctx.thread, got["content"][0]["text"]))
                return AgentOutcome(True, "끝", [], [])
        messenger = slack_adapter.SlackMessenger(self.slack, "UBOT")
        actions = Actions(self.store, people, messenger, State(self.root / ".aljal/state.db"), config)
        self.sec = Secretary(settings, self.store, people, messenger, GatedAgent(Agent(), settings.agent_concurrency),
                             actions, questions, config, l1_runner=fakes.FakeL1(settings))
        self.app = bolt_app()
        slack_adapter.register(self.app, SimpleNamespace(secretary=self.sec, actions=actions), messenger)
        self.addCleanup(self.release, questions)

    @staticmethod
    def release(questions):
        for _ in range(20):   # each wave of waiting runs lets the next one start
            for (channel, thread), (_, fut) in list(questions._items.items()):
                questions.cancel(channel, thread, fut)
            threading.Event().wait(0.02)

    def event(self, **e):
        body = {"type": "event_callback", "team_id": "T1", "event_id": e["ts"],
                "event": {"channel": "C1", "channel_type": "channel", **e}}
        return self.app.dispatch(BoltRequest(mode="socket_mode", body=body)).status

    def questions(self):
        return [p for p in self.slack.posts_to("C1") if "얼마예요" in p["text"]]

    def busy(self, people=10):
        for n in range(people):
            self.event(type="app_mention", user="U0JUN", ts=f"{100 + n}.0", text=f"<@UBOT> 정산 어떻게 돼? {n}")
        fakes.wait_until(lambda: len(self.questions()) == min(people, 4))   # AGENT_CONCURRENCY: the others wait

    def test_an_answer_and_a_click_get_through_when_every_run_waits(self):
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        self.busy()
        thread = self.questions()[0]["thread_ts"]
        self.event(type="message", user="U0JUN", ts="200.0", thread_ts=thread, text="54000원")
        fakes.wait_until(lambda: self.heard)
        self.assertEqual(self.heard[0], (thread, "@jun answered: 54000원"))
        pressed = self.app.dispatch(BoltRequest(mode="socket_mode", body={
            "type": "block_actions", "team": {"id": "T1"}, "user": {"id": "U0MINJI"}, "channel": {"id": "D1"},
            "message": {"ts": "9.9"}, "trigger_id": "t", "actions": [
                {"type": "button", "block_id": "b", "action_id": cards.APPROVAL_APPROVE, "value": "APR-0001"}]}))
        self.assertEqual(pressed.status, 200)
        fakes.wait_until(lambda: self.store.read("APR-0001")[0]["status"] == "approved")

    def test_a_notice_that_waits_for_a_rate_limit_holds_up_no_click(self):
        """A photo sent along with an answer is told about, and Slack may refuse that for a while."""
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        self.busy(1)
        thread, real, free = self.questions()[0]["thread_ts"], self.slack.chat_postMessage, threading.Event()
        self.addCleanup(free.set)

        def limited(**kw):
            if "처리하지 않았어요" in kw.get("text", ""):
                free.wait(20)
            return real(**kw)
        self.slack.chat_postMessage = limited
        self.event(type="message", subtype="file_share", user="U0JUN", ts="200.0", thread_ts=thread, text="54000원",
                   files=[{"id": "F1", "name": "a.png", "mimetype": "image/png", "filetype": "png",
                           "url_private": "https://files.slack.com/a"}])
        for n in range(5):
            self.event(type="message", user="U0MINJI", channel="D7", channel_type="im", ts=f"{300 + n}.0", text="안녕")
        pressed = self.app.dispatch(BoltRequest(mode="socket_mode", body={
            "type": "block_actions", "team": {"id": "T1"}, "user": {"id": "U0MINJI"}, "channel": {"id": "D1"},
            "message": {"ts": "9.9"}, "trigger_id": "t", "actions": [
                {"type": "button", "block_id": "b", "action_id": cards.APPROVAL_APPROVE, "value": "APR-0001"}]}))
        self.assertEqual(pressed.status, 200)
        fakes.wait_until(lambda: self.heard)

    def test_a_form_whose_run_waits_holds_up_no_click(self):
        """[고칠게요]: the correction is an agent run too."""
        fakes.write_record(self.root, "expenses", {**EXPENSE, "approval": ""}, "# 노트북\n\n## 용도\n\n개발\n")
        user = People(self.root).user_for(EXPENSE["owner"])
        for n in range(6):
            meta = json.dumps({"id": EXPENSE["id"], "channel": f"D{n}", "ts": "1.1"})
            sent = self.app.dispatch(BoltRequest(mode="socket_mode", body={
                "type": "view_submission", "team": {"id": "T1"}, "user": {"id": user}, "view": {
                    "type": "modal", "callback_id": cards.VIEW_EXPENSE_FIX, "private_metadata": meta,
                    "state": {"values": {"text": {"value": {"value": "금액은 12,000원"}}}}}}))
            self.assertEqual(sent.status if sent else None, 200)

    def test_what_a_person_writes_after_the_answer_is_not_a_second_answer(self):
        self.busy(1)
        thread = self.questions()[0]["thread_ts"]
        self.event(type="message", user="U0JUN", ts="200.0", thread_ts=thread, text="54000원")
        fakes.wait_until(lambda: self.heard)
        self.event(type="app_mention", user="U0JUN", ts="201.0", thread_ts=thread, text="<@UBOT> 하나 더 물어볼게")
        fakes.wait_until(lambda: len(self.questions()) == 2)
        self.assertEqual([a for _, a in self.heard], ["@jun answered: 54000원"])


class RateLimitTests(unittest.TestCase):
    """The real Web API client against a local server that answers 429 first."""

    def setUp(self):
        self.asked, self.limits = [], []   # paths asked for; Retry-After of the next answers
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                test.asked.append(self.path)
                wait = test.limits.pop(0) if test.limits else None
                body = json.dumps({"ok": wait is None, "error": "ratelimited", "ts": "1.0"}).encode()
                self.send_response(200 if wait is None else 429)
                if wait is not None:
                    self.send_header("Retry-After", str(wait))
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = WebClient(token="xoxb-test", base_url=f"http://127.0.0.1:{server.server_port}/")
        self.messenger = slack_adapter.SlackMessenger(client, "UBOT")
        self.slept = []
        patch = mock.patch("time.sleep", self.slept.append)
        patch.start()
        self.addCleanup(patch.stop)

    def test_an_answer_waits_the_limit_out_and_arrives_once(self):
        self.limits = [3]
        self.assertEqual(self.messenger.post("D1", "답이에요").message, "1.0")
        self.assertEqual((self.slept, self.asked), ([3], ["/chat.postMessage"] * 2))
        self.limits = [2]
        self.messenger.update("D1", "1.0", Card("t", "t"))
        self.assertEqual(self.slept, [3, 2])

    def test_the_wait_is_bounded(self):
        for limits in ([3600], [25] * 9):
            with self.subTest(limits=limits):
                self.slept.clear()
                self.limits = list(limits)
                with self.assertRaises(SlackApiError):
                    self.messenger.post("D1", "답이에요")
                self.assertLessEqual(sum(self.slept), 60)

    def test_a_progress_edit_is_not_waited_for(self):
        self.limits = [3]
        with self.assertRaises(SlackApiError):
            self.messenger.edit_text("D1", "1.0", "진행 중")
        self.assertEqual(self.slept, [])


if __name__ == "__main__":
    unittest.main()
