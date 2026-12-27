import os
import unittest
from types import SimpleNamespace
from unittest import mock

from bot import llm as llm_module
from bot.tests.test_agent_loop import cited, server, text
from bot.llm import (ONLY_MODEL_ENV, LLM, Usage, answer_text, cited_sources, count_breakpoints, serialize, sources_text,
                     system_blocks, with_rolling_breakpoint)


def _message(inp=1000, out=200, read=800, write=0, model=None):
    usage = SimpleNamespace(
        input_tokens=inp, output_tokens=out,
        cache_read_input_tokens=read, cache_creation_input_tokens=write,
    )
    return SimpleNamespace(usage=usage, content=[], stop_reason="end_turn", model=model)


class _Stream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class _Namespace:
    def __init__(self, message):
        self.message = message
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return _Stream(self.message)


class FakeClient:
    def __init__(self, message=None):
        message = message or _message()
        self.messages = _Namespace(message)
        self.beta = SimpleNamespace(messages=_Namespace(message))


def _call(llm, model):
    return llm.call(model=model, system=[{"type": "text", "text": "s"}],
                    messages=[{"role": "user", "content": "hi"}], tools=[])


class OnlyModelTest(unittest.TestCase):
    def test_every_request_is_forced_to_the_one_model(self):
        client = FakeClient()
        with mock.patch.dict(os.environ, {ONLY_MODEL_ENV: "claude-haiku-5-5"}):
            _call(LLM(client), "claude-opus-5-5")
        self.assertEqual([c["model"] for c in client.messages.calls], ["claude-haiku-5-5"])
        self.assertEqual(client.beta.messages.calls, [])

    def test_an_unknown_forced_model_sends_nothing(self):
        client = FakeClient()
        with mock.patch.dict(os.environ, {ONLY_MODEL_ENV: "claude-haiku"}):
            with self.assertRaises(ValueError):
                _call(LLM(client), "claude-sonnet-5-5")
        self.assertEqual((client.messages.calls, client.beta.messages.calls), ([], []))


class SystemBlocksTest(unittest.TestCase):
    def test_system_blocks_order_and_single_breakpoint(self):
        blocks = system_blocks("RULES", [("skills/a/SKILL.md", "A body")], "MEM")
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0]["text"], "RULES")
        self.assertEqual(blocks[1]["text"], '<skill path="skills/a/SKILL.md">A body</skill>')
        self.assertEqual(blocks[2]["text"], "MEM")
        self.assertEqual([("cache_control" in b) for b in blocks], [False, False, True])
        self.assertEqual(blocks[2]["cache_control"], {"type": "ephemeral"})

    def test_system_blocks_agents_md_after_rules(self):
        blocks = system_blocks("RULES", [("skills/a/SKILL.md", "A")], "MEM", "DOC RULES")
        self.assertEqual([b["text"] for b in blocks],
                         ["RULES", '<document path="AGENTS.md">DOC RULES</document>',
                          '<skill path="skills/a/SKILL.md">A</skill>', "MEM"])
        self.assertEqual([("cache_control" in b) for b in blocks], [False, False, False, True])

    def test_rolling_breakpoint_copies_and_moves(self):
        old = {"type": "tool_result", "tool_use_id": "a", "content": "x", "cache_control": {"type": "ephemeral"}}
        new = {"type": "tool_result", "tool_use_id": "b", "content": "y"}
        assistant = {"role": "assistant", "content": ["sdk block"]}
        history = [{"role": "user", "content": "prompt"}, assistant,
                   {"role": "user", "content": [old]}, assistant, {"role": "user", "content": [new]}]
        out = with_rolling_breakpoint(history)
        self.assertEqual(out[0]["content"], [{"type": "text", "text": "prompt"}])
        self.assertEqual(out[2]["content"], [{"type": "tool_result", "tool_use_id": "a", "content": "x"}])
        self.assertEqual(out[4]["content"][0]["cache_control"], {"type": "ephemeral"})
        self.assertIs(out[1], assistant)
        self.assertNotIn("cache_control", new)                    # the caller's blocks are not changed
        self.assertIn("cache_control", old)
        self.assertEqual(history[0]["content"], "prompt")
        self.assertEqual(count_breakpoints([], out, []), 1)
        self.assertEqual(with_rolling_breakpoint([]), [])

    def test_too_many_breakpoints_refused_before_the_request(self):
        client = mock.MagicMock()
        mark = {"type": "ephemeral"}
        system = [{"type": "text", "text": str(i), "cache_control": mark} for i in range(4)]
        messages = [{"role": "user", "content": [{"type": "text", "text": "p", "cache_control": mark}]}]
        with self.assertRaises(ValueError):
            LLM(client).call(model="claude-haiku-5-5", system=system, messages=messages, tools=[])
        client.messages.stream.assert_not_called()

    def test_system_blocks_skip_empty_memory(self):
        blocks = system_blocks("RULES", [("p", "t")], "")
        self.assertEqual(len(blocks), 2)
        self.assertIn("cache_control", blocks[-1])
        self.assertNotIn("cache_control", blocks[0])


class UsageTest(unittest.TestCase):
    def test_usage_cost_sonnet(self):
        u = Usage("claude-sonnet-5-5", 1000, 200, 800, 0, 5)
        self.assertEqual(round(u.cost_usd(), 6),
                         round((1000 * 2 + 200 * 10 + 800 * 0.10) / 1e6, 6))
        u = Usage("claude-sonnet-5-5", 1000, 200, 800, 400, 5)
        self.assertEqual(round(u.cost_usd(), 6),
                         round((1000 * 2 + 200 * 10 + 800 * 0.10 + 400 * 2 * 1.25) / 1e6, 6))

    def test_unknown_model_cost_is_none(self):
        self.assertIsNone(Usage("gpt-x", 1, 1, 0, 0, 1).cost_usd())
        self.assertIsNone(Usage("claude-sonnet-5-5x", 1, 1, 0, 0, 1).cost_usd())

    def test_dated_model_id_priced_as_its_alias(self):
        self.assertEqual(Usage("claude-sonnet-5-5-20261001", 1000, 0, 0, 0, 1).cost_usd(),
                         Usage("claude-sonnet-5-5", 1000, 0, 0, 0, 1).cost_usd())


class CallTest(unittest.TestCase):
    def test_sonnet_uses_fallback_beta(self):
        client = FakeClient()
        msg, usage = _call(LLM(client), "claude-sonnet-5-5")
        self.assertEqual(client.messages.calls, [])
        (kw,) = client.beta.messages.calls
        self.assertEqual(kw["betas"], ["server-side-fallback-2026-07-01"])
        self.assertEqual(kw["fallbacks"], "default")
        self.assertEqual(kw["max_tokens"], 16000)
        self.assertEqual((usage.input_tokens, usage.output_tokens, usage.cache_read, usage.cache_write),
                         (1000, 200, 800, 0))
        self.assertIs(msg, client.beta.messages.message)

    def test_haiku_uses_plain_messages(self):
        client = FakeClient()
        _call(LLM(client), "claude-haiku-5-5")
        self.assertEqual(client.beta.messages.calls, [])
        (kw,) = client.messages.calls
        self.assertNotIn("betas", kw)
        self.assertNotIn("fallbacks", kw)

    def test_fallback_answer_priced_with_the_answering_model(self):
        client = FakeClient(_message(model="claude-opus-5-5"))
        _, usage = _call(LLM(client), "claude-sonnet-5-5")
        self.assertEqual(usage.model, "claude-opus-5-5")
        self.assertEqual(round(usage.cost_usd(), 6), round((1000 * 4 + 200 * 20 + 800 * 0.20) / 1e6, 6))

    def test_timeout_passed_only_when_given(self):
        client = FakeClient()
        _call(LLM(client), "claude-haiku-5-5")
        self.assertNotIn("timeout", client.messages.calls[0])
        LLM(client).call(model="claude-haiku-5-5", system=[], messages=[], tools=[], timeout=12.5)
        self.assertEqual(client.messages.calls[1]["timeout"], 12.5)

    def test_logs_one_line(self):
        with self.assertLogs("bot.llm", "INFO") as cm:
            _call(LLM(FakeClient()), "claude-haiku-5-5")
        self.assertEqual(len(cm.output), 1)
        self.assertIn("llm model=claude-haiku-5-5 in=1000 out=200 cache_read=800 ms=", cm.output[0])


class MeterTagsTest(unittest.TestCase):
    def test_meter_row_has_tags(self):
        import json
        import tempfile
        from pathlib import Path
        from bot import meter
        path = Path(tempfile.mkdtemp()) / "usage.jsonl"
        meter.Meter(path).record(Usage("claude-sonnet-5-5", 1, 2, 0, 0, 5), flow="ask",
                                 tags={"staff": "@sec-lead", "team": "Secretary", "turn": "T1", "span": "chat",
                                       "bad": object(), "prj": None})
        row = json.loads(path.read_text(encoding="utf-8"))
        for k, v in {"staff": "@sec-lead", "team": "Secretary", "turn": "T1", "span": "chat"}.items():
            self.assertEqual(row[k], v)
        self.assertNotIn("bad", row)
        self.assertNotIn("prj", row)


class WebToolTests(unittest.TestCase):
    def test_each_search_costs_a_cent_on_top_of_the_tokens(self):
        base = Usage("claude-sonnet-5-5", 1000, 100, 0, 0, 5)
        searched = Usage("claude-sonnet-5-5", 1000, 100, 0, 0, 5, web_searches=3)
        self.assertAlmostEqual(searched.cost_usd() - base.cost_usd(), 0.03)
        self.assertIsNone(Usage("unknown-model", 1, 1, 0, 0, 5, web_searches=1).cost_usd())

    def test_usage_counts_the_searches_of_the_call(self):
        message = _message()
        message.usage.server_tool_use = SimpleNamespace(web_search_requests=2, web_fetch_requests=1)
        _, usage = _call(LLM(client=FakeClient(message)), "claude-sonnet-5-5")
        self.assertEqual((usage.web_searches, usage.web_fetches), (2, 1))
        for none in (None, SimpleNamespace(web_search_requests=None, web_fetch_requests=None)):
            message.usage.server_tool_use = none
            got = _call(LLM(client=FakeClient(message)), "claude-sonnet-5-5")[1]
            self.assertEqual((got.web_searches, got.web_fetches), (0, 0))
        got = _call(LLM(client=FakeClient()), "claude-sonnet-5-5")[1]
        self.assertEqual((got.web_searches, got.web_fetches), (0, 0))
        fetched = Usage("claude-sonnet-5-5", 1000, 100, 0, 0, 5, web_fetches=4)
        self.assertEqual(fetched.cost_usd(), Usage("claude-sonnet-5-5", 1000, 100, 0, 0, 5).cost_usd())   # tokens only

    def test_the_container_is_sent_only_when_there_is_one(self):
        client = FakeClient()
        llm = LLM(client=client)
        llm.stream(model="claude-sonnet-5-5", system=[{"type": "text", "text": "s"}],
                   messages=[{"role": "user", "content": "hi"}], tools=[], container="cntr_1")
        self.assertEqual(client.beta.messages.calls[-1]["container"], "cntr_1")
        _call(llm, "claude-sonnet-5-5")
        self.assertNotIn("container", client.beta.messages.calls[-1])

    def test_answer_text_joins_a_passage_and_puts_passages_on_lines(self):
        blocks = [{"type": "text", "text": "찾아볼게요. "}, {"type": "server_tool_use", "id": "s", "name": "web_search"},
                  {"type": "web_search_tool_result", "tool_use_id": "s", "content": []},
                  {"type": "text", "text": "시장은 "}, {"type": "text", "text": "1조 원", "citations": [
                      {"type": "web_search_result_location", "url": "https://a.example", "title": " A "}]},
                  {"type": "text", "text": "입니다."}]
        self.assertEqual(answer_text(blocks), "찾아볼게요.\n시장은 1조 원입니다.\n\n출처\n- A <https://a.example>")
        self.assertEqual(answer_text([{"type": "text", "text": "  "}]), "")
        self.assertEqual(cited_sources(blocks), [("https://a.example", "A")])
        self.assertEqual(cited_sources([{"type": "text", "text": "x", "citations": None}]), [])

    def test_sources_past_the_cap_are_counted(self):
        pages = [(f"https://p{i}.example", f"P{i}") for i in range(llm_module.MAX_SOURCES + 2)]
        lines = sources_text(pages).splitlines()
        self.assertEqual(lines[0], "출처")
        self.assertEqual(lines[1], "- P0 <https://p0.example>")
        self.assertEqual(len(lines), 1 + llm_module.MAX_SOURCES + 1)
        self.assertEqual(lines[-1], "- 외 2곳")

    def test_serialize(self):
        out = serialize([
            SimpleNamespace(type="thinking", thinking="hmm"),
            SimpleNamespace(type="text", text="hello"),
            SimpleNamespace(type="tool_use", id="t1", name="grep", input={"q": 1}),
        ])
        self.assertEqual(out, [{"type": "text", "text": "hello"},
                               {"type": "tool_use", "id": "t1", "name": "grep", "input": {"q": 1}}])
        self.assertEqual(serialize("plain"), [{"type": "text", "text": "plain"}])
        self.assertEqual(serialize([{"type": "tool_result", "tool_use_id": "t1", "content": "r"}]),
                         [{"type": "tool_result", "tool_use_id": "t1", "content": "r"}])

    def test_serialize_drops_the_web_blocks_and_keeps_the_cited_pages(self):
        out = serialize([text("찾아볼게요."), server("server_tool_use"), server("web_search_tool_result"),
                         text("시장은 "), cited("1조 원입니다.", ("https://a.example", "A"))])
        self.assertEqual(out, [{"type": "text", "text": "찾아볼게요."},
                               {"type": "text", "text": "시장은 1조 원입니다.\n\n출처\n- A <https://a.example>"}])


if __name__ == "__main__":
    unittest.main()
