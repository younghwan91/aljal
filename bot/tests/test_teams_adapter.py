"""Teams end to end with a fake connector: the adapter, hub's stand-ins, then the same core as Slack and Telegram.

Activities go Receiver.activity -> render.parse_activity -> TeamsMessenger -> hub.Inbox -> Secretary.on_message or
Actions.on_click / on_form, the handlers every platform uses. Invokes (dialogs) answer in the HTTP response.
"""
import copy
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from bot import cards
from bot.actions import Actions
from bot import repo_tools
from bot.agent import PendingQuestions, system_prompt
from bot.config import Settings, load_app_config, load_settings
from bot.hub import Inbox, Routed, wire
from bot.main import Secretary
from bot.messenger import MENTION, Button, Card, Confirm
from bot.people import People, parse_people
from bot.store import RecordStore, State
from bot.teams import render, verify
from bot.teams_adapter import WEBHOOK_PATH, WORKING, History, Receiver, TeamsMessenger, TeamsStore, check_token, \
    endpoint
from bot.tests import fakes
from bot.tests.fakes import MS_JUN, MS_MINJI, MS_SEO
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, TASK
from bot.tests.test_main import IMAGE, FakeAgent
from bot.webhooks import WebhookServer

APP = "11111111-2222-3333-4444-555555555555"
BOT = "28:" + APP
TENANT = "aaaaaaaa-0000-0000-0000-000000000001"
SVC = "https://smba.trafficmanager.net/kr/"
CHANNEL = "19:ops@thread.tacv2"
FILE_URL = "https://contoso-my.sharepoint.com/personal/jun/_layouts/download.aspx?UniqueId=1150D938&tempauth=abc"


def dm_of(user):
    return f"a:dm-{user[3:]}"


class FakeConnector:
    """Stands in for teams.api.TeamsClient: records calls, numbers activities, serves files by url."""

    def __init__(self, files=None):
        self.calls, self.files, self.n = [], files or {}, 0

    def send_activity(self, service_url, conversation_id, activity, thread=None):
        self.n += 1
        mid = f"17{self.n:011d}"
        self.calls.append({"op": "send", "svc": service_url, "conv": conversation_id, "activity": activity,
                           "thread": thread, "id": mid})
        return mid

    def update_activity(self, service_url, conversation_id, activity_id, activity):
        self.calls.append({"op": "update", "svc": service_url, "conv": conversation_id, "id": activity_id,
                           "activity": activity})

    def create_conversation(self, service_url, tenant_id, member_id):
        self.calls.append({"op": "create", "svc": service_url, "tenant": tenant_id, "member": member_id})
        return dm_of(member_id)

    def download(self, url, *, source="file", tenant_id="", service_url="", limit=0):
        self.calls.append({"op": "download", "url": url, "source": source, "tenant": tenant_id})
        return self.files[url]

    def named(self, op):
        return [c for c in self.calls if c["op"] == op]

    def sent_to(self, conv):
        return [c for c in self.named("send") if c["conv"] == conv]


def text_of(call):
    """The words of a sent or updated activity: its text, or its card's text blocks."""
    act = call["activity"]
    if act.get("attachments"):
        return "\n".join(b.get("text", "") for b in act["attachments"][0]["content"]["body"])
    return act.get("text", "")


def actions_of(call):
    content = call["activity"]["attachments"][0]["content"]
    return content.get("actions", [])


def activity(user, text="", conv=None, kind="personal", **over):
    conv = conv or dm_of(user)
    act = {"type": "message", "id": f"m{time.monotonic_ns()}", "timestamp": "2026-12-07T01:02:03Z",
           "channelId": "msteams", "serviceUrl": SVC, "text": text,
           "from": {"id": user, "name": user, "aadObjectId": "bbbbbbbb-1111"},
           "conversation": {"conversationType": kind, "tenantId": TENANT, "id": conv},
           "recipient": {"id": BOT, "name": "알잘"}, "channelData": {"tenant": {"id": TENANT}}}
    act.update(over)
    return act


def invoke(user, name, data, conv=None, **over):
    return activity(user, conv=conv, type="invoke", name=name, value={"data": data}, text=None, **over)


class Inline:
    """Workers that run at once, so tests see the result when activity() returns."""

    def submit(self, fn, *args, block=False, timeout=None):
        fn(*args)
        return True


class TeamsBase(unittest.TestCase):
    root_factory = staticmethod(fakes.make_repo)

    def setUp(self):
        self.root = self.root_factory()
        self.store = RecordStore(self.root)
        self.people = People(self.root, platform="teams")
        self.config = lambda: load_app_config(self.root)
        self.api = FakeConnector(files={FILE_URL: IMAGE})
        db = self.root / ".aljal/state-teams.db"
        self.teams = TeamsMessenger(self.api, TeamsStore(db), app_id=APP, tenant_id=TENANT)
        self.teams.name_of = self.people.handle_for
        self.messenger = Routed(self.teams)
        self.messenger.people = self.people
        self.state = State(db)
        self.actions = Actions(self.store, self.people, self.messenger, self.state, self.config,
                               clock=fakes.fixed_clock(hour=14, minute=30))
        self.questions = PendingQuestions()
        self.agent = FakeAgent(self.store, self.people, self.config, self.questions)
        settings = Settings("", "", self.root, receipt_model="claude-haiku-5-5", messenger="teams")
        self.l1 = fakes.FakeL1(settings, {"receipt": fakes.expense_answer()})
        self.sec = Secretary(settings, self.store, self.people, self.messenger, self.agent, self.actions,
                             self.questions, self.config, l1_runner=self.l1)
        self.inbox = Inbox(SimpleNamespace(secretary=self.sec, actions=self.actions, people=self.people),
                           self.messenger)
        self.receiver = Receiver(self.teams, self.inbox, messages=Inline(), clicks=Inline())

    def doc(self, doc_id):
        return self.store.read(doc_id)[0]


class MessageTests(TeamsBase):
    def test_an_answer_someone_waits_for_does_not_queue_behind_the_runs(self):
        queued = []
        self.receiver.messages = SimpleNamespace(submit=lambda fn, *a, **kw: queued.append(a) or True)   # all busy
        asked = self.questions.ask(dm_of(MS_JUN), None, MS_JUN)
        self.receiver.activity(activity(MS_SEO, "이번 주 지출 알려줘"))
        self.receiver.activity(activity(MS_JUN, "54000원"))
        self.assertEqual((asked.done() and asked.result(), len(queued)), ("54000원", 1))

    def test_what_is_written_right_after_an_answer_is_no_work_for_the_click_workers(self):
        ran = []
        self.receiver.clicks = SimpleNamespace(submit=lambda fn, *a, **kw: ran.append((fn, a)) or True)   # busy: later
        queued = []
        self.receiver.messages = SimpleNamespace(submit=lambda fn, *a, **kw: queued.append(a) or True)
        asked = self.questions.ask(dm_of(MS_JUN), None, MS_JUN)
        self.receiver.activity(activity(MS_JUN, "54000원"))
        self.receiver.activity(activity(MS_JUN, "그리고 지난달 것도 알려줘"))
        for fn, a in ran:
            fn(*a)
        self.assertEqual((asked.result(0), len(queued), self.agent.runs), ("54000원", 1, []))

    def test_dm_task_mentions_become_handles_and_the_card_goes_to_a_new_1to1_chat(self):
        def make_task(tb):
            tb.create_record({"type": "task", "title": "견적서 보내기", "owner": "@seoyeon", "date": "2026-12-07",
                              "fields": {"due": "2026-12-11"}, "body": "## 할 일\n\n견적서"})
        self.agent.behaviour = make_task
        act = activity(MS_MINJI, "<at>서연</at> 견적서 금요일까지",
                       entities=[{"type": "mention", "text": "<at>서연</at>", "mentioned": {"id": MS_SEO, "name": "서연"}}])
        self.assertIsNone(self.receiver.activity(act))
        flow, prompt, _ = self.agent.runs[0]
        self.assertEqual(flow, "task")
        self.assertIn("@seoyeon 견적서 금요일까지", prompt)              # <@29:…> mapped through the Teams ID column
        self.assertIn("source teams", prompt)
        task = self.doc("TASK-0001")
        self.assertEqual((task["source"], task["requested_by"]), ("teams", "@minji"))
        # @seoyeon never wrote to the bot: a 1:1 chat is created by her Teams ID, in the company tenant
        create = self.api.named("create")[0]
        self.assertEqual((create["member"], create["tenant"]), (MS_SEO, TENANT))
        self.assertEqual(self.state.card("TASK-0001")[0], dm_of(MS_SEO))
        card = self.api.sent_to(dm_of(MS_SEO))[0]
        self.assertEqual(actions_of(card)[0]["data"]["aljal"], {"action": "task_accept", "value": "TASK-0001"})
        # @minji's answer goes back to the chat she wrote in, through the serviceUrl Teams gave
        reply = self.api.sent_to(dm_of(MS_MINJI))[-1]
        self.assertEqual(reply["svc"], SVC)
        self.assertIsNone(reply["thread"])

    def test_ack_message_becomes_the_answer(self):
        """No reactions in Teams: "접수했어요" goes out first, and the answer is edited into it (progress.py)."""
        self.assertIsNone(self.receiver.activity(activity(MS_MINJI, "노트북 산 적 있어?")))
        acks = self.api.sent_to(dm_of(MS_MINJI))
        self.assertEqual(len(acks), 1)
        update = self.api.named("update")[-1]
        self.assertEqual((update["conv"], update["id"], update["svc"]), (dm_of(MS_MINJI), acks[0]["id"], SVC))
        self.assertIn("ask 끝", str(update["activity"]))

    def test_dm_file_is_downloaded_with_its_tenant_and_becomes_an_expense(self):
        act = activity(MS_JUN, "", attachments=[{"contentType": render.FILE_DOWNLOAD, "name": "영수증.png",
                                                 "content": {"downloadUrl": FILE_URL, "uniqueId": "1150D938",
                                                             "fileType": "png", "tenantId": TENANT}}])
        self.receiver.activity(act)
        self.assertEqual(self.api.named("download"), [{"op": "download", "url": FILE_URL, "source": "file",
                                                        "tenant": TENANT}])
        flow, prompt, model = self.l1.runs[0]
        self.assertEqual((flow, model), ("receipt", "claude-haiku-5-5"))
        self.assertIn(hashlib.sha256(IMAGE).hexdigest(), self.l1.ctxs[0].attachment)
        self.assertEqual(self.doc("EXP-20261207-01")["owner"], "@jun")
        sent = self.api.sent_to(dm_of(MS_JUN))   # the "접수했어요" message, then the card; the answer edits the first
        self.assertIn("EXP-20261207-01", text_of(sent[-1]))
        self.assertEqual(self.api.named("update")[-1]["id"], sent[0]["id"])

    def test_a_blank_text_is_sent_and_edited_as_one_empty_message(self):
        sent = self.teams.post(CHANNEL, " \n ")
        self.assertEqual([text_of(c) for c in self.api.sent_to(CHANNEL)], [""])
        self.teams.edit_text(CHANNEL, sent.message, " ")
        self.assertEqual(text_of(self.api.named("update")[-1]), "")

    def test_files_outside_1to1_chats_are_ignored(self):
        act = activity(MS_JUN, "", conv=CHANNEL, kind="channel",
                       attachments=[{"contentType": "image/png", "contentUrl": SVC + "v3/attachments/x/views/original"}])
        self.assertIsNone(self.receiver.activity(act))
        self.assertEqual((self.agent.runs, self.api.calls), ([], []))

    def test_channel_mention_is_answered_in_its_thread(self):
        act = activity(MS_JUN, "<at>알잘</at> 지난달 회의비 얼마 썼어?", conv=f"{CHANNEL};messageid=1700", kind="channel",
                       entities=[{"type": "mention", "text": "<at>알잘</at>", "mentioned": {"id": BOT, "name": "알잘"}}])
        self.receiver.activity(act)
        self.assertEqual(self.agent.runs[0][0], "ask")
        self.assertNotIn("알잘", self.agent.runs[0][1].split("\n")[-1])
        reply = self.api.sent_to(CHANNEL)[-1]
        self.assertEqual(reply["thread"], "1700")
        # catch-up has no API on Teams: it reads what this process saw, thread replies kept apart
        self.assertEqual([s.text for s in self.teams.read_conversation(CHANNEL, f"thread:{CHANNEL}:1700")][:1],
                         ["지난달 회의비 얼마 썼어?"])
        self.assertEqual(self.teams.read_channel(CHANNEL, 0), [])

    def test_unknown_person_gets_the_teams_id_and_install_greets(self):
        stranger = "29:1stranger-XyZ"
        self.receiver.activity(activity(stranger, "/id"))
        self.assertIn(f"`{stranger}`", text_of(self.api.sent_to(dm_of(stranger))[-1]))
        self.receiver.activity(activity(MS_JUN, type="conversationUpdate", membersAdded=[{"id": BOT}], text=None))
        self.assertIn(f"`{MS_JUN}`", text_of(self.api.sent_to(dm_of(MS_JUN))[-1]))
        self.assertEqual(self.agent.runs, [])

    def test_redelivered_activity_is_handled_once(self):
        act = activity(MS_JUN, "안녕")
        self.receiver.activity(act)
        self.receiver.activity(copy.deepcopy(act))
        self.assertEqual(len(self.agent.runs), 1)

    def test_mentions_and_ids(self):
        self.assertEqual(MENTION.findall(f"<@{MS_JUN}> 와 <@U0SEO>"), [MS_JUN, "U0SEO"])
        self.assertEqual(self.people.handle_for(MS_SEO), "@seoyeon")
        rows = "## 목록\n\n| 핸들 | 상태 | Teams ID |\n|---|---|---|\n| @a | 재직 | a@example.com |\n"
        self.assertEqual(parse_people(rows)[0].user_id("teams"), "")       # a mail address is not a Teams ID
        sent = self.teams.send_dm(MS_JUN, f"<@{MS_SEO}> 님이 맡겼어요")
        act = self.api.named("send")[-1]["activity"]
        self.assertEqual(act["text"], "<at>@seoyeon</at> 님이 맡겼어요")
        self.assertEqual(act["entities"][0]["mentioned"]["id"], MS_SEO)
        self.assertEqual(sent.channel, dm_of(MS_JUN))


class ButtonTests(TeamsBase):
    def setUp(self):
        super().setUp()
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        fakes.write_record(self.root, "tasks", dict(TASK), "# 견적서 보내기\n\n## 할 일\n\n견적서\n")
        self.assertEqual(self.actions.send_card("APR-0001"), "sent")
        self.card_chat, self.card_message = self.state.card("APR-0001")
        self.assertEqual(self.card_chat, dm_of(MS_MINJI))
        self.buttons = {a["data"]["aljal"]["action"]: a["data"] for a in actions_of(self.api.sent_to(self.card_chat)[0])}

    def test_plain_click_checks_the_clicker(self):
        self.assertEqual(self.actions.send_card("TASK-0001"), "sent")
        chat, msg = self.state.card("TASK-0001")
        data = {"aljal": {"action": "task_accept", "value": "TASK-0001"}}
        # @minji presses @seoyeon's button (a copy in a channel): refused by actions.py, told in a DM
        # (Teams has no note only the clicker sees)
        self.assertIsNone(self.receiver.activity(activity(MS_MINJI, None, conv=CHANNEL, kind="channel", value=data,
                                                          replyToId=msg)))
        self.assertIn("@seoyeon만", text_of(self.api.sent_to(dm_of(MS_MINJI))[-1]))
        self.assertEqual(self.doc("TASK-0001")["status"], "proposed")
        self.receiver.activity(activity(MS_SEO, None, conv=chat, value=data, replyToId=msg))
        self.assertEqual(self.doc("TASK-0001")["status"], "open")
        update = self.api.named("update")[-1]
        self.assertEqual((update["conv"], update["id"]), (chat, msg))

    def test_approve_asks_in_a_dialog_and_only_the_approver_counts(self):
        data = self.buttons["approval_approve"]
        self.assertEqual(data["msteams"], {"type": "task/fetch"})
        self.assertEqual(self.receiver.activity(invoke(MS_SEO, "task/fetch", data, conv=self.card_chat,
                                                       replyToId=self.card_message)),
                         render.message_task("이 버튼은 @minji만 누를 수 있어요 (승인자)."))   # before the question
        asked = self.receiver.activity(invoke(MS_MINJI, "task/fetch", data, conv=self.card_chat,
                                              replyToId=self.card_message))
        self.assertEqual(asked["task"]["type"], "continue")                   # answered at once, nothing written
        self.assertEqual(self.doc("APR-0001")["status"], "requested")
        yes = asked["task"]["value"]["card"]["content"]["actions"][0]["data"]
        before = self.store.path_of("APR-0001").read_text(encoding="utf-8")
        refused = self.receiver.activity(invoke(MS_SEO, "task/submit", yes, conv=self.card_chat))
        self.assertEqual(refused, render.message_task("이 버튼은 @minji만 누를 수 있어요 (승인자)."))
        self.assertEqual(self.store.path_of("APR-0001").read_text(encoding="utf-8"), before)
        # the approver's [승인]; the invoke names no card, so the card is found by its chat and record
        self.assertIsNone(self.receiver.activity(invoke(MS_MINJI, "task/submit", yes, conv=self.card_chat)))
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("approved", "@minji"))
        update = self.api.named("update")[-1]
        self.assertEqual((update["conv"], update["id"]), (self.card_chat, self.card_message))
        self.assertIn("승인됨 — @minji", text_of(update))
        self.assertNotIn("actions", update["activity"]["attachments"][0]["content"])
        # the same button again: the record moved on, so the handler answers instead of asking
        again = self.receiver.activity(invoke(MS_MINJI, "task/fetch", data, conv=self.card_chat))
        self.assertIn("이미 처리됐어요", again["task"]["value"])

    def test_reject_opens_a_form_in_the_response_and_the_answer_is_checked(self):
        data = self.buttons["approval_reject"]
        refused = self.receiver.activity(invoke(MS_SEO, "task/fetch", data, conv=self.card_chat))
        self.assertIn("@minji만", refused["task"]["value"])
        form = self.receiver.activity(invoke(MS_MINJI, "task/fetch", data, conv=self.card_chat,
                                             replyToId=self.card_message))
        self.assertEqual(form["task"]["type"], "continue")
        dialog = form["task"]["value"]["card"]["content"]
        self.assertEqual(dialog["body"][0]["type"], "Input.Text")
        submit = copy.deepcopy(dialog["actions"][0]["data"])
        submit["text"] = "   "
        again = self.receiver.activity(invoke(MS_MINJI, "task/submit", submit, conv=self.card_chat))
        self.assertEqual(again["task"]["type"], "continue")                  # asked again in the same dialog
        self.assertEqual(again["task"]["value"]["card"]["content"]["body"][0]["text"], "내용을 적어 주세요.")
        self.assertEqual(again["task"]["value"]["title"], form["task"]["value"]["title"])
        submit["text"] = "예산 초과, 다음 분기에"
        self.receiver.activity(invoke(MS_SEO, "task/submit", submit, conv=self.card_chat))
        self.assertEqual(self.doc("APR-0001")["status"], "requested")       # someone else's answer does not count
        self.assertIsNone(self.receiver.activity(invoke(MS_MINJI, "task/submit", submit, conv=self.card_chat)))
        d = self.doc("APR-0001")
        self.assertEqual((d["status"], d["decided_by"]), ("rejected", "@minji"))
        self.assertIn("반려됨 — @minji", text_of(self.api.named("update")[-1]))

    def test_slow_handler_answers_in_time_and_says_the_rest_by_dm(self):
        from bot.webhooks import Workers
        release = threading.Event()

        def slow(click):
            release.wait(5)
            self.messenger.reply_private(click, "늦은 안내")
        inbox = SimpleNamespace(click=slow, confirm_for=lambda a, v, u: None)
        receiver = Receiver(self.teams, inbox, messages=Inline(), clicks=Workers(1, 4, "t"), wait=0.05)
        data = {"aljal": {"action": "approval_reject", "value": "APR-0001"}, "msteams": {"type": "task/fetch"}}
        self.assertEqual(receiver.activity(invoke(MS_MINJI, "task/fetch", data, conv=self.card_chat)),
                         render.message_task(WORKING))
        release.set()
        receiver.clicks.pool.shutdown(wait=True)
        self.assertEqual(text_of(self.api.sent_to(dm_of(MS_MINJI))[-1]), "늦은 안내")

    def test_cards_past_six_buttons_and_history(self):
        many = Card("x", "**x**", ("a",), tuple(Button(str(i), "triage_owner", f"v{i}") for i in range(8)))
        sent = self.teams.post(CHANNEL, many)
        content = self.api.named("send")[-1]["activity"]["attachments"][0]["content"]
        self.assertEqual((len(content["actions"]), content["body"][-1]["type"]), (6, "ActionSet"))
        self.assertEqual(self.teams.store.card(CHANNEL, "v7"), sent.message)
        h = History()
        h.add("c", fakes_said("1", 10), None)
        h.add("c", fakes_said("2", 20), "1")
        h.add("c", fakes_said("3", 30), "2")
        self.assertEqual([s.id for s in h.conversation("c", "reply:2", 10)], ["1", "2", "3"])
        self.assertEqual([s.id for s in h.since("c", 15, 10)], ["2", "3"])


def fakes_said(mid, t):
    from bot.messenger import Said
    return Said(id=mid, user="29:x", text=mid, time=t)


class RoutingTests(unittest.TestCase):
    """MESSENGER=slack,teams: a person with only a Teams ID gets Slack-core cards in Teams."""

    def test_slack_card_reaches_a_teams_only_person(self):
        from bot.slack_adapter import SlackMessenger
        root = fakes.make_repo()
        path = root / "records/inventory/INV-PEOPLE.md"   # @seoyeon is on Teams only
        path.write_text(path.read_text(encoding="utf-8").replace("| U0SEO |", "| |"), encoding="utf-8")
        api = FakeConnector()
        teams = TeamsMessenger(api, TeamsStore(root / ".aljal/state-teams.db"), app_id=APP, tenant_id=TENANT)
        routed = {"slack": Routed(SlackMessenger(fakes.FakeSlack(), "UBOT")), "teams": Routed(teams)}
        wire(routed)
        order = ("slack", "teams")
        routed["slack"].people = People(root, "slack", order)
        routed["teams"].people = People(root, "teams", order)
        self.assertEqual(routed["slack"].people.user_for("@seoyeon"), f"teams:{MS_SEO}")
        sent = routed["slack"].send_dm(f"teams:{MS_SEO}", "<@U0MINJI> 님이 맡겼어요")
        self.assertEqual(sent.channel, f"teams:{dm_of(MS_SEO)}")
        act = api.named("send")[-1]["activity"]
        self.assertEqual(act["entities"][0]["mentioned"]["id"], MS_MINJI)    # the mention rewritten for Teams
        self.assertFalse(routed["slack"].people.is_person(MS_SEO, "@seoyeon"))
        self.assertTrue(routed["teams"].people.is_person(MS_SEO, "@seoyeon"))


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = fakes.make_repo(with_git=False)
        secret = Path(tempfile.mkdtemp()) / "secret"
        secret.write_text("not-a-real-secret", encoding="utf-8")
        self.settings = Settings("", "", self.root, messenger="teams", teams_env=(
            ("TEAMS_APP_ID", APP), ("TEAMS_APP_SECRET_FILE", str(secret)), ("TEAMS_APP_TENANT_ID", TENANT)))

    def test_token_check(self):
        class Stub:
            def __init__(self):
                self.seen = []

            def verify(self, auth, act):
                self.seen.append((auth, act.get("serviceUrl")))
                if auth != "Bearer good":
                    raise verify.AuthError("invalid token")
        stub = Stub()
        check = check_token(stub)
        body = json.dumps(activity(MS_JUN, "hi")).encode()
        self.assertTrue(check({"authorization": "Bearer good"}, body))
        with self.assertLogs("bot.teams_adapter", "WARNING"):
            self.assertFalse(check({"Authorization": "Bearer forged"}, body))
        self.assertFalse(check({"Authorization": "Bearer good"}, b"[1]"))
        self.assertFalse(check({"Authorization": "Bearer good"}, b"{not json"))
        self.assertEqual(stub.seen, [("Bearer good", SVC), ("Bearer forged", SVC)])

    def test_verifier_tenant_comes_from_settings(self):
        web = SimpleNamespace(routes={}, add=lambda path, verify, handle, workers=None, reply=False:
                              web.routes.__setitem__(path, (verify, handle, reply)))
        ep = endpoint(self.settings, web)
        self.assertEqual(ep.messenger.name, "teams")
        self.assertEqual(web.routes[WEBHOOK_PATH][2], True)                  # dialogs answer in the response
        self.assertEqual(ep.messenger.tenant_id, TENANT)

    async def test_dialog_is_answered_over_http(self):
        web = WebhookServer()
        ep = endpoint(self.settings, web)
        web.routes[WEBHOOK_PATH].verify = lambda headers, body: headers.get("Authorization") == "Bearer ok"
        started = []
        confirm = Confirm("승인할까요?", "`APR-0001` 150만원", "승인")
        bot = SimpleNamespace(people=SimpleNamespace(handle_for=lambda uid: None),
                              scheduler=SimpleNamespace(start=lambda: started.append(1)))
        ep.serve(SimpleNamespace(bot=bot, confirm_for=lambda a, v, u: confirm))
        self.assertEqual(started, [1])
        button = render.card_content(Card("x", "x", (), (Button("승인", "approval_approve", "APR-0001",
                                                                       confirm=confirm),)))["actions"][0]["data"]
        async with TestClient(TestServer(web.app())) as client:
            resp = await client.post(WEBHOOK_PATH, data=json.dumps(invoke(MS_MINJI, "task/fetch", button)),
                                     headers={"Authorization": "Bearer ok"})
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual(body["task"]["type"], "continue")
            self.assertEqual(body["task"]["value"]["title"], "승인할까요?")
            resp = await client.post(WEBHOOK_PATH, data=json.dumps(invoke(MS_MINJI, "task/fetch", button)))
            self.assertEqual(resp.status, 401)


class SettingsTests(unittest.TestCase):
    def test_teams_settings(self):
        root = fakes.make_repo(with_git=False)
        base = {"RECORDS_DIR": str(root), "MESSENGER": "teams", "TEAMS_APP_ID": APP, "TEAMS_APP_TENANT_ID": TENANT}
        with self.assertRaises(SystemExit):
            load_settings(dict(base))                                        # no credential
        with self.assertRaises(SystemExit):
            load_settings({**base, "TEAMS_APP_TENANT_ID": "", "TEAMS_CERT_FILE": "/x.pem"})
        s = load_settings({**base, "TEAMS_CERT_FILE": "/run/secrets/teams.pem"})
        self.assertEqual(s.platforms, ("teams",))
        self.assertIn(("TEAMS_CERT_FILE", "/run/secrets/teams.pem"), s.teams_env)
        self.assertEqual(s.state_db.name, "state-teams.db")
        (root / ".aljal").mkdir(exist_ok=True)
        (root / ".aljal/state-teams.db").write_text("secret")                # the agent may not read it
        self.assertTrue(repo_tools.read_file(root, {"path": ".aljal/state-teams.db"}).get("is_error"))
        self.assertIn("inside a Teams bot", system_prompt("teams"))


if __name__ == "__main__":
    unittest.main()
