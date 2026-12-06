"""Names for faster-whisper and speaker-label detection.

faster-whisper is usually not installed where tests run, so the transcription call is checked
against a stand-in `faster_whisper` module: with and without a `hotwords` argument.
"""
import importlib.machinery
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

from bot import transcripts
from bot.main import whisper_transcriber
from bot.tests import fakes
from bot.tests.test_main import SecretaryTests

EXT = """---
type: external-meeting
id: {id}
title: "{company} · 미팅"
date: {date}
owner: "@minji"
status: draft
created_by: agent
reviewed_by: ""
company: "{company}"
counterparts: [{people}]
attendees: ["@minji"]
---

# 미팅
"""


class VocabularyTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo(with_git=False)
        ext = self.root / "records" / "external-meetings"
        ext.mkdir(parents=True)
        (ext / "EXT-20261203-01.md").write_text(EXT.format(
            id="EXT-20261203-01", date="2026-12-03", company="한빛정밀",
            people='"박상훈 (생산기술팀 팀장)", "이수진 (품질보증팀 대리)"'), encoding="utf-8")
        (ext / "EXT-20261209-01.md").write_text(EXT.format(
            id="EXT-20261209-01", date="2026-12-09", company="누리소프트", people='"오지훈 (CTO)", "박상훈 (팀장)"'),
            encoding="utf-8")
        shutil.copy(fakes.REPO / "examples" / "records" / "inventory" / "INV-SAAS.md",
                    self.root / "records" / "inventory" / "INV-SAAS.md")

    def test_people_then_companies_then_services(self):
        words = transcripts.vocabulary(self.root)
        self.assertEqual(words[:7], ["김민지", "민지", "박준", "이서연", "서연", "최하나", "하나"])
        self.assertNotIn("대표님", words)                      # titles and honorifics are not names
        self.assertNotIn("준", words)                          # one syllable: the full name covers it
        self.assertEqual(words[7:12], ["누리소프트", "오지훈", "박상훈", "한빛정밀", "이수진"])   # latest meeting first
        self.assertIn("Google Workspace", words)
        self.assertIn("AI 업무 도구", words)                    # "(팀 플랜)" dropped
        self.assertEqual(words.count("박상훈"), 1)
        self.assertFalse(any("(" in w for w in words))

    def test_empty_repo(self):
        self.assertEqual(transcripts.vocabulary(Path(tempfile.mkdtemp())), [])
        self.assertEqual(transcripts.whisper_options(lambda path: None, []), {})

    def test_prompt_fits_the_window(self):
        words = [f"이름{i:02d}" for i in range(60)]
        prompt = transcripts.whisper_prompt(words)
        self.assertLessEqual(len(prompt), transcripts.MAX_PROMPT)
        self.assertTrue(prompt.startswith("이름00, 이름01"))
        self.assertTrue(prompt.endswith("."))
        self.assertNotIn(", .", prompt)

    def test_hotwords_only_when_supported(self):
        def old(audio, language=None, initial_prompt=None):
            pass

        def new(audio, language=None, initial_prompt=None, hotwords=None):
            pass
        self.assertEqual(transcripts.whisper_options(old, ["한빛정밀"]), {"initial_prompt": "한빛정밀."})
        self.assertEqual(transcripts.whisper_options(new, ["한빛정밀"]),
                         {"initial_prompt": "한빛정밀.", "hotwords": "한빛정밀."})
        self.assertFalse(transcripts.accepts(print, "hotwords"))


class FakeWhisper:
    """Stands in for the faster_whisper module; `hotwords` decides which transcribe signature it has."""

    def __init__(self, hotwords: bool):
        self.calls = []
        calls = self.calls

        class WhisperModel:
            def __init__(self, name, device=None, compute_type=None):
                self.name = name

            if hotwords:
                def transcribe(self, audio, language=None, vad_filter=False, initial_prompt=None, hotwords=None):
                    calls.append({"initial_prompt": initial_prompt, "hotwords": hotwords})
                    return iter([SimpleNamespace(start=65.2, text=" 한빛정밀 견적 ")]), None
            else:
                def transcribe(self, audio, language=None, vad_filter=False, initial_prompt=None):
                    calls.append({"initial_prompt": initial_prompt})
                    return iter([SimpleNamespace(start=65.2, text=" 한빛정밀 견적 ")]), None

        self.module = types.ModuleType("faster_whisper")
        self.module.__spec__ = importlib.machinery.ModuleSpec("faster_whisper", None)
        self.module.WhisperModel = WhisperModel


class TranscriberTests(unittest.TestCase):
    def run_with(self, hotwords: bool, words):
        fake = FakeWhisper(hotwords)
        saved = sys.modules.get("faster_whisper")
        sys.modules["faster_whisper"] = fake.module
        try:
            transcribe = whisper_transcriber("small", words=words)
            self.assertIsNotNone(transcribe)
            out = transcribe(Path("meeting.m4a"))
        finally:
            if saved is None:
                sys.modules.pop("faster_whisper", None)
            else:
                sys.modules["faster_whisper"] = saved
        return out, fake.calls

    def test_names_reach_faster_whisper(self):
        out, calls = self.run_with(True, lambda: ["김민지", "한빛정밀"])
        self.assertEqual(out, "[01:05] 한빛정밀 견적")
        self.assertEqual(calls, [{"initial_prompt": "김민지, 한빛정밀.", "hotwords": "김민지, 한빛정밀."}])

    def test_older_faster_whisper_gets_no_hotwords(self):
        _, calls = self.run_with(False, lambda: ["김민지"])
        self.assertEqual(calls, [{"initial_prompt": "김민지."}])

    def test_a_broken_word_list_does_not_stop_transcription(self):
        def broken():
            raise OSError("register unreadable")
        with self.assertLogs("aljal", "ERROR"):
            out, calls = self.run_with(True, broken)
        self.assertEqual(out, "[01:05] 한빛정밀 견적")
        self.assertEqual(calls, [{"initial_prompt": None, "hotwords": None}])


class SpeakerLabelTests(unittest.TestCase):
    def test_kinds(self):
        weekly = (fakes.REPO / "examples" / "transcripts" / "2026-12-14-weekly.txt").read_text(encoding="utf-8")
        cases = {
            "named": [weekly, "민지: 시작할게요\n준: 네\n그리고 이건 이어지는 말",
                      "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v 민지>시작할게요\n\n00:00:05.000 --> 00:00:07.000\n"
                      "<v 준>네"],
            "generic": ["화자 1: 시작할게요\n화자 2: 네\n화자 1: 그럼", "1\n00:00:01,000 --> 00:00:04,000\nA: 안녕\n\n"
                        "2\n00:00:05,000 --> 00:00:06,000\nB: 네", "[00:01] Speaker 1: hi\n[00:03] Speaker 2: yes"],
            "none": ["[00:00] 안녕하세요 오늘 회의 시작할게요\n[00:05] 결론: 가격은 좌석제\n[00:09] 네 좋아요\n"
                     "[00:12] 그럼 금요일까지 보내 주세요\n[00:15] 네", "", "10:30에 만나요\n그때 봬요"],
        }
        for kind, texts in cases.items():
            for text in texts:
                with self.subTest(kind=kind, text=text[:30]):
                    self.assertEqual(transcripts.speaker_labels(text)[0], kind)
        self.assertEqual(transcripts.speaker_labels(cases["generic"][0])[1], ["화자 1", "화자 2"])

    def test_note_for_the_agent(self):
        self.assertEqual(transcripts.speaker_note("민지: 시작\n준: 네", "@minji"), "")
        none = transcripts.speaker_note("[00:00] 시작할게요\n[00:03] 네", "@minji")
        self.assertIn("no speaker labels", none)
        self.assertIn("ask @minji once with ask_user", none)
        self.assertIn("화자 1, 화자 2", transcripts.speaker_note("화자 1: 시작\n화자 2: 네", "@minji"))


class FlowTests(unittest.TestCase):
    """The note reaches the agent's prompt for unlabelled transcripts (SecretaryTests' wiring, not its tests)."""

    setUp = SecretaryTests.setUp
    on_event = SecretaryTests.on_event

    def test_audio_transcript_asks_who_spoke(self):
        e = {"type": "message", "subtype": "file_share", "channel": "D1", "channel_type": "im", "user": "U0JUN",
             "text": "", "ts": "1796605200.000200",
             "files": [{"id": "F9", "name": "meeting.m4a", "mimetype": "audio/x-m4a", "filetype": "m4a",
                        "url_private": "https://files.example/F9"}]}
        self.sec.transcriber = lambda path: "[00:00] 시작할게요\n[00:04] 네 좋아요"
        self.assertEqual(self.on_event(e), "audio")
        prompt = self.agent.runs[0][1]
        self.assertIn("no speaker labels", prompt)
        self.assertIn("ask @jun once with ask_user", prompt)

    def test_labelled_transcript_has_no_note(self):
        e = {"type": "message", "subtype": "file_share", "channel": "D1", "channel_type": "im", "user": "U0JUN",
             "text": "", "ts": "1796605200.000300",
             "files": [{"id": "F8", "name": "weekly.txt", "mimetype": "text/plain", "filetype": "text",
                        "url_private": "https://files.example/F8"}]}
        self.messenger.fetch = lambda url: "민지: 시작할게요\n준: 네".encode("utf-8")
        self.assertEqual(self.on_event(e), "transcript")
        self.assertNotIn("speaker labels", self.agent.runs[0][1])


if __name__ == "__main__":
    unittest.main()
