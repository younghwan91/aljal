"""Model API failures end to end: a fake Messages API (fake_api.py) under the real `anthropic` client, so its
retries, stream parsing and exception classes are the ones in use."""
import datetime as dt
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import anthropic

from bot import agent, l1, meter, staff_memory
from bot.agent import AgentRunner, PendingQuestions, RunContext
from bot.config import AppConfig, Settings, load_app_config
from bot.llm import LLM, ONLY_MODEL_ENV, ConfigError, Usage, failure_kind, spent
from bot.main import build
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.staff import WEB_TOOLS
from bot.store import RecordStore
from bot.tests import fakes
from bot.tests import fake_api as api_
from bot.tests.fake_api import FakeAPI, answer, status, stream, text, tool

SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
SOON = {"retry-after": "0.01"}
PRICE_OF_START = Usage(SONNET, 100, 1, 0, 0, 0).cost_usd()   # what `fake_api.start()` reports


def cut_off(*steps):
    """An answer that begins (and is billed), then `steps`."""
    return stream(api_.start(), text("절반만", stop=False), *steps)


class Gateway(unittest.TestCase):
    def setUp(self):
        self.log = Path(tempfile.mkdtemp()) / "usage.jsonl"

    def call(self, *script, model=SONNET, timeout=None, **kw):
        """(message or the exception, the server, seconds taken)."""
        with FakeAPI(*script) as server:
            llm = LLM(server.client(), meter=meter.Meter(self.log))
            start = time.monotonic()
            try:
                out, _ = llm.stream(model=model, system=[{"type": "text", "text": "s"}],
                                    messages=[{"role": "user", "content": "q"}], tools=kw.pop("tools", []),
                                    timeout=timeout, **kw)
            except Exception as e:
                out = e
            return out, server, time.monotonic() - start

    def rows(self) -> list[dict]:
        return list(meter.read(self.log))


class TransportTests(Gateway):
    def test_a_connection_dropped_mid_stream_is_the_sdk_s_connection_error(self):
        out, server, _ = self.call(cut_off(api_.drop))
        self.assertIsInstance(out, anthropic.APIConnectionError)
        self.assertEqual(len(server.requests), 1)   # the SDK does not retry an answer that began

    def test_a_stalled_stream_is_the_sdk_s_timeout(self):
        out, _, _ = self.call(cut_off(api_.pause(3)), timeout=0.3)
        self.assertIsInstance(out, anthropic.APITimeoutError)
        self.assertEqual(failure_kind(out), "timeout")

    def test_pings_do_not_hold_a_call_past_its_time_limit(self):
        out, _, seconds = self.call(cut_off(api_.pings(3), api_.stop()), timeout=0.3)
        self.assertIsInstance(out, anthropic.APITimeoutError)
        self.assertLess(seconds, 2)

    def test_a_stream_that_ends_without_the_end_of_the_answer_is_an_error(self):
        out, _, _ = self.call(stream(api_.start(), text("절반만")))
        self.assertIsInstance(out, anthropic.APIConnectionError)

    def test_a_retry_after_past_the_time_limit_is_not_slept_through(self):
        out, server, seconds = self.call(status(429, "rate_limit_error", headers={"retry-after": "3"}), timeout=0.5)
        self.assertIsInstance(out, anthropic.RateLimitError)
        self.assertEqual(len(server.requests), 1)
        self.assertLess(seconds, 2)

    def test_retries_share_the_one_time_limit(self):
        out, server, seconds = self.call(api_.silent(3), timeout=0.3)
        self.assertIsInstance(out, anthropic.APITimeoutError)
        self.assertEqual(len(server.requests), 1)
        self.assertLess(seconds, 1.8)

    def test_what_can_be_retried_in_time_still_is(self):
        for code, kind in ((429, "rate_limit_error"), (500, "api_error"), (529, "overloaded_error")):
            with self.subTest(code):
                out, server, _ = self.call(status(code, kind, headers=SOON), answer(text("네")), timeout=30)
                self.assertEqual(out.content[0].text, "네")
                self.assertEqual(len(server.requests), 2)


class ChargeTests(Gateway):
    def test_a_broken_answer_is_metered_with_what_the_api_had_counted(self):
        for name, step in (("drop", api_.drop), ("error", api_.error_event("overloaded_error")),
                           ("eof", lambda handler: None)):
            with self.subTest(name):
                self.log.unlink(missing_ok=True)
                out, _, _ = self.call(cut_off(step), flow="ask", tier="L2", tags={"turn": "T1"})
                (row,) = self.rows()
                self.assertEqual((row["in"], row["flow"], row["turn"]), (100, "ask", "T1"))
                self.assertAlmostEqual(spent(out).cost_usd(), PRICE_OF_START)

    def test_a_request_that_never_began_answering_is_not_metered(self):
        out, _, _ = self.call(status(529, "overloaded_error", headers=SOON))
        self.assertIsNone(spent(out))
        self.assertEqual(self.rows(), [])

    def test_a_long_haiku_prompt_pays_the_long_prompt_price(self):
        short = Usage(HAIKU, 40_000, 1000, 60_000, 0, 0)
        long = Usage(HAIKU, 40_000, 1000, 60_000, 1, 0)   # cache reads and writes are part of the prompt
        self.assertAlmostEqual(short.cost_usd(), (40_000 * 0.10 + 1000 * 0.50 + 60_000 * 0.01) / 1e6)
        self.assertAlmostEqual(long.cost_usd(), (40_000 * 0.50 + 1000 * 2.50 + 60_000 * 0.05 + 0.625) / 1e6)


class FailureKindTests(Gateway):
    def test_each_failure_is_told_apart(self):
        cases = {
            "busy": [status(429, "rate_limit_error", headers=SOON), status(529, "overloaded_error", headers=SOON),
                     cut_off(api_.error_event("overloaded_error")), cut_off(api_.error_event("rate_limit_error"))],
            "rejected": [status(401, "authentication_error"), status(402, "billing_error"),
                         status(403, "permission_error"), status(404, "not_found_error"),
                         status(400, "invalid_request_error", "Your credit balance is too low")],
            "failed": [status(500, "api_error", headers=SOON), cut_off(api_.error_event("api_error"))],
            "timeout": [status(504, "timeout_error", headers=SOON)],
        }
        for kind, replies in cases.items():
            for n, reply in enumerate(replies):
                with self.subTest(kind=kind, case=n):
                    out, _, _ = self.call(reply)
                    self.assertEqual(failure_kind(out), kind, repr(out))
        self.assertEqual(failure_kind(ConfigError("x")), "rejected")
        self.assertEqual(failure_kind(RuntimeError("bug")), "failed")

    def test_an_unknown_forced_model_is_a_settings_error(self):
        with mock.patch.dict(os.environ, {ONLY_MODEL_ENV: "claude-haiku"}):
            out, server, _ = self.call(answer(text("네")))
        self.assertIsInstance(out, ConfigError)
        self.assertEqual(server.requests, [])


class RequestShapeTests(Gateway):
    def test_the_haiku_override_sends_nothing_haiku_refuses(self):
        tools = [dict(t) for t in WEB_TOOLS.values()]
        with mock.patch.dict(os.environ, {ONLY_MODEL_ENV: HAIKU}):
            _, server, _ = self.call(answer(text("네"), model=HAIKU), tools=tools, output_config={"effort": "medium"},
                                     container="cntr_1", timeout=30)
        (request,) = server.requests
        self.assertEqual(request["path"], "/v1/messages")   # not the beta endpoint
        self.assertNotIn("anthropic-beta", {k.lower() for k in request["headers"]})
        body = request["body"]
        self.assertEqual(body["model"], HAIKU)
        for name in ("fallbacks", "thinking", "temperature", "top_p", "top_k", "tool_choice"):
            self.assertNotIn(name, body)
        self.assertEqual(body["output_config"], {"effort": "medium"})

    def test_a_declined_model_s_thinking_and_tool_call_are_dropped_after_a_fallback(self):
        switch = api_.block(3, {"type": "fallback", "from": {"model": SONNET}, "to": {"model": "claude-opus-4-8"}})
        out, _, _ = self.call(answer(api_.thinking(0), text("앞", index=1),
                                     tool("create_record", "{}", index=2), switch,
                                     tool("search", '{"q": "a"}', index=4, id="toolu_2"), reason="tool_use"))
        self.assertEqual([b.type for b in out.content], ["text", "fallback", "tool_use"])
        self.assertEqual(out.content[-1].id, "toolu_2")


class Runs(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()

    def settings(self, **kw) -> Settings:
        return Settings("x", "y", self.root, model=SONNET, **kw)

    def ctx(self, flow="ask", **kw) -> RunContext:
        return RunContext(flow=flow, requester="@jun", requester_user="U0JUN", channel="D1", thread=None,
                          today=dt.date(2026, 12, 14), **kw)


class AgentRunTests(Runs):
    def run_agent(self, *script, ctx=None, **settings):
        with FakeAPI(*script) as server:
            runner = AgentRunner(self.settings(**settings), RecordStore(self.root), People(self.root),
                                 lambda: load_app_config(self.root), PendingQuestions(), llm=LLM(server.client()))
            with self.assertLogs("bot.agent", "ERROR"):
                return runner.run("p", ctx or self.ctx()), server

    def test_what_the_person_is_told(self):
        for name, reply, want in (
                ("busy", status(429, "rate_limit_error", headers=SOON), agent.BUSY),
                ("overloaded mid-answer", cut_off(api_.error_event("overloaded_error")), agent.BUSY),
                ("bad key", status(401, "authentication_error"), agent.REJECTED),
                ("unknown model", status(404, "not_found_error"), agent.REJECTED),
                ("dropped", cut_off(api_.drop), agent.FAILED)):
            with self.subTest(name):
                out, _ = self.run_agent(reply)
                self.assertEqual((out.ok, out.text), (False, want))

    def test_a_stall_says_it_ran_out_of_time(self):
        out, _ = self.run_agent(cut_off(api_.pause(5)), agent_timeout=1)
        self.assertEqual(out.text, agent.TIMED_OUT)

    def test_what_was_saved_before_the_failure_is_named_and_the_broken_call_is_charged(self):
        create = json.dumps({"type": "task", "title": "견적 보내기", "owner": "@jun", "date": "2026-12-14",
                             "fields": {"requested_by": "@jun", "due": "2026-12-15", "source": "slack"},
                             "body": "## 내용\n\n견적\n"}, ensure_ascii=False)
        out, _ = self.run_agent(answer(tool("create_record", create), reason="tool_use"), cut_off(api_.drop))
        self.assertEqual(out.created, ["TASK-0001"])
        self.assertTrue(out.text.startswith(agent.FAILED), out.text)
        self.assertIn("`TASK-0001`", out.text)
        self.assertAlmostEqual(out.cost_usd, Usage(SONNET, 100, 50, 0, 0, 0).cost_usd() + PRICE_OF_START)

    def test_an_answer_cut_off_inside_a_tool_call_runs_nothing(self):
        with FakeAPI(answer(api_.thinking(0), tool("create_record", '{"type": "ta', index=1, stop=False),
                            reason="max_tokens")) as server:
            runner = AgentRunner(self.settings(), RecordStore(self.root), People(self.root),
                                 lambda: load_app_config(self.root), PendingQuestions(), llm=LLM(server.client()))
            out = runner.run("p", self.ctx())
        self.assertEqual((out.ok, out.created, len(server.requests)), (False, [], 1))
        self.assertIn(agent.STOP_REASONS["max_tokens"], out.text)

    def test_a_paused_answer_goes_back_without_fields_the_api_refuses(self):
        with FakeAPI(answer(text("찾는 중"), api_.server_tool(index=1), reason="pause_turn"),
                     answer(text("끝"))) as server:
            runner = AgentRunner(self.settings(), RecordStore(self.root), People(self.root),
                                 lambda: load_app_config(self.root), PendingQuestions(), llm=LLM(server.client()))
            self.assertTrue(runner.run("p", self.ctx()).ok)
        sent = server.requests[1]["body"]["messages"][-1]
        self.assertEqual(sent["role"], "assistant")
        self.assertNotIn("parsed_output", json.dumps(sent))

    def test_a_full_context_window_is_said_in_words(self):
        with FakeAPI(answer(reason="model_context_window_exceeded")) as server:
            runner = AgentRunner(self.settings(), RecordStore(self.root), People(self.root),
                                 lambda: load_app_config(self.root), PendingQuestions(), llm=LLM(server.client()))
            out = runner.run("p", self.ctx())
        self.assertIn("대화가 너무 길어서", out.text)


class RejectedKeyTests(Runs):
    """A key or account the API refuses stops every call, scheduled ones too, and only the person who asked saw
    it: the admin is told."""

    def test_the_admin_is_told_once_a_day_when_the_key_is_rejected(self):
        slack = fakes.FakeSlack()
        bot = build(Settings("xoxb-test", "xapp-test", self.root, model=SONNET), SlackMessenger(slack, "UBOT"))
        admin = "DU0MINJI"   # aljal.toml's approver
        today = mock.patch.object(AppConfig, "today", return_value=dt.date(2026, 12, 14))
        bad_key = status(401, "authentication_error")
        with FakeAPI(status(400, "invalid_request_error", "messages: at least one is required"), bad_key) as server:
            client = server.client()
            with mock.patch("anthropic.Anthropic", return_value=client), self.assertLogs("bot.agent", "ERROR"):
                with today:
                    self.assertEqual(bot.agent.run("p", self.ctx()).text, agent.REJECTED)
                    self.assertEqual(slack.posts_to(admin), [])   # one request's own fault
                    for _ in range(2):
                        self.assertEqual(bot.agent.run("p", self.ctx()).text, agent.REJECTED)
                (notice,) = slack.posts_to(admin)
                self.assertIn("401", notice["text"])
                self.assertIn("예약 실행", notice["text"])
                with mock.patch.object(AppConfig, "today", return_value=dt.date(2026, 12, 15)):
                    bot.agent.run("p", self.ctx("routine"))
                self.assertEqual(len(slack.posts_to(admin)), 2)

    def test_a_notice_that_was_not_delivered_is_tried_again(self):
        slack = fakes.FakeSlack()
        bot = build(Settings("xoxb-test", "xapp-test", self.root, model=SONNET), SlackMessenger(slack, "UBOT"))
        with FakeAPI(status(401, "authentication_error")) as server:
            client = server.client()
            with mock.patch("anthropic.Anthropic", return_value=client), self.assertLogs("bot.agent", "ERROR"):
                with mock.patch.object(slack, "chat_postMessage", side_effect=OSError("slack down")), \
                        self.assertLogs("aljal", "ERROR"):
                    bot.agent.run("p", self.ctx())
                for _ in range(2):
                    bot.agent.run("p", self.ctx())
        self.assertEqual(len(slack.posts_to("DU0MINJI")), 1)

    def test_which_rejections_are_about_the_key_or_the_account(self):
        cases = [
            (True, status(401, "authentication_error")),
            (True, status(402, "billing_error")),
            (True, status(403, "permission_error")),
            (True, status(429, "rate_limit_error", error_code="enforced_spend_limit_reached")),
            (True, status(400, "invalid_request_error", "You have reached your specified API usage limits.")),
            (True, status(400, "invalid_request_error", "You have reached your specified workspace API usage "
                                                        "limits.")),
            (True, status(400, "invalid_request_error", "Your credit balance is too low to access the API.")),
            (True, cut_off(api_.error_event("authentication_error"))),
            (False, status(400, "invalid_request_error", "prompt is too long")),
            (False, status(404, "not_found_error")),
            (False, status(413, "request_too_large")),
            (False, status(429, "rate_limit_error", headers=SOON)),
            (False, status(529, "overloaded_error", headers=SOON)),
            (False, cut_off(api_.drop)),
        ]
        for n, (want, reply) in enumerate(cases):
            with self.subTest(n), FakeAPI(reply) as server:
                told = []
                llm = LLM(server.client())
                llm.on_key_rejected = told.append
                with self.assertRaises(anthropic.APIError) as caught:
                    llm.call(model=SONNET, system=[{"type": "text", "text": "s"}],
                             messages=[{"role": "user", "content": "q"}], tools=[])
                self.assertEqual(told, [caught.exception] if want else [])


class L1RunTests(Runs):
    def run_l1(self, *script, ctx=None, flow="catchup", shape=l1.Summary):
        ctx = ctx or self.ctx(flow)
        with FakeAPI(*script) as server:
            runner = l1.L1Runner(self.settings(), LLM(server.client()))
            with self.assertLogs("bot.l1", "WARNING"), self.assertRaises(l1.L1Error) as caught:
                runner.run(flow, "p", ctx, shape)
        return str(caught.exception), ctx

    def test_what_the_person_is_told(self):
        for name, reply, want in (
                ("overloaded mid-answer", cut_off(api_.error_event("overloaded_error")), l1.BUSY),
                ("rate limit mid-answer", cut_off(api_.error_event("rate_limit_error")), l1.BUSY),
                ("bad key", status(401, "authentication_error"), l1.REJECTED),
                ("no credit", status(402, "billing_error"), l1.REJECTED),
                ("refusal", answer(reason="refusal"), l1.REFUSED),
                ("thinking took the whole budget", answer(api_.thinking(), reason="max_tokens"), l1.INVALID)):
            with self.subTest(name):
                self.assertEqual(self.run_l1(reply)[0], want)

    def test_a_refused_request_with_a_file_names_both_causes(self):
        path = self.root / "attachments" / "invoices" / "a.pdf"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"%PDF-1.4 x")
        ctx = self.ctx("invoice", attachment="attachments/invoices/a.pdf")
        said, _ = self.run_l1(status(400, "invalid_request_error"), ctx=ctx, flow="invoice", shape=l1.Expense)
        self.assertEqual(said, l1.FILE_REFUSED)
        self.assertIn("관리자", said)

    def test_a_broken_call_counts_toward_the_turn(self):
        _, ctx = self.run_l1(cut_off(api_.drop))
        (usage,) = ctx.usages
        self.assertAlmostEqual(usage.cost_usd(), PRICE_OF_START)


class SummaryTests(unittest.TestCase):
    def summarize(self, reply):
        with FakeAPI(reply) as server:
            return staff_memory.summarize(LLM(server.client()), model=HAIKU, schema=("결정",), older=[], previous="",
                                          tags={})

    def test_an_unfinished_summary_is_not_kept(self):
        for reason in ("max_tokens", "refusal"):
            with self.subTest(reason):
                got, usage = self.summarize(answer(text("## 결정\n\n- 반만"), reason=reason, model=HAIKU))
                self.assertEqual(got, "")
                self.assertEqual(usage.input_tokens, 100)   # paid for all the same
        self.assertEqual(self.summarize(answer(text("## 결정"), model=HAIKU))[0], "## 결정")

    def test_a_summary_has_a_time_limit(self):
        with mock.patch.object(staff_memory, "SUMMARY_TIMEOUT", 0.3):
            with self.assertRaises(anthropic.APITimeoutError):
                self.summarize(cut_off(api_.pings(3), api_.stop()))


if __name__ == "__main__":
    unittest.main()
