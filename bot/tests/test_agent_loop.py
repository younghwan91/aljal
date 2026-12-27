import base64
import datetime as dt
import io
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2 as httpx
from PIL import Image

from bot import agent, team_memory
from bot.agent import AgentRunner, PendingQuestions, RunContext, first_message, skill_paths
from bot.config import Settings, load_app_config
from bot.llm import Usage, count_breakpoints
from bot.people import People
from bot.store import RecordStore
from bot.tests import fakes

SONNET = "claude-sonnet-5-5"


def text(t: str):
    return SimpleNamespace(type="text", text=t)


def tool_use(id_: str, name: str, args: dict):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=args)


def reply(*content, stop="end_turn", model=SONNET):
    return SimpleNamespace(content=list(content), stop_reason=stop, model=model)


def usage(inp=100, out=10, model=SONNET):
    return Usage(model, inp, out, 0, 0, 5)


def web(searches=0, fetches=0):
    """The usage of a call whose web tools searched and read pages this often."""
    return Usage(SONNET, 100, 10, 0, 0, 5, web_searches=searches, web_fetches=fetches)


def image_bytes(size=(20, 10), fmt="PNG", noise=False) -> bytes:
    img = (Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3)) if noise
           else Image.new("RGB", size, (200, 30, 30)))
    out = io.BytesIO()
    img.save(out, fmt)
    return out.getvalue()


def sent_image(block: dict) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(block["source"]["data"])))


class FakeLLM:
    """Returns queued (message, usage) pairs; records what each call was given."""

    def __init__(self, *responses, repeat=None, sleep=0.0, error=None):
        self.responses = list(responses)
        self.repeat = repeat
        self.sleep = sleep
        self.error = error
        self.calls = []

    def stream(self, *, model, system, messages, tools, max_tokens=16000, timeout=None, on_text=None, on_tool=None,
               flow="", tier="", tags=None, output_config=None, container=None):
        self.calls.append({"model": model, "system": system, "messages": list(messages), "tools": tools,
                           "timeout": timeout, "flow": flow, "tier": tier, "tags": tags,
                           "output_config": output_config, "container": container})
        if self.error:
            raise self.error
        if self.sleep:
            time.sleep(self.sleep)
        if self.responses:
            return self.responses.pop(0)
        return self.repeat


def cited(t: str, *pages):
    """A text block citing web pages (url, title), as web_search answers come."""
    return SimpleNamespace(type="text", text=t, citations=[
        SimpleNamespace(type="web_search_result_location", url=url, title=title, cited_text="…") for url, title in pages])


def server(kind: str, id_: str = "srv_1"):
    """A web tool's block in an answer (server_tool_use or its result), as the API returns them."""
    if kind == "server_tool_use":
        return SimpleNamespace(type=kind, id=id_, name="web_search", input={"query": "협업툴 시장 규모"})
    return SimpleNamespace(type=kind, tool_use_id=id_, content=[{"type": "web_search_result", "url": "https://a.example",
                                                                 "encrypted_content": "x" * 50}])


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        (self.root / "skills" / "receipt").mkdir(parents=True)
        (self.root / "skills" / "receipt" / "SKILL.md").write_text("# 영수증 스킬 본문", encoding="utf-8")

    def runner(self, llm, **settings) -> AgentRunner:
        s = Settings("x", "y", self.root, model=SONNET, **settings)
        return AgentRunner(s, RecordStore(self.root), People(self.root), lambda: load_app_config(self.root),
                           PendingQuestions(), llm=llm)

    def ctx(self, flow="ask", **kw) -> RunContext:
        return RunContext(flow=flow, requester="@jun", requester_user="U0JUN", channel="D1", thread=None,
                          today=dt.date(2026, 12, 14), private=True, **kw)

    def test_a_refused_answer_is_neither_shown_nor_kept(self):
        """What was written before the API refused is not the answer: only the reason is said, and the messages
        (which staff history stores) do not hold it."""
        partial = "절반만 쓴 답"
        refused = (reply(text(partial), stop="refusal"), usage())
        looked = (reply(text("찾아볼게요"), tool_use("tu_1", "search", {"query": "노트북"}), stop="tool_use"), usage())
        paused = (reply(text("찾는 중"), server("server_tool_use"), stop="pause_turn"), usage())
        reason = f"(끝까지 처리하지 못했어요: {agent.STOP_REASONS['refusal']})"
        for name, script, roles in (("at once", [refused], ["user"]),
                                    ("after a tool", [looked, refused], ["user", "assistant", "user"]),
                                    ("after a pause", [paused, refused], ["user"])):
            with self.subTest(name):
                messages = [first_message("p", self.ctx(), self.root)]
                res = self.runner(FakeLLM(*script)).loop(
                    system=[], tools=[], messages=messages, ctx=self.ctx(), model=SONNET,
                    call=lambda n, a: ("[]", False), deadline=time.monotonic() + 30)
                self.assertEqual((res.stop, res.text), ("refusal", ""))
                self.assertEqual([m["role"] for m in messages], roles)
                self.assertNotIn(partial, str(messages))
                out = self.runner(FakeLLM(*script)).run("p", self.ctx())
                self.assertEqual((out.ok, out.text), (False, reason))

    def test_tool_use_then_end_turn(self):
        first = reply(text("찾아볼게요"), tool_use("tu_1", "search", {"query": "노트북"}), stop="tool_use")
        llm = FakeLLM((first, usage()), (reply(text("끝났어요")), usage()))
        out = self.runner(llm).run("노트북 산 적 있어?", self.ctx())
        self.assertTrue(out.ok)
        self.assertEqual(out.text, "끝났어요")
        self.assertEqual(len(llm.calls), 2)
        msgs = llm.calls[1]["messages"]
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[1], {"role": "assistant", "content": first.content})
        self.assertIs(msgs[1]["content"][0], first.content[0])          # appended unchanged
        self.assertEqual(msgs[2]["role"], "user")
        (result,) = msgs[2]["content"]
        self.assertEqual(result["type"], "tool_result")
        self.assertEqual(result["tool_use_id"], "tu_1")
        self.assertIn("search", result["content"])                       # the fake repo has no search.py
        self.assertTrue(result["is_error"])
        self.assertIs(llm.calls[0]["system"], llm.calls[1]["system"])    # built once per run
        self.assertEqual([t["name"] for t in llm.calls[0]["tools"]][:3], ["read_file", "glob", "grep"])

    def test_all_tool_results_in_one_user_message_in_order(self):
        first = reply(tool_use("a", "glob", {"pattern": "records/**/*.md"}),
                      tool_use("b", "read_file", {"path": "aljal.toml"}), stop="tool_use")
        llm = FakeLLM((first, usage()), (reply(text("ok")), usage()))
        self.runner(llm).run("p", self.ctx())
        results = llm.calls[1]["messages"][2]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["a", "b"])
        self.assertIn("INV-PEOPLE.md", results[0]["content"])
        self.assertFalse(results[1]["is_error"])

    def test_non_object_tool_input_is_an_error_and_the_run_continues(self):
        first = reply(tool_use("a", "search", "노트북"), tool_use("b", "glob", ["*.toml"]),
                      tool_use("c", "glob", None), stop="tool_use")
        llm = FakeLLM((first, usage()), (reply(text("다시 할게요")), usage()))
        out = self.runner(llm).run("p", self.ctx())
        self.assertTrue(out.ok)
        self.assertEqual(out.text, "다시 할게요")
        results = llm.calls[1]["messages"][2]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["a", "b", "c"])
        for r in results:
            self.assertTrue(r["is_error"])
            self.assertIn("JSON object", r["content"])

    def test_pause_turn_continues_without_a_user_message_and_is_one_answer(self):
        paused = reply(text("찾아볼게요."), server("server_tool_use"), stop="pause_turn")
        rest = reply(server("web_search_tool_result"), text("다 했어요"))
        llm = FakeLLM((paused, usage()), (rest, usage()))
        res = self.runner(llm).loop(system=[{"type": "text", "text": "s"}], tools=[],
                                    messages=[{"role": "user", "content": [{"type": "text", "text": "p"}]}],
                                    ctx=self.ctx(), model=SONNET, call=lambda name, raw: ("", False),
                                    deadline=time.monotonic() + 60)
        self.assertEqual(res.text, "찾아볼게요.\n다 했어요")
        self.assertEqual([m["role"] for m in llm.calls[1]["messages"]], ["user", "assistant"])
        self.assertEqual([m["role"] for m in res.messages], ["user", "assistant"])   # the rest joins the paused one
        self.assertEqual(res.messages[1]["content"], [*paused.content, *rest.content])

    def test_a_web_answer_joins_its_cited_pieces_and_lists_the_pages(self):
        answer = reply(text("찾아볼게요."), server("server_tool_use"), server("web_search_tool_result"),
                       text("국내 협업툴 시장은 "), cited("2025년 1조 원", ("https://a.example/m", "A 리포트")),
                       text("이고, "), cited("해마다 12% 큽니다.", ("https://b.example", ""),
                                            ("https://a.example/m", "A 리포트")))
        out = self.runner(FakeLLM((answer, usage()))).run("p", self.ctx())
        self.assertEqual(out.text, "찾아볼게요.\n국내 협업툴 시장은 2025년 1조 원이고, 해마다 12% 큽니다.\n\n"
                                   "출처\n- A 리포트 <https://a.example/m>\n- <https://b.example>")

    def test_the_web_tools_container_goes_to_every_later_call(self):
        paused = reply(server("server_tool_use"), stop="pause_turn")
        paused.container = SimpleNamespace(id="cntr_1", expires_at="2026-12-14T10:00:00Z")
        then = reply(server("web_search_tool_result"), tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        llm = FakeLLM((paused, usage()), (then, usage()), (reply(text("다 했어요")), usage()))
        out = self.runner(llm).run("p", self.ctx())
        self.assertEqual(out.text, "다 했어요")
        self.assertEqual([c["container"] for c in llm.calls], [None, "cntr_1", "cntr_1"])   # kept when not repeated

    def test_the_answer_comes_from_this_run_never_from_older_history(self):
        history = [{"role": "user", "content": [{"type": "text", "text": "예전 질문"}]},
                   {"role": "assistant", "content": [{"type": "text", "text": "예전 답"}]},
                   {"role": "user", "content": [{"type": "text", "text": "새 질문"}]}]
        res = self.runner(FakeLLM((reply(stop="end_turn"), usage()))).loop(
            system=[{"type": "text", "text": "s"}], tools=[], messages=history, ctx=self.ctx(), model=SONNET,
            call=lambda name, raw: ("", False), deadline=time.monotonic() + 60)
        self.assertEqual(res.text, "")
        self.assertEqual(agent.reply_text(res), agent.EMPTY)

    def test_skill_preloaded_in_system(self):
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("Follow skills/receipt/SKILL.md (its text is in your instructions).",
                             self.ctx("receipt"))
        system = llm.calls[0]["system"]
        self.assertTrue(any('<skill path="skills/receipt/SKILL.md"># 영수증 스킬 본문</skill>' == b["text"]
                            for b in system))
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("회의 언제야?", self.ctx("ask"))
        self.assertFalse(any("<skill path=" in b["text"] for b in llm.calls[0]["system"]))
        self.assertEqual(len(llm.calls[0]["system"]), 1)

    def test_skill_paths(self):
        prompt = ("Follow skills/invoice/SKILL.md and skills/receipt/SKILL.md; again skills/receipt/SKILL.md "
                  "and skills/../x/SKILL.md")
        self.assertEqual(skill_paths(prompt), ["skills/invoice/SKILL.md", "skills/receipt/SKILL.md"])

    def test_missing_skill_file_is_skipped(self):
        llm = FakeLLM((reply(text("ok")), usage()))
        with self.assertLogs("bot.agent", "WARNING"):
            self.runner(llm).run("Follow skills/nope/SKILL.md", self.ctx())
        self.assertEqual(len(llm.calls[0]["system"]), 1)

    def test_memory_in_system_before_breakpoint(self):
        (self.root / team_memory.PATH).write_text(
            "# 팀 기억\n\n- 한빛정밀 건은 @jun이 담당 (@minji, 2026-12-08)\n", encoding="utf-8")
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("Follow skills/receipt/SKILL.md", self.ctx("receipt"))
        system = llm.calls[0]["system"]
        self.assertEqual(len(system), 3)                     # rules, skill, memory
        self.assertIn("The bot's code enforces", system[0]["text"])
        self.assertIn("<team_memory>", system[-1]["text"])
        self.assertIn("한빛정밀 건은 @jun이 담당", system[-1]["text"])
        self.assertEqual(system[-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(sum("cache_control" in b for b in system), 1)
        first = llm.calls[0]["messages"][0]
        self.assertNotIn("team_memory", str(first))           # the request comes after the breakpoint

    def test_request_is_in_the_first_user_message_not_the_system(self):
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("@jun wrote on 2026-12-14: 회의 언제야?", self.ctx())
        self.assertEqual(llm.calls[0]["messages"][0],
                         {"role": "user", "content": [{"type": "text",
                                                       "text": "@jun wrote on 2026-12-14: 회의 언제야?",
                                                       "cache_control": {"type": "ephemeral"}}]})
        self.assertNotIn("2026-12-14", " ".join(b["text"] for b in llm.calls[0]["system"]))

    def attach(self, name: str, data: bytes) -> str:
        rel = f"attachments/receipts/2026/12/{name}"
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_bytes(data)
        return rel

    def test_receipt_image_sent_as_block(self):
        jpeg = image_bytes(fmt="JPEG")
        rel = self.attach("r.JPG", jpeg)
        msg = first_message("영수증이에요", self.ctx("receipt", attachment=rel), self.root)
        image, prompt = msg["content"]
        self.assertEqual(image, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                              "data": base64.b64encode(jpeg).decode()}})
        self.assertEqual(prompt, {"type": "text", "text": "영수증이에요"})
        for ext, fmt, media in ((".png", "PNG", "image/png"), (".gif", "GIF", "image/gif"),
                                (".webp", "WEBP", "image/webp"), (".jpeg", "JPEG", "image/jpeg")):
            data = image_bytes(fmt=fmt)
            rel = self.attach("r" + ext, data)
            block = first_message("p", self.ctx(attachment=rel), self.root)["content"][0]
            self.assertEqual(block["source"]["media_type"], media)
            self.assertEqual(base64.b64decode(block["source"]["data"]), data)     # small: sent as is

    def test_heic_not_sent(self):
        rel = self.attach("r.heic", b"heic")
        msg = first_message("영수증이에요", self.ctx("receipt", attachment=rel), self.root)
        (only,) = msg["content"]
        self.assertEqual(only["type"], "text")
        self.assertTrue(only["text"].startswith("영수증이에요"))
        self.assertIn("The attached file could not be attached; ask the person to resend it as JPG or PNG.",
                      only["text"])

    def test_unreadable_image_not_sent(self):
        rel = self.attach("broken.jpg", b"\xff\xd8 not really a jpeg")
        (only,) = first_message("p", self.ctx(attachment=rel), self.root)["content"]
        self.assertIn("resend it as JPG or PNG", only["text"])

    def test_large_photo_is_downscaled_and_sent(self):
        data = image_bytes((1300, 1200), noise=True)            # ~4.5 MB raw: over 5 MB once base64-encoded
        self.assertGreater(len(data), 4_400_000)
        self.assertGreater(len(base64.b64encode(data)), agent.MAX_IMAGE_BYTES)
        rel = self.attach("big.png", data)
        block, _ = first_message("p", self.ctx(attachment=rel), self.root)["content"]
        self.assertEqual(block["source"]["media_type"], "image/jpeg")
        self.assertLessEqual(len(block["source"]["data"]), agent.MAX_IMAGE_BYTES)
        self.assertEqual(sent_image(block).format, "JPEG")
        self.assertEqual((self.root / rel).read_bytes(), data)  # the file on disk is untouched

    def test_long_edge_capped_at_1568(self):
        data = image_bytes((3000, 4000), fmt="JPEG")
        rel = self.attach("tall.jpg", data)
        block, _ = first_message("p", self.ctx(attachment=rel), self.root)["content"]
        self.assertEqual(sent_image(block).size, (1176, 1568))
        self.assertEqual(block["source"]["media_type"], "image/jpeg")
        self.assertEqual((self.root / rel).read_bytes(), data)

    def test_pdf_sent_as_document(self):
        rel = self.attach("inv.pdf", b"%PDF-1.4")
        doc, prompt = first_message("인보이스", self.ctx("invoice", attachment=rel), self.root)["content"]
        self.assertEqual(doc, {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                               "data": base64.b64encode(b"%PDF-1.4").decode()}})
        self.assertEqual(prompt["text"], "인보이스")

    def test_pdf_limit_is_on_the_encoded_size(self):
        with mock.patch.object(agent, "MAX_PDF_BYTES", 8):
            rel = self.attach("six.pdf", b"%PDF-1")              # 6 bytes -> 8 encoded: fits
            self.assertEqual(first_message("p", self.ctx(attachment=rel), self.root)["content"][0]["type"],
                             "document")
            rel = self.attach("seven.pdf", b"%PDF-1.")           # 7 bytes -> 12 encoded: too large
            (only,) = first_message("p", self.ctx(attachment=rel), self.root)["content"]
        self.assertIn("The attached PDF could not be attached", only["text"])
        self.assertNotIn("JPG or PNG", only["text"])

    def test_missing_pdf_message(self):
        (only,) = first_message("p", self.ctx(attachment="attachments/invoices/gone.pdf"), self.root)["content"]
        self.assertIn("The attached PDF could not be attached", only["text"])

    def test_text_attachment_is_not_attached(self):
        rel = self.attach("meeting.txt", "민지: 안녕하세요".encode())
        self.assertEqual(first_message("녹취", self.ctx("transcript", attachment=rel), self.root),
                         {"role": "user", "content": [{"type": "text", "text": "녹취"}]})

    def test_max_turns_stops(self):
        loop = reply(tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        llm = FakeLLM(repeat=(loop, usage()))
        out = self.runner(llm, max_turns=3).run("p", self.ctx())
        self.assertEqual(len(llm.calls), 3)
        self.assertFalse(out.ok)
        self.assertIn("끝까지 처리하지 못했어요", out.text)

    def test_stop_reasons_reported(self):
        for reason in ("max_tokens", "refusal"):
            llm = FakeLLM((reply(text("일부만"), stop=reason), usage()))
            out = self.runner(llm).run("p", self.ctx())
            self.assertFalse(out.ok)
            self.assertEqual("일부만" in out.text, reason != "refusal")   # a refused answer is dropped
            self.assertIn(f"끝까지 처리하지 못했어요: {agent.STOP_REASONS[reason]}", out.text)
        llm = FakeLLM((reply(text("일부만"), stop="stop_sequence"), usage()))
        self.assertIn("끝까지 처리하지 못했어요: stop_sequence", self.runner(llm).run("p", self.ctx()).text)

    def test_api_error_message(self):
        err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
        llm = FakeLLM(error=err)
        ctx = self.ctx(created=["EXP-20261214-01"])
        with self.assertLogs("bot.agent", "ERROR"):
            out = self.runner(llm).run("p", ctx)
        self.assertFalse(out.ok)
        self.assertEqual(out.text, "처리하다가 문제가 생겼어요. 잠시 뒤에 다시 해 주세요." + agent.saved_note(ctx))
        self.assertEqual(out.created, ["EXP-20261214-01"])

    def test_timeout(self):
        loop = reply(tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        llm = FakeLLM(repeat=(loop, usage()), sleep=1.1)
        start = time.monotonic()
        with self.assertLogs("bot.agent", "ERROR"):
            out = self.runner(llm, agent_timeout=1).run("p", self.ctx())
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(len(llm.calls), 1)
        self.assertLessEqual(llm.calls[0]["timeout"], 1)
        self.assertFalse(out.ok)
        self.assertIn("시간이 너무 오래 걸려서 멈췄어요", out.text)

    def test_timeout_raised_by_the_sdk(self):
        err = anthropic.APITimeoutError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
        with self.assertLogs("bot.agent", "ERROR"):
            out = self.runner(FakeLLM(error=err)).run("p", self.ctx())
        self.assertIn("시간이 너무 오래 걸려서 멈췄어요", out.text)

    def test_cost_sums_usage(self):
        first = reply(tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        llm = FakeLLM((first, usage(1000, 100)), (reply(text("ok")), usage(2000, 200)))
        out = self.runner(llm).run("p", self.ctx())
        self.assertAlmostEqual(out.cost_usd, usage(1000, 100).cost_usd() + usage(2000, 200).cost_usd())
        llm = FakeLLM((first, usage()), (reply(text("ok")), usage(model="gpt-x")))
        self.assertIsNone(self.runner(llm).run("p", self.ctx()).cost_usd)

    def test_an_empty_answer_with_nothing_made_is_a_failure(self):
        looked = reply(tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        for name, answers in {"at once": [], "blank": [reply(text(" \n"))], "after looking": [looked]}.items():
            with self.subTest(name):
                llm = FakeLLM(*[(m, usage()) for m in answers], (reply(stop="end_turn"), usage()))
                out = self.runner(llm).run("p", self.ctx())
                self.assertEqual((out.ok, out.text), (False, agent.EMPTY))
                self.assertIn("다시", out.text)

    def test_an_empty_answer_after_something_was_made_is_a_success(self):
        made = reply(tool_use("t", "write_draft", {"kind": "doc", "source": "slack", "text": "초안"}), stop="tool_use")
        with mock.patch.object(agent, "call_tool", return_value=("saved", False)):
            out = self.runner(FakeLLM((made, usage()), (reply(stop="end_turn"), usage()))).run("p", self.ctx())
        self.assertEqual((out.ok, out.text), (True, "끝났어요."))
        with mock.patch.object(agent, "call_tool", return_value=("no", True)):
            out = self.runner(FakeLLM((made, usage()), (reply(stop="end_turn"), usage()))).run("p", self.ctx())
        self.assertEqual((out.ok, out.text), (False, agent.EMPTY))

    def test_agents_md_in_system_after_rules_before_skills(self):
        (self.root / "AGENTS.md").write_text("# AGENTS.md\n\nAction items use exactly `- [ ] 할 일`.",
                                             encoding="utf-8")
        (self.root / team_memory.PATH).write_text("# 팀 기억\n\n- 메모 (@minji, 2026-12-08)\n", encoding="utf-8")
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("Follow skills/receipt/SKILL.md", self.ctx("receipt"))
        system = llm.calls[0]["system"]
        self.assertEqual(len(system), 4)                     # rules, AGENTS.md, skill, memory
        self.assertIn("The bot's code enforces", system[0]["text"])
        self.assertEqual(system[1]["text"], '<document path="AGENTS.md"># AGENTS.md\n\nAction items use exactly '
                                            '`- [ ] 할 일`.</document>')
        self.assertTrue(system[2]["text"].startswith('<skill path="skills/receipt/SKILL.md">'))
        self.assertIn("<team_memory>", system[3]["text"])
        self.assertEqual([("cache_control" in b) for b in system], [False, False, False, True])

    def test_no_agents_md_no_block(self):
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("p", self.ctx())
        self.assertFalse(any("AGENTS.md\">" in b["text"] for b in llm.calls[0]["system"]))

    def message_breakpoints(self, messages):
        return [(i, j) for i, m in enumerate(messages) if isinstance(m["content"], list)
                for j, b in enumerate(m["content"]) if isinstance(b, dict) and "cache_control" in b]

    def test_rolling_breakpoint_on_the_last_user_block_every_turn(self):
        (self.root / "AGENTS.md").write_text("rules", encoding="utf-8")
        turns = [reply(text(f"turn {n}"), tool_use(f"a{n}", "glob", {"pattern": "*.toml"}),
                       tool_use(f"b{n}", "read_file", {"path": "aljal.toml"}), stop="tool_use") for n in range(3)]
        llm = FakeLLM(*[(t, usage()) for t in turns], (reply(text("끝")), usage()))
        out = self.runner(llm).run("p", self.ctx())
        self.assertEqual(out.text, "끝")
        self.assertEqual(len(llm.calls), 4)
        for call in llm.calls:
            msgs = call["messages"]
            last_user = max(i for i, m in enumerate(msgs) if m["role"] == "user")
            self.assertEqual(self.message_breakpoints(msgs), [(last_user, len(msgs[last_user]["content"]) - 1)])
            self.assertEqual(msgs[last_user]["content"][-1]["cache_control"], {"type": "ephemeral"})
            self.assertEqual(sum("cache_control" in b for b in call["system"]), 1)
            self.assertEqual(call["system"][-1]["cache_control"], {"type": "ephemeral"})
            self.assertLessEqual(count_breakpoints(call["system"], msgs, call["tools"]), 4)
        self.assertEqual(llm.calls[3]["messages"][-1]["content"][-1]["tool_use_id"], "b2")   # the newest result
        # the stored history collects no markers: earlier calls' copies are left as they were sent
        self.assertEqual(self.message_breakpoints(llm.calls[0]["messages"]), [(0, 0)])
        self.assertEqual(self.message_breakpoints(llm.calls[1]["messages"]), [(2, 1)])

    def test_rolling_breakpoint_after_pause_turn_stays_on_the_user_message(self):
        llm = FakeLLM((reply(text("..."), stop="pause_turn"), usage()), (reply(text("다 했어요")), usage()))
        self.runner(llm).run("p", self.ctx())
        self.assertEqual(self.message_breakpoints(llm.calls[1]["messages"]), [(0, 0)])

    def test_first_breakpoint_on_the_prompt_after_the_image(self):
        rel = self.attach("r.jpg", image_bytes(fmt="JPEG"))
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("영수증이에요", self.ctx("receipt", attachment=rel))
        image, prompt = llm.calls[0]["messages"][0]["content"]
        self.assertEqual(image["type"], "image")
        self.assertNotIn("cache_control", image)
        self.assertEqual(prompt["cache_control"], {"type": "ephemeral"})

    def test_attachment_outside_the_repo_is_not_sent(self):
        outside = fakes.make_repo(with_git=False)
        (outside / "scan.png").write_bytes(image_bytes())
        (outside / "scan.pdf").write_bytes(b"%PDF-1.4 secret")
        for bad, note in ((str(outside / "scan.png"), "JPG or PNG"), (str(outside / "scan.pdf"), "PDF"),
                          (f"../{outside.name}/scan.png", "JPG or PNG")):
            with self.subTest(bad=bad):
                (only,) = first_message("p", self.ctx("receipt", attachment=bad), self.root)["content"]
                self.assertEqual(only["type"], "text")
                self.assertIn(note, only["text"])

    def test_final_text_falls_back_to_the_last_text_written(self):
        first = reply(text("영수증 저장했어요"), tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        llm = FakeLLM((first, usage()), (reply(stop="end_turn"), usage()))
        self.assertEqual(self.runner(llm).run("p", self.ctx()).text, "영수증 저장했어요")
        loop = reply(text("찾는 중"), tool_use("t", "glob", {"pattern": "*.toml"}), stop="tool_use")
        out = self.runner(FakeLLM((loop, usage()), (reply(tool_use("u", "glob", {"pattern": "*.md"}),
                                                          stop="tool_use"), usage())), max_turns=2).run("p", self.ctx())
        self.assertEqual(out.text, "찾는 중\n(끝까지 처리하지 못했어요: 단계가 너무 많아서)")

    def test_empty_tool_output_is_marked(self):
        (self.root / "records" / "empty.md").write_text("", encoding="utf-8")
        first = reply(tool_use("t", "read_file", {"path": "records/empty.md"}), stop="tool_use")
        llm = FakeLLM((first, usage()), (reply(text("ok")), usage()))
        self.runner(llm).run("p", self.ctx())
        (result,) = llm.calls[1]["messages"][2]["content"]
        self.assertEqual(result["content"], "(no output)")
        self.assertFalse(result["is_error"])

    def test_tool_use_stop_without_a_tool_call_ends_the_run(self):
        llm = FakeLLM((reply(text("음"), stop="tool_use"), usage()), (reply(text("never")), usage()))
        out = self.runner(llm).run("p", self.ctx())
        self.assertEqual(len(llm.calls), 1)
        self.assertFalse(out.ok)
        self.assertIn("음", out.text)

    def test_ask_user_waits_no_longer_than_the_run_has_left(self):
        seen = []

        def fake_call_tool(toolbox, root, name, args):
            seen.append(toolbox.ask_timeout)
            return "ok", False

        first = reply(tool_use("q", "ask_user", {"question": "카드?"}), stop="tool_use")
        llm = FakeLLM((first, usage()), (reply(text("ok")), usage()))
        with mock.patch.object(agent, "call_tool", fake_call_tool):
            self.runner(llm, agent_timeout=300, ask_timeout=900).run("p", self.ctx())
            self.runner(FakeLLM((first, usage()), (reply(text("ok")), usage())),
                        agent_timeout=5, ask_timeout=900).run("p", self.ctx())
            self.runner(FakeLLM((first, usage()), (reply(text("ok")), usage())),
                        agent_timeout=3000, ask_timeout=900).run("p", self.ctx())
        self.assertTrue(290 <= seen[0] <= 300)
        self.assertEqual(seen[1], 60)                        # at least a minute
        self.assertEqual(seen[2], 900)                       # never more than configured

    def test_every_bot_tool_has_a_spec(self):
        self.assertEqual(set(agent.BOT_TOOL_SPECS), set(agent.TOOL_NAMES))

    def test_routine_flow_gets_only_read_tools(self):
        llm = FakeLLM((reply(text("ok")), usage()))
        self.runner(llm).run("p", self.ctx("routine"))
        self.assertEqual([t["name"] for t in llm.calls[0]["tools"]],
                         ["read_file", "glob", "grep", "search", "suggest", "prep_meeting"])

    def test_loop_check_ends_the_turn(self):
        same = reply(tool_use("tu_1", "search", {"query": "a"}), stop="tool_use")
        llm = FakeLLM(repeat=(same, usage()))
        runner = self.runner(llm)
        seen = []

        def check(name, args, out, is_error):
            seen.append(name)
            return "loop" if len(seen) == 3 else None

        messages = [{"role": "user", "content": "hi"}]
        res = runner.loop(system=[], tools=[], messages=messages, ctx=self.ctx(), model=SONNET,
                          call=lambda n, a: ("x", False), deadline=time.monotonic() + 60,
                          tags={"staff": "@a"}, check=check)
        self.assertEqual(res.stop, "loop")
        self.assertEqual(len(res.usages), 3)
        self.assertIs(res.messages, messages)
        self.assertEqual(sum(1 for m in messages if m["role"] == "user" and isinstance(m["content"], list)), 3)
        self.assertEqual(messages[-1]["role"], "user")      # every tool_use got its tool_result
        self.assertEqual(llm.calls[0]["tags"], {"staff": "@a"})
        self.assertIn("loop", agent.STOP_REASONS)
        self.assertIn("failures", agent.STOP_REASONS)

    def test_after_a_verdict_the_rest_of_the_message_is_not_run(self):
        both = reply(tool_use("a", "search", "노트북"), tool_use("b", "create_record", {"type": "task"}),
                     tool_use("c", "glob", {"pattern": "*"}), stop="tool_use")
        llm = FakeLLM((both, usage()), (reply(text("never")), usage()))
        ran, checked = [], []

        def check(name, raw, out, is_error):
            checked.append((name, raw))
            return "loop"

        messages = [{"role": "user", "content": "hi"}]
        res = self.runner(llm).loop(system=[], tools=[], messages=messages, ctx=self.ctx(), model=SONNET,
                                    call=lambda n, a: (ran.append(n), ("x", False))[1],
                                    deadline=time.monotonic() + 60, check=check)
        self.assertEqual(res.stop, "loop")
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(ran, ["search"])                       # nothing runs after the verdict
        self.assertEqual(checked, [("search", "노트북")])        # check gets the raw input, not args-or-{}
        results = messages[-1]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["a", "b", "c"])   # every tool_use is answered
        self.assertFalse(results[0]["is_error"])
        for r in results[1:]:
            self.assertTrue(r["is_error"])
            self.assertEqual(r["content"], agent.NOT_RUN)
        self.assertEqual(agent.NOT_RUN, "차례를 끝내서 실행하지 않았어요")

    def test_writes_once_runs_a_succeeded_write_only_once(self):
        ran = []
        answers = {"create_record": [("boom", True), ("created TASK-0001", False), ("never", False)],
                   "search": [("[]", False), ("[]", False)], "update_record": [("", False), ("never", False)]}

        def call(name, raw):
            ran.append(name)
            return answers[name].pop(0)
        once = agent.writes_once(call)
        task = {"type": "task", "title": "x"}
        self.assertEqual(once("create_record", task), ("boom", True))                  # a failure is not kept
        self.assertEqual(once("create_record", task), ("created TASK-0001", False))    # so it runs again
        self.assertEqual(once("create_record", {"title": "x", "type": "task"}),
                         (agent.ALREADY_RAN + "created TASK-0001", False))
        self.assertEqual(once("create_record", {"type": "task", "title": "y"})[0], "never")   # other input runs
        self.assertEqual(once("search", {"query": "a"}), ("[]", False))                  # read tools always run
        self.assertEqual(once("search", {"query": "a"}), ("[]", False))
        self.assertEqual(once("update_record", {"id": "TASK-0001"}), ("", False))
        self.assertEqual(once("update_record", {"id": "TASK-0001"}), (agent.ALREADY_RAN + "(no output)", False))
        self.assertEqual(ran, ["create_record"] * 3 + ["search"] * 2 + ["update_record"])
        self.assertTrue(agent.ALREADY_RAN.startswith("not run again: the same call already succeeded in this turn"))
        self.assertEqual(agent.SIDE_EFFECT_FREE,
                         frozenset(agent.READ_TOOLS) | frozenset(agent.REPO_TOOLS) | {"list_open_items"})

    def test_writes_once_forgets_after_another_write_and_never_skips_a_question(self):
        ran = []

        def call(name, raw):
            ran.append((name, raw))
            return f"ok {len(ran)}", False
        once = agent.writes_once(call)
        x, y = {"id": "TASK-0001", "fields": {"status": "x"}}, {"id": "TASK-0001", "fields": {"status": "y"}}
        for args in (x, y, x):                     # X -> Y -> X: state moved in between, so each one runs
            self.assertEqual(once("update_record", args), (f"ok {len(ran)}", False))
        self.assertEqual(once("search", {"query": "a"})[0], "ok 4")    # a read changes nothing: X is still the last
        self.assertEqual(once("update_record", x), (agent.ALREADY_RAN + "ok 3", False))
        question = {"question": "카드 끝 네 자리가 뭐예요?"}
        self.assertEqual(once("ask_user", question)[0], "ok 5")
        self.assertEqual(once("ask_user", question)[0], "ok 6")       # asking again is deliberate: it reaches the person
        self.assertEqual(once("update_record", x)[0], "ok 7")          # an answer in between: X runs again
        self.assertEqual([n for n, _ in ran], ["update_record"] * 3 + ["search"] + ["ask_user"] * 2 + ["update_record"])

    def test_the_dm_run_asks_the_same_question_again(self):
        asked = []

        def fake_call_tool(toolbox, root, name, args):
            asked.append(name)
            return "@jun answered: 4821", False
        ask = reply(tool_use("q", "ask_user", {"question": "카드 끝 네 자리가 뭐예요?"}), stop="tool_use")
        llm = FakeLLM((ask, usage()), (ask, usage()), (reply(text("ok")), usage()))
        with mock.patch.object(agent, "call_tool", fake_call_tool):
            self.assertTrue(self.runner(llm).run("p", self.ctx()).ok)
        self.assertEqual(asked, ["ask_user", "ask_user"])

    def test_the_dm_run_does_not_make_the_same_record_twice(self):
        ran = []

        def create_record(toolbox, args):
            ran.append(args)
            return {"content": [{"type": "text", "text": "created TASK-0001"}]}
        task = {"type": "task", "title": "자료 정리", "owner": "@jun", "date": "2026-12-14", "body": "## 할 일"}
        call = reply(tool_use("a", "create_record", task), stop="tool_use")
        llm = FakeLLM((call, usage()), (call, usage()), (reply(text("만들었어요")), usage()))
        with mock.patch.object(agent.Toolbox, "create_record", create_record):
            out = self.runner(llm).run("업무 만들어 줘", self.ctx())
        self.assertTrue(out.ok)
        self.assertEqual(len(ran), 1)
        (result,) = llm.calls[2]["messages"][-1]["content"]
        self.assertEqual((result["content"], result["is_error"]), (agent.ALREADY_RAN + "created TASK-0001", False))

    # ------------------------------------------------------------------ the web limit of one loop

    def web_loop(self, llm, call=lambda n, a: ("x", False)):
        messages = [{"role": "user", "content": [{"type": "text", "text": "p"}]}]
        return self.runner(llm).loop(system=[], tools=[], messages=messages, ctx=self.ctx(), model=SONNET, call=call,
                                     deadline=time.monotonic() + 60)

    def test_web_uses_reaching_the_turn_limit_end_the_loop(self):
        self.assertEqual(agent.WEB_TURN_LIMIT, 20)
        self.assertIn(f"상한({agent.WEB_TURN_LIMIT}번)", agent.STOP_REASONS["web_limit"])
        paused = reply(text("찾는 중"), server("server_tool_use"), server("web_search_tool_result"), stop="pause_turn")
        llm = FakeLLM(repeat=(paused, web(5, 2)))      # searches and page reads both count: 7, 14, 21
        res = self.web_loop(llm)
        self.assertEqual(res.stop, "web_limit")
        self.assertEqual(len(llm.calls), 3)
        self.assertEqual([m["role"] for m in res.messages], ["user", "assistant"])   # one paused answer
        out = agent.reply_text(res)
        self.assertTrue(out.startswith("찾는 중"), out)
        self.assertTrue(out.endswith(f"(끝까지 처리하지 못했어요: {agent.STOP_REASONS['web_limit']})"), out)

    def test_at_the_web_limit_the_tool_calls_of_the_answer_are_not_run(self):
        calls = reply(text("정리할게요"), tool_use("a", "create_record", {"type": "task"}),
                      tool_use("b", "glob", {"pattern": "*"}), stop="tool_use")
        llm = FakeLLM((calls, web(searches=agent.WEB_TURN_LIMIT)), (reply(text("never")), usage()))
        ran = []
        res = self.web_loop(llm, call=lambda n, a: (ran.append(n), ("x", False))[1])
        self.assertEqual(res.stop, "web_limit")
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(ran, [])                              # nothing changes after the stop
        results = res.messages[-1]["content"]                  # every tool_use is answered: the history stays valid
        self.assertEqual([(r["tool_use_id"], r["content"], r["is_error"]) for r in results],
                         [("a", agent.NOT_RUN, True), ("b", agent.NOT_RUN, True)])

    def test_below_the_web_limit_nothing_changes(self):
        paused = reply(text("찾는 중"), server("server_tool_use"), stop="pause_turn")
        call = reply(tool_use("g", "glob", {"pattern": "*"}), stop="tool_use")
        # 19 uses before the last call: it runs; an answer that ends on the call past the limit is finished
        llm = FakeLLM((paused, web(5, 5)), (call, web(5, 4)), (reply(text("다 찾았어요")), web(5)))
        ran = []
        res = self.web_loop(llm, call=lambda n, a: (ran.append(n), ("x", False))[1])
        self.assertEqual(res.stop, "end_turn")
        self.assertEqual(len(llm.calls), 3)
        self.assertEqual(ran, ["glob"])
        self.assertEqual(agent.reply_text(res), "다 찾았어요")

    def test_the_policy_and_the_docs_name_the_web_limit(self):
        repo = Path(__file__).resolve().parents[2]
        said = f"웹 검색과 페이지 읽기가 합쳐 {agent.WEB_TURN_LIMIT}번에 닿으면"
        policy = (repo / "policy.yaml").read_text(encoding="utf-8")
        self.assertIn(said, policy[policy.index("id: web-research"):policy.index("id: internal-notify")])
        self.assertIn(said, (repo / "docs" / "discord.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
