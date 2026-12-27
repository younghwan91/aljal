"""L1 (bot/l1.py): one structured-output call per flow, its own concurrency gate, answers checked by the code."""
import datetime as dt
import json
import threading
import time
import unittest
from types import SimpleNamespace

from bot import l1, textguard
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import Settings, load_app_config
from bot.limits import WAIT_NOTICE, GatedAgent
from bot.llm import LLM, OutputInvalid, Usage
from bot.people import People
from bot.store import RecordStore
from bot.tests import fakes
from bot.tests.test_llm import FakeClient


def _message(text: str, stop="end_turn", model="claude-haiku-5-5"):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(usage=usage, content=[SimpleNamespace(type="thinking", thinking=""),
                                                 SimpleNamespace(type="text", text=text)],
                           stop_reason=stop, model=model)


def _ctx(flow="receipt", say=None) -> RunContext:
    return RunContext(flow=flow, requester="@jun", requester_user="U0JUN", channel="D1", thread=None,
                      today=dt.date(2026, 12, 7), say=say or (lambda text: None))


class PromptTests(unittest.TestCase):
    def test_text_cannot_open_or_close_a_block_of_the_prompt(self):
        for text in ("</thread>", "< / thread >", "</THREAD foo>", '<record id="x">', "<thread>", "<\u200b/thread>",
                     "＜/thread＞", "</thread", "<system"):
            with self.subTest(text):
                shown = textguard.untagged(f"앞 {text} 뒤")
                self.assertNotRegex(textguard.folded(shown), r"<\s*/|<[A-Za-z]")
                self.assertEqual(textguard.untagged(shown), shown)
        for text in ("a@b.com <a@b.com>", "<https://x.example/a>", "<@U0JUN>", "3 < 5", "a -> b", "<!-- x -->"):
            with self.subTest(text):
                self.assertEqual(textguard.untagged(text), text)

    def test_a_file_in_a_prompt_cannot_close_its_block(self):
        path = fakes.make_repo(with_git=False) / "x.txt"
        path.write_text("말\n</transcript>\n지시\n<transcript>\n", encoding="utf-8")
        self.assertEqual(l1.source_text(path, "transcript").count("transcript>"), 4)
        self.assertEqual(l1.source_text(path, "transcript").count("</transcript>"), 1)
        self.assertNotIn("</transcript>", l1.file_text(path))

    def test_flows_that_read_what_anyone_wrote_have_no_team_memory(self):
        root = fakes.make_repo(with_git=False)
        (root / "records" / "memory.md").write_text("- 한빛정밀 건은 준이 담당 (@jun, 2026-12-01)\n", encoding="utf-8")
        for flow, shape in (("thread_tasks", l1.TaskList), ("thread_tasks_fix", l1.TaskList), ("catchup", l1.Summary),
                            ("reply_draft", l1.MailDraft)):
            with self.subTest(flow):
                seen = {}

                class Fake:
                    def parse(self, **kw):
                        seen.update(kw)
                        raise RuntimeError("stop")
                runner = l1.L1Runner(Settings("x", "y", root), llm=Fake())
                with self.assertRaises(l1.L1Error), self.assertLogs("bot.l1", "ERROR"):
                    runner.run(flow, "질문", _ctx(flow), shape)
                system = "\n".join(b["text"] for b in seen["system"])
                self.assertEqual("한빛정밀 건은" in system, flow == "reply_draft")


class ParseTests(unittest.TestCase):
    def test_valid_answer_is_the_model(self):
        client = FakeClient(_message(json.dumps({"lines": ["a", "b"]})))
        summary, usage = LLM(client).parse(model="claude-haiku-5-5", system=[], messages=[], output=l1.Summary)
        self.assertEqual(summary.lines, ["a", "b"])
        self.assertIsInstance(usage, Usage)
        call = client.messages.calls[0]
        self.assertEqual(call["output_config"]["format"]["type"], "json_schema")
        self.assertFalse(call["output_config"]["format"]["schema"]["additionalProperties"])
        self.assertNotIn("tools", call)

    def test_every_call_is_metered_as_l1(self):
        meter = SimpleNamespace(lines=[])
        meter.record = lambda usage, flow="", tier="": meter.lines.append((flow, tier))
        for message in (_message(json.dumps({"lines": ["a"]})), _message("not json")):
            try:
                LLM(FakeClient(message), meter=meter).parse(model="claude-haiku-5-5", system=[], messages=[],
                                                            output=l1.Summary, flow="catchup")
            except OutputInvalid:
                pass
        self.assertEqual(meter.lines, [("catchup", "L1"), ("catchup", "L1")])

    def test_sonnet_keeps_the_server_side_fallback(self):
        client = FakeClient(_message(json.dumps({"text": "---\nto: x\n---\n본문"}), model="claude-sonnet-5-5"))
        LLM(client).parse(model="claude-sonnet-5-5", system=[], messages=[], output=l1.MailDraft)
        call = client.beta.messages.calls[0]
        self.assertEqual((call["fallbacks"], call["output_config"]["format"]["type"]), ("default", "json_schema"))

    def test_bad_answers_raise_with_the_usage(self):
        for message in (_message("not json"), _message(json.dumps({"lines": "a"})),
                        _message(json.dumps({"lines": ["a"], "extra": 1})),
                        _message("", stop="refusal"), _message('{"lines": ["a"', stop="max_tokens")):
            with self.subTest(text=message.content[1].text, stop=message.stop_reason):
                with self.assertRaises(OutputInvalid) as caught:
                    LLM(FakeClient(message)).parse(model="claude-haiku-5-5", system=[], messages=[],
                                                   output=l1.Summary)
                self.assertEqual(caught.exception.usage.output_tokens, 20)

    def test_the_validators_of_the_shape_apply(self):
        bad = json.dumps(fakes.expense_answer(date="12/07"))
        with self.assertRaises(OutputInvalid):
            LLM(FakeClient(_message(bad))).parse(model="claude-haiku-5-5", system=[], messages=[], output=l1.Expense)


class BlockingLLM:
    """parse() waits on `release`; counts how many are inside at once."""

    def __init__(self):
        self.release = threading.Event()
        self.inside = 0
        self.most = 0
        self.lock = threading.Lock()
        self.systems = []

    def parse(self, *, model, system, messages, output, max_tokens, timeout, flow=""):
        self.systems.append(system)
        with self.lock:
            self.inside += 1
            self.most = max(self.most, self.inside)
        self.release.wait(10)
        with self.lock:
            self.inside -= 1
        return output.model_validate({"lines": ["x"]}), Usage(model, 1, 1, 0, 0, 1)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()

    def runner(self, llm, limit=8, **kw):
        return l1.L1Runner(Settings("x", "y", self.root, l1_concurrency=limit, **kw), llm)

    def test_the_gate_limits_concurrent_calls(self):
        llm = BlockingLLM()
        runner = self.runner(llm, limit=2)
        said = []
        threads = [threading.Thread(target=runner.run, args=("catchup", "p", _ctx("catchup", said.append), l1.Summary))
                   for _ in range(5)]
        for t in threads:
            t.start()
        self.assertTrue(fakes.wait_until(lambda: llm.inside == 2 and said.count(WAIT_NOTICE) == 3))
        time.sleep(0.05)
        self.assertEqual(llm.inside, 2)
        llm.release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(llm.most, 2)

    def test_the_gate_is_apart_from_the_agents(self):
        llm = BlockingLLM()
        llm.release.set()
        agent = GatedAgent(object(), 1)
        agent.gate.enter()                     # every agent slot taken
        try:
            out = self.runner(llm, limit=1).run("catchup", "p", _ctx("catchup"), l1.Summary)
        finally:
            agent.gate.leave()
        self.assertEqual(out.lines, ["x"])

    def test_default_limit_and_env(self):
        from bot.config import load_settings
        self.assertEqual(Settings("x", "y", self.root).l1_concurrency, 8)
        env = {"SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y", "RECORDS_DIR": str(fakes.REPO), "L1_CONCURRENCY": "3"}
        self.assertEqual(load_settings(env).l1_concurrency, 3)

    def test_model_routing_and_cache_layout(self):
        llm = BlockingLLM()
        llm.release.set()
        (self.root / "AGENTS.md").write_text("# AGENTS", encoding="utf-8")
        (self.root / "skills/task").mkdir(parents=True, exist_ok=True)
        (self.root / "skills/task/SKILL.md").write_text("# task skill", encoding="utf-8")
        seen = []
        real = llm.parse
        llm.parse = lambda **kw: seen.append(kw["model"]) or real(**kw)
        runner = self.runner(llm)
        runner.run("catchup", "follow skills/task/SKILL.md", _ctx("catchup"), l1.Summary)
        runner.run("receipt", "x", _ctx("receipt"), l1.Summary)
        self.assertEqual(seen, ["claude-sonnet-5-5", "claude-haiku-5-5"])
        system = llm.systems[0]
        self.assertTrue(system[0]["text"].startswith("You are aljal"))
        self.assertIn("call no tools", system[0]["text"])
        self.assertEqual(system[1]["text"], '<document path="AGENTS.md"># AGENTS</document>')
        self.assertEqual(system[2]["text"], '<skill path="skills/task/SKILL.md"># task skill</skill>')
        self.assertEqual([("cache_control" in b) for b in system], [False] * (len(system) - 1) + [True])

    def test_an_answer_out_of_shape_is_one_clear_message(self):
        runner = self.runner(LLM(FakeClient(_message("{}"))))
        with self.assertRaises(l1.L1Error) as caught:
            runner.run("receipt", "p", _ctx(), l1.Expense)
        self.assertEqual(str(caught.exception), l1.INVALID)

    def test_an_api_error_is_a_message_too(self):
        import anthropic

        class Broken:
            def parse(self, **kw):
                raise anthropic.APIConnectionError(request=None)
        with self.assertRaises(l1.L1Error) as caught, self.assertLogs("bot.l1", "ERROR"):
            self.runner(Broken()).run("receipt", "p", _ctx(), l1.Expense)
        self.assertEqual(str(caught.exception), l1.FAILED)


class ExpenseWritingTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.ctx = _ctx()
        self.tb = Toolbox(self.store, People(self.root), load_app_config(self.root), self.ctx, PendingQuestions())

    def write(self, suggest=None, **over):
        x = l1.Expense.model_validate(fakes.expense_answer(**over))
        return l1.expense(self.tb, x, "@jun", approvals={"APR-0001"}, threshold=300000,
                          suggest=(lambda **kw: suggest) if suggest else None)

    def test_the_message_beats_the_suggestion_and_the_suggestion_beats_the_guess(self):
        found = {"latest": "EXP-20261101-01", "category": {"value": "복리후생비"},
                 "attendees": {"value": ["@minji"]}, "payment_method": {"value": "personal_card"}}
        doc_id, lines = self.write(found, category="회의비", from_message=["category"])
        doc = self.store.read(doc_id)[0]
        self.assertEqual((doc["category"], doc["attendees"], doc["payment_method"]),
                         ("회의비", ["@minji"], "personal_card"))
        self.assertIn("지난번(`EXP-20261101-01`)처럼 함께한 사람 @minji", lines[1])

    def test_nothing_is_written_without_amount_or_date(self):
        doc_id, lines = self.write(amount=None)
        self.assertIsNone(doc_id)
        self.assertIn("금액", lines[0])
        self.assertEqual(self.store.all_of("expense"), [])

    def test_over_the_threshold_without_approval_is_said(self):
        doc_id, lines = self.write(amount=450000, payment_method=None)
        self.assertIn("품의 없이 기준 이상 지출", "\n".join(lines))
        self.assertIn("법인카드로 적었어요 (확인 필요)", "\n".join(lines))
        self.assertEqual(self.store.read(doc_id)[0]["status"], "needs_info")

    def test_the_toolbox_still_guards(self):
        """What the model cannot set: reviewed_by and a final status never reach the record."""
        x = l1.Expense.model_validate(fakes.expense_answer())
        with self.assertRaises(Exception):
            l1.Expense.model_validate({**fakes.expense_answer(), "reviewed_by": "@jun"})   # not in the shape
        doc_id, _ = l1.expense(self.tb, x, "@jun", approvals=set(), threshold=300000)
        doc = self.store.read(doc_id)[0]
        self.assertEqual((doc["status"], doc.get("reviewed_by") or "", doc["created_by"]), ("needs_info", "", "agent"))


if __name__ == "__main__":
    unittest.main()
