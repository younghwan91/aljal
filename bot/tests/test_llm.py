import unittest
from types import SimpleNamespace

from bot.llm import LLM, Usage, system_blocks


def _message(inp=1000, out=200, read=800, write=0):
    usage = SimpleNamespace(
        input_tokens=inp, output_tokens=out,
        cache_read_input_tokens=read, cache_creation_input_tokens=write,
    )
    return SimpleNamespace(usage=usage, content=[], stop_reason="end_turn")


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


class SystemBlocksTest(unittest.TestCase):
    def test_system_blocks_order_and_single_breakpoint(self):
        blocks = system_blocks("RULES", [("skills/a/SKILL.md", "A body")], "MEM")
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0]["text"], "RULES")
        self.assertEqual(blocks[1]["text"], '<skill path="skills/a/SKILL.md">A body</skill>')
        self.assertEqual(blocks[2]["text"], "MEM")
        self.assertEqual([("cache_control" in b) for b in blocks], [False, False, True])
        self.assertEqual(blocks[2]["cache_control"], {"type": "ephemeral"})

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

    def test_logs_one_line(self):
        with self.assertLogs("bot.llm", "INFO") as cm:
            _call(LLM(FakeClient()), "claude-haiku-5-5")
        self.assertEqual(len(cm.output), 1)
        self.assertIn("llm model=claude-haiku-5-5 in=1000 out=200 cache_read=800 ms=", cm.output[0])


if __name__ == "__main__":
    unittest.main()
