"""Bursts and very long answers through the Discord adapter, against a fake that enforces Discord's limits."""
import concurrent.futures
import re
import unittest

from bot import discord_adapter
from bot.messenger import Persona
from bot.tests import fake_discord as fd

CHANNEL, THREADS = "300000000000000050", ("300000000000000061", "300000000000000062")
ROBIN = Persona("Robin (Secretary · Lead)")
MARK = 0x4E00


def answer(n: int) -> str:
    """A long answer: Korean, emoji (one code point and several), a code block, one unbroken line, a crowd ping."""
    korean = "\n".join(f"[{n}] {i}번 항목: 견적서를 금요일까지 보냅니다 👩‍👩‍👧‍👦🧾" for i in range(60))
    code = "\n".join(f"[{n}] total += row[{i}]  # 합계" for i in range(150))
    unbroken = (chr(MARK + n) + "😀") * 2600   # no line break to cut at; each piece still says whose it is
    return f"@everyone [{n}] 정리했어요.\n{korean}\n```python\n{code}\n```\n{unbroken}\n[{n}] 끝"


def whose(content: str) -> int:
    found = re.search(r"\[(\d+)\]", content)
    return int(found.group(1)) if found else next(ord(c) - MARK for c in content if MARK <= ord(c) < MARK + 100)


def bare(text: str) -> str:
    """The text without what splitting may add or drop: fence lines and line breaks."""
    return "".join(line for line in text.split("\n") if not line.startswith("```"))


class BurstTests(unittest.TestCase):
    def setUp(self):
        self.loop = fd.LoopThread()
        self.addCleanup(self.loop.stop)
        self.client = fd.FakeClient()
        self.messenger = discord_adapter.DiscordMessenger(self.client, lib=fd.LIB, timeout=20)
        self.messenger.bind(self.loop.loop, "700000000000000001")

    def burst(self, send, count: int = 24):
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            for f in [pool.submit(send, n) for n in range(count)]:
                f.result(30)

    def check(self, messages):
        """Every answer arrived whole, in order and in one run of messages; nothing over a limit; no pings."""
        self.assertEqual(self.client.pings, [])
        self.assertTrue(all(len(m.content) <= 2000 for m in messages))
        runs: dict[int, list] = {}
        order = []
        for m in messages:
            n = whose(m.content)
            if not order or order[-1] != n:
                order.append(n)
            runs.setdefault(n, []).append(m.content)
        self.assertEqual(len(order), len(runs), "two answers' pieces were interleaved")
        for n, parts in runs.items():
            self.assertEqual(bare("\n".join(parts)), bare(answer(n)))
            self.assertTrue(all(p.count("```") % 2 == 0 for p in parts))

    def test_a_burst_of_long_bot_answers_into_one_channel(self):
        self.burst(lambda n: self.messenger.post(CHANNEL, answer(n)))
        self.check(self.client.sent)

    def test_a_burst_of_long_staff_answers_into_threads(self):
        self.burst(lambda n: self.messenger.post_as(CHANNEL, ROBIN, answer(n), thread=THREADS[n % 2]))
        self.assertEqual(len(self.client.created_webhooks), 1)
        for thread in THREADS:
            self.check([m for m in self.client.webhook_sends if m.thread.id == int(thread)])


if __name__ == "__main__":
    unittest.main()
