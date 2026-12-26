"""KakaoWork end to end with a fake Web API behind the real client: the adapter, hub's routing, then the same core.

KakaoWork is a notifications-and-approvals channel: cards and DMs go out; clicks (Callback URL), modal
requests (Request URL) and modal submits come back through kakaowork_adapter.Receiver -> hub.Inbox ->
Actions.on_click / on_form, the handlers every platform uses.
"""
import asyncio
import dataclasses
import datetime as dt
import json
import unittest
from unittest import mock

from bot import cards
from bot.agent import RunContext, Toolbox
from bot.config import Settings, load_settings
from bot.hub import ADAPTERS, Inbox, Routed, wire
from bot.kakaowork import render
from bot.kakaowork.verify import Verifier
from bot.kakaowork_adapter import (CALLBACK_PATH, REQUEST_PATH, KakaoWorkMessenger, Receiver, check_jwt, endpoint,
                                   main)
from bot.messenger import Card, after_confirm
from bot.people import People
from bot.tests import fake_kakaowork as fk
from bot.tests import fakes
from bot.tests.fakes import K_MINJI, K_SEO
from bot.store import RecordStore
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, EXPENSE, TASK
from bot.webhooks import WebhookServer


class KakaoWorkBase(unittest.TestCase):
    """MESSENGER=slack,kakaowork. @minji (the approver) is on KakaoWork only; @seoyeon asks in Slack."""

    def setUp(self):
        from bot.main import build
        from bot.slack_adapter import SlackMessenger
        self.root = fakes.make_repo()
        path = self.root / "records/inventory/INV-PEOPLE.md"
        path.write_text(path.read_text(encoding="utf-8").replace("| U0MINJI |", "| |"), encoding="utf-8")
        self.slack_api, self.kw_api = fakes.FakeSlack(), fk.FakeKakaoWorkAPI()
        self.kw = KakaoWorkMessenger(self.kw_api.client())
        own = {"slack": SlackMessenger(self.slack_api, "UBOT"), "kakaowork": self.kw}
        self.routed = {n: Routed(m) for n, m in own.items()}
        wire(self.routed)
        settings = Settings("x", "y", self.root, messengers=("slack", "kakaowork"))
        store = RecordStore(self.root)
        self.bots = {}
        for name in ("slack", "kakaowork"):
            self.bots[name] = build(dataclasses.replace(settings, messenger=name), self.routed[name], store=store,
                                    order=settings.platforms)
            self.routed[name].people = self.bots[name].people
            self.bots[name].actions.clock = fakes.fixed_clock(hour=14, minute=30)
        self.kw.name_of = self.bots["kakaowork"].people.handle_for
        self.receiver = Receiver(self.kw, Inbox(self.bots["kakaowork"], self.routed["kakaowork"]))
        self.store = store

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]

    def send_approval_card(self):
        """The Slack core sends APR-0001's card; it lands in @minji's KakaoWork DM."""
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        self.assertEqual(self.bots["slack"].actions.send_card("APR-0001"), "sent")
        channel, message = self.bots["slack"].state.card("APR-0001")
        self.assertEqual(channel, f"kakaowork:9{K_MINJI}")
        return self.kw_api.sent_to(K_MINJI)[-1]

    def modal(self, user, card_msg, label):
        """Press a call_modal button: what the Request URL answers."""
        b = fk.button(card_msg, label)
        self.assertEqual(b["action"]["type"], "call_modal")
        return self.receiver.request(fk.request_modal(user, b, card_msg["conversation_id"], card_msg["id"]))["view"]


class ApprovalTests(KakaoWorkBase):
    def test_card_from_slack_reaches_the_kakaowork_only_approver(self):
        msg = self.send_approval_card()
        self.assertEqual(self.slack_api.named("chat_postMessage"), [])
        self.assertEqual(self.kw_api.named("conversations.open"), [{"user_id": int(K_MINJI)}])
        self.assertIn("APR-0001", fk.texts(msg))
        self.assertEqual([b["text"] for b in fk.buttons(msg)], ["승인", "반려"])
        for b in fk.buttons(msg):   # values are ids only (their length limit is not documented)
            self.assertEqual(fakes.unstamped(json.loads(b["action"]["value"])["v"]), "APR-0001")
            self.assertLess(len(b["action"]["value"]), 64)

    def test_confirm_via_modal_approves_and_closes_the_card(self):
        msg = self.send_approval_card()
        view = self.modal(K_MINJI, msg, "승인")
        self.assertEqual((view["title"], view["accept"]), ("승인할까요?", "승인"))
        self.assertEqual(self.doc("APR-0001")["status"], "requested")            # asking writes nothing
        self.assertEqual(self.receiver.callback(fk.submit_modal(K_MINJI, view)), "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("approved", "@minji"))
        edit = self.kw_api.named("messages.update")[-1]
        self.assertEqual((edit["conversation_id"], edit["message_id"]), (msg["conversation_id"], msg["id"]))
        self.assertIn("승인됨 — @minji", fk.texts(edit))
        self.assertEqual(fk.buttons(edit), [])
        self.assertIn("승인됐어요", self.slack_api.named("chat_postMessage")[-1]["text"])   # the requester, in Slack
        # the same button again: nothing to confirm any more, and the handler's note comes back in a modal
        view = self.modal(K_MINJI, msg, "승인")
        self.assertIn("이미 처리됐어요", view["blocks"][0]["text"])

    def test_a_press_with_nothing_to_say_still_gets_an_answer(self):
        msg = self.send_approval_card()
        with mock.patch.object(self.receiver.inbox, "confirm_for", return_value=None), \
                mock.patch.object(self.receiver.inbox, "click", return_value="ok"):
            self.assertEqual(self.modal(K_MINJI, msg, "승인")["blocks"][0]["text"], after_confirm("ok"))

    def test_wrong_person_is_refused_by_actions(self):
        msg = self.send_approval_card()
        before = self.store.path_of("APR-0001").read_text(encoding="utf-8")
        view = self.modal(K_SEO, msg, "승인")                        # refused before the question, which has the amount
        self.assertEqual([b.get("text") for b in view["blocks"]], ["이 버튼은 @minji만 누를 수 있어요 (승인자)."])
        view = self.modal(K_SEO, msg, "반려")                        # a form button: refused before the form opens
        self.assertIn("@minji만 누를 수 있어요", view["blocks"][0]["text"])
        self.assertNotIn("input", [b["type"] for b in view["blocks"]])
        self.assertEqual(self.store.path_of("APR-0001").read_text(encoding="utf-8"), before)
        # an id from another messenger's column never passes the KakaoWork check
        self.assertFalse(self.bots["kakaowork"].people.is_person("U0MINJI", "@minji"))

    def test_reject_reason_through_the_modal(self):
        msg = self.send_approval_card()
        view = self.modal(K_MINJI, msg, "반려")
        self.assertEqual(view["title"], "왜 반려하나요?")
        self.assertEqual(view["blocks"][1]["type"], "input")
        self.assertEqual(self.receiver.callback(fk.submit_modal(K_MINJI, view, "예산 초과, 다음 분기에")), "ok")
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("rejected", "@minji"))
        self.assertIn("반려됨 — @minji", fk.texts(self.kw_api.named("messages.update")[-1]))
        self.assertIn("반려됐어요", self.slack_api.named("chat_postMessage")[-1]["text"])
        # a second answer to the same form is refused by DM (no "try again" on a KakaoWork modal)
        self.receiver.callback(fk.submit_modal(K_MINJI, view, "다시"))
        self.assertIn("이미 처리된 품의", fk.texts(self.kw_api.sent_to(K_MINJI)[-1]))


class ButtonTests(KakaoWorkBase):
    def setUp(self):
        super().setUp()
        task = dict(TASK, owner="@minji", requested_by="@seoyeon")
        fakes.write_record(self.root, "tasks", task, "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.assertEqual(self.bots["kakaowork"].actions.send_card("TASK-0001"), "sent")
        self.msg = self.kw_api.sent_to(K_MINJI)[-1]

    def press(self, user, label):
        b = fk.button(self.msg, label)
        self.assertEqual(b["action"]["type"], "submit_action")
        return self.receiver.callback(fk.submit_action(user, b, self.msg["conversation_id"], self.msg["id"]))

    def test_submit_action_click_checks_the_clicker(self):
        self.assertEqual(self.press(K_SEO, "수락"), "denied")
        self.assertIn("@minji만", fk.texts(self.kw_api.sent_to(K_SEO)[-1]))
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")
        self.assertEqual(self.press(K_MINJI, "수락"), "ok")
        self.assertEqual(self.doc("TASK-0001")["status"], "open")
        self.assertEqual(self.kw_api.named("messages.update")[-1]["message_id"], self.msg["id"])

    def test_blocked_form_round_trip(self):
        self.press(K_MINJI, "수락")
        msg = self.kw_api.named("messages.update")[-1]
        view = self.modal(K_MINJI, {**msg, "id": self.msg["id"]}, "막힘")
        self.assertEqual(view["title"], "무엇이 막혔나요?")
        self.assertEqual(self.receiver.callback(fk.submit_modal(K_MINJI, view, "고객사 답변 대기")), "ok")
        d = self.doc("TASK-0001")
        self.assertEqual((d["status"], d["blocked_reason"]), ("blocked", "고객사 답변 대기"))


class BriefTests(KakaoWorkBase):
    def test_kakaowork_scheduler_reaches_its_own_people_with_kakaowork_mentions(self):
        self.assertEqual([p.handle for p in self.bots["kakaowork"].scheduler.people.reachable()], ["@minji"])
        self.assertNotIn("@minji", [p.handle for p in self.bots["slack"].scheduler.people.reachable()])
        import subprocess
        import sys
        out = subprocess.run([sys.executable, "scripts/report.py", str(self.root / "records"), "--format", "kakaowork",
                              "--today", "2026-12-08", "--no-cards"], capture_output=True, text=True,
                             cwd=self.root, check=True).stdout
        self.assertNotIn("<@U0", out)   # mentions use the KakaoWork ID column


class EditTextTests(KakaoWorkBase):
    def test_edit_text_replaces_a_plain_message(self):
        """The progress message (progress.py): messages.update with the text as blocks."""
        self.kw.edit_text("123", "456", "**끝**났어요")
        edit = self.kw_api.named("messages.update")[-1]
        self.assertEqual((edit["conversation_id"], edit["message_id"]), (123, 456))
        self.assertIn("끝", fk.texts(edit))


class UnsupportedTests(KakaoWorkBase):
    def test_photo_button_points_to_another_messenger(self):
        fakes.write_record(self.root, "expenses", dict(EXPENSE, owner="@minji", approval=""), "# 노트북\n")
        b = {"type": "button", "text": "사진 보낼게요",
             "action": {"type": "submit_action", "name": cards.EXPENSE_PHOTO, "value": EXPENSE["id"]}}
        self.assertEqual(self.receiver.callback(fk.submit_action(K_MINJI, b, f"9{K_MINJI}", 5)), "unsupported")
        self.assertEqual(fk.texts(self.kw_api.sent_to(K_MINJI)[-1]), render.UNSUPPORTED_NOTICE)
        self.assertIsNone(self.bots["kakaowork"].state.photo_wait(K_MINJI))   # nothing waits for a photo

    def test_a_modal_this_bot_did_not_make_gets_the_notice(self):
        view = self.receiver.request({"type": "request_modal", "value": "x=1", "react_user_id": 1, "message": {}})
        self.assertEqual(view["view"]["blocks"][0]["text"], render.UNSUPPORTED_NOTICE)
        self.assertEqual(self.receiver.callback({"type": "message_created"}), "ignored")

    def test_no_files_no_history(self):
        caps = KakaoWorkMessenger.capabilities
        self.assertEqual((caps.modal, caps.edit, caps.dm), (True, True, True))
        self.assertFalse(any((caps.files_in, caps.threads, caps.home, caps.pin, caps.reactions)))
        self.assertEqual(self.kw.read_channel(f"9{K_MINJI}", 0), [])
        with self.assertRaises(ValueError):
            self.kw.download(None)

    def test_the_agent_does_not_wait_for_an_answer_nobody_can_type(self):
        bot = self.bots["kakaowork"]
        ctx = RunContext(flow="receipt_fix", requester="@minji", requester_user=K_MINJI, channel=f"9{K_MINJI}",
                         thread=None, today=dt.date(2026, 12, 7), platform="kakaowork",
                         say=lambda text: self.routed["kakaowork"].post(f"9{K_MINJI}", text))
        box = Toolbox(self.store, bot.people, bot.secretary.config(), ctx, bot.questions, 0.2)
        got = asyncio.run(box.ask_user({"question": "참석자가 누구예요?"}))
        self.assertTrue(got.get("is_error"))
        self.assertIn("cannot be asked here", got["content"][0]["text"])
        self.assertEqual(self.kw_api.sent_to(K_MINJI), [])
        self.assertTrue(self.bots["slack"].questions.reachable)

    def test_plain_messages_as_blocks_with_handles(self):
        self.routed["kakaowork"].send_dm(K_MINJI, "**오늘 챙길 것**\n\n- <@8000003> 견적서 (TASK-0001)")
        msg = self.kw_api.sent_to(K_MINJI)[-1]
        self.assertEqual(msg["text"], "오늘 챙길 것\n- @8000003 견적서 (TASK-0001)")
        self.assertEqual(msg["blocks"][1]["inlines"][1], {"type": "mention", "text": "@seoyeon",
                                                         "ref": {"type": "kw", "value": 8000003}})
        # a Slack mention routed to KakaoWork becomes the KakaoWork id
        self.routed["slack"].send_dm(f"kakaowork:{K_MINJI}", Card("x", "**x**", ("담당: <@U0SEO>",)))
        self.assertEqual(self.kw_api.sent_to(K_MINJI)[-1]["blocks"][1]["inlines"][1]["ref"]["value"], 8000003)


class WiringTests(unittest.TestCase):
    def test_registry_and_settings(self):
        self.assertEqual(ADAPTERS["kakaowork"], "kakaowork_adapter")
        root = fakes.make_repo(with_git=False)
        env = {"MESSENGER": "slack,kakaowork", "SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y",
               "KAKAOWORK_APP_KEY": "kw-secret", "KAKAOWORK_VERIFY_JWT": "1", "RECORDS_DIR": str(root),
               "ANTHROPIC_API_KEY": "k"}
        s = load_settings(env)
        self.assertEqual((s.platforms, s.kakaowork_app_key, s.kakaowork_verify_jwt),
                         (("slack", "kakaowork"), "kw-secret", True))
        self.assertNotIn("KAKAOWORK_APP_KEY", env)
        base = {"MESSENGER": "kakaowork", "KAKAOWORK_APP_KEY": "k", "ANTHROPIC_API_KEY": "k", "RECORDS_DIR": str(root)}
        for given, want in ((None, True), ("", True), ("0", False)):   # refused unless switched off by name
            with self.subTest(given=given):
                extra = {} if given is None else {"KAKAOWORK_VERIFY_JWT": given}
                self.assertEqual(load_settings({**base, **extra}).kakaowork_verify_jwt, want)
        self.assertEqual(dataclasses.replace(s, messenger="kakaowork").state_db.name, "state-kakaowork.db")
        with self.assertRaises(SystemExit):
            load_settings({"MESSENGER": "kakaowork", "RECORDS_DIR": str(root)})
        people = People(fakes.make_repo(with_git=False), platform="kakaowork")
        self.assertEqual(people.user_for("@seoyeon"), K_SEO)
        self.assertEqual(people.handle_for(K_MINJI), "@minji")

    def test_endpoint_registers_both_routes_and_checks_the_jwt(self):
        root = fakes.make_repo(with_git=False)
        web = WebhookServer()
        ep = endpoint(Settings("", "", root, messenger="kakaowork", kakaowork_app_key="kw"), web)
        self.assertIsInstance(ep.messenger, KakaoWorkMessenger)
        self.assertEqual(set(web.routes), {CALLBACK_PATH, REQUEST_PATH})
        self.assertTrue(web.routes[REQUEST_PATH].reply)
        self.assertFalse(web.routes[CALLBACK_PATH].reply)
        self.assertFalse(web.routes[CALLBACK_PATH].verify({}, b"{}"))            # else anyone could press [승인]
        self.assertFalse(web.routes[REQUEST_PATH].verify({}, b"{}"))
        self.assertFalse(web.routes[CALLBACK_PATH].verify({"Authorization": "Basic x"}, b"{}"))
        required = check_jwt(Verifier(lambda: [], required=True))
        self.assertFalse(required({}, b"{}"))
        self.assertFalse(required({"authorization": "Bearer not.a.jwt"}, b"{}"))

    def test_agent_may_not_read_the_kakaowork_state_db(self):
        from bot import repo_tools
        from bot.agent import system_prompt
        root = fakes.make_repo(with_git=False)
        (root / ".aljal").mkdir(exist_ok=True)
        (root / ".aljal/state-kakaowork.db").write_text("secret")
        self.assertTrue(repo_tools.read_file(root, {"path": ".aljal/state-kakaowork.db"}).get("is_error"))
        self.assertIn("inside a KakaoWork bot", system_prompt("kakaowork"))

    def test_find_id(self):
        import contextlib
        import io
        import os
        from unittest import mock
        api = fk.FakeKakaoWorkAPI(users={"minji@corp.kr": "2603836"})
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"KAKAOWORK_APP_KEY": "KW-KEY", "ALJALTTAK_ENV_FILE": "/nonexistent"}), \
                mock.patch("bot.kakaowork_adapter.KakaoWork", lambda key: api.client()), \
                contextlib.redirect_stdout(out):
            self.assertEqual(main(["find-id", "minji@corp.kr"]), 0)
        self.assertEqual(out.getvalue().strip(), "2603836")
        self.assertEqual(main(["nope"]), 2)


if __name__ == "__main__":
    unittest.main()
