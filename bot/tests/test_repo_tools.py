import os
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from bot import repo_tools as rt


def text_of(r: dict) -> str:
    return r["content"][0]["text"]


class RepoToolsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / "repo"
        for d in ("records/tasks", "skills/x", ".aljal", ".git", "bot", "attachments/receipt/2026/12"):
            (self.root / d).mkdir(parents=True)
        (self.root / "records/tasks/TASK-0001.md").write_text("id: TASK-0001\nSECRET_TOKEN=abc\nhello\n")
        (self.root / "skills/x/SKILL.md").write_text("skill body\n")
        (self.root / ".env").write_text("SECRET_TOKEN=abc\n")
        (self.root / "records/.env").write_text("SECRET_TOKEN=abc\n")
        (self.root / ".aljal/state.db").write_text("SECRET_TOKEN=abc")
        (self.root / ".git/config").write_text("SECRET_TOKEN=abc")
        (self.root / "bot/agent.py").write_text("SECRET_TOKEN=abc")
        (self.root / "AGENTS.md").write_text("agents\n")
        (self.root / "attachments/receipt/2026/12/a.jpg").write_bytes(b"\xff\xd8\x00")
        os.symlink("/etc", self.root / "records/evil")
        os.symlink(self.root / ".env", self.root / "records/envlink")

    def read(self, path, **kw):
        return rt.read_file(self.root, {"path": path, **kw})

    def test_read_record_ok(self):
        r = self.read("records/tasks/TASK-0001.md")
        self.assertNotIn("is_error", r)
        self.assertIn("hello", text_of(r))

    def test_read_relative_and_absolute_same(self):
        a = self.read("records/tasks/TASK-0001.md")
        b = self.read(str(self.root / "records/tasks/TASK-0001.md"))
        self.assertEqual(a, b)

    def test_read_offset_limit(self):
        self.assertEqual(text_of(self.read("records/tasks/TASK-0001.md", offset=2, limit=1)), "hello")

    def test_refuses_secrets_and_unlisted(self):
        for p in (".env", "records/.env", ".aljal/state.db", ".git/config", "records/../.env",
                  "records/../.aljal/state.db", "bot/agent.py", "/etc/passwd", "records/evil/passwd",
                  "records/envlink", "", "nope"):
            with self.subTest(p=p):
                self.assertTrue(self.read(p).get("is_error"), p)
                self.assertIsNone(rt.resolve(self.root, p))

    def test_refuses_dotdot_escape(self):
        self.assertTrue(self.read("records/../.env").get("is_error"))

    def test_refuses_symlink_outside(self):
        self.assertTrue(self.read("records/evil/hostname").get("is_error"))

    def test_image_says_use_attached(self):
        r = self.read("attachments/receipt/2026/12/a.jpg")
        self.assertTrue(r.get("is_error"))
        self.assertIn("use the attached file", text_of(r))

    def test_read_caps_size(self):
        (self.root / "records/big.md").write_text("x" * 300 * 1024)
        r = self.read("records/big.md")
        self.assertNotIn("is_error", r)
        self.assertLess(len(text_of(r)), 201 * 1024)
        self.assertIn("잘렸", text_of(r))

    def test_read_pages_past_the_cap(self):
        (self.root / "records/lines.md").write_text("".join(f"line{i:06d}{'x' * 90}\n" for i in range(5000)))
        first = text_of(self.read("records/lines.md"))
        self.assertIn("offset=", first)
        n = int(first.rsplit("offset=", 1)[1].split("부터")[0])
        self.assertEqual(n, len([x for x in first.splitlines() if x.startswith("line")]))
        nxt = text_of(self.read("records/lines.md", offset=n, limit=3))
        self.assertTrue(nxt.startswith(f"line{n:06d}"))
        self.assertEqual(len(nxt.splitlines()), 3)
        self.assertTrue(text_of(self.read("records/lines.md", offset=4999)).startswith("line004999"))

    def test_refuses_case_variants(self):
        (self.root / "records/.ENV").write_text("SECRET_TOKEN=abc")
        for p in (".ENV", "records/.ENV", ".Git/config", ".ALJAL/state.db", "records/.Env.local"):
            with self.subTest(p=p):
                self.assertIsNone(rt.resolve(self.root, p))
        self.assertNotIn(".ENV", text_of(rt.glob(self.root, {"pattern": "**/*"})))
        self.assertEqual(text_of(rt.grep(self.root, {"pattern": "abc"})).splitlines(),
                         ["records/tasks/TASK-0001.md:2:SECRET_TOKEN=abc"])

    def test_glob_patterns(self):
        g = lambda pat: text_of(rt.glob(self.root, {"pattern": pat})).splitlines()  # noqa: E731
        self.assertEqual(g("records/*/TASK-000?.md"), ["records/tasks/TASK-0001.md"])
        self.assertEqual(g("**/SKILL.md"), ["skills/x/SKILL.md"])
        self.assertEqual(g("records/**/*.md"), ["records/tasks/TASK-0001.md"])
        self.assertEqual(g("AGENTS.md"), ["AGENTS.md"])
        self.assertEqual(g("records/*.md"), ["(일치하는 파일 없음)"])

    def test_pattern_length_caps(self):
        self.assertTrue(rt.glob(self.root, {"pattern": "a" * 201}).get("is_error"))
        self.assertTrue(rt.grep(self.root, {"pattern": "a" * 201}).get("is_error"))
        self.assertTrue(rt.grep(self.root, {"pattern": "a", "glob": "*" * 201}).get("is_error"))
        self.assertTrue(rt.grep(self.root, {"pattern": "a", "glob": ["*.md"]}).get("is_error"))

    def test_negative_limit_reads_without_a_limit(self):
        self.assertEqual(self.read("records/tasks/TASK-0001.md", offset=2, limit=-5),
                         self.read("records/tasks/TASK-0001.md", offset=2))

    def test_repeated_globstars_do_not_backtrack(self):
        deep = "/".join(f"d{i}" for i in range(30))
        (self.root / "records" / deep).mkdir(parents=True)
        (self.root / "records" / deep / "y.md").write_text("x")
        start = time.monotonic()
        out = text_of(rt.glob(self.root, {"pattern": "**/" * 10 + "x"}))
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(out, "(일치하는 파일 없음)")
        self.assertIn("y.md", text_of(rt.glob(self.root, {"pattern": "records/**/**/**/y.md"})))

    def test_glob_pathological_patterns_finish_fast(self):
        deep = "/".join(f"a{i}" for i in range(29))  # records/ + 29 dirs + file = 31 segments
        (self.root / "records" / deep).mkdir(parents=True)
        (self.root / "records" / deep / "ay.md").write_text("x")
        for pat in ("**/*/" * 12, "**/*/" * 20, "**/a*" * 30, "**/*" * 40, "*" * 100 + "x",
                    "**/" + "*a" * 90 + "x"):
            with self.subTest(pat=pat[:30]):
                self.assertLessEqual(len(pat), rt.MAX_PATTERN_CHARS)
                start = time.monotonic()
                r = rt.glob(self.root, {"pattern": pat})
                self.assertLess(time.monotonic() - start, 0.5)
                self.assertFalse(r.get("is_error"))
        self.assertIn(f"records/{deep}/ay.md", text_of(rt.glob(self.root, {"pattern": "**/a*" * 30})))

    def test_glob_segment_semantics(self):
        g = lambda pat: text_of(rt.glob(self.root, {"pattern": pat})).splitlines()  # noqa: E731
        self.assertEqual(g("records/**"), ["records/tasks/TASK-0001.md"])
        self.assertEqual(g("records/tasks/TASK-000[0-2].md"), ["records/tasks/TASK-0001.md"])
        self.assertEqual(g("records/tasks/TASK-000[!1].md"), ["(일치하는 파일 없음)"])
        self.assertEqual(g("skills/?/SKILL.md"), ["skills/x/SKILL.md"])
        self.assertEqual(g("*/SKILL.md"), ["(일치하는 파일 없음)"])  # `*` stays in one segment
        self.assertEqual(g("skills/x/S**.md"), ["skills/x/SKILL.md"])
        self.assertEqual(g("**/**/**"), sorted(g("**/*")))

    def test_grep_skips_very_long_lines(self):
        (self.root / "records/min.js").write_text("needle" + "x" * 3000 + "\nneedle short\n")
        self.assertEqual(text_of(rt.grep(self.root, {"pattern": "needle", "path": "records/min.js"})),
                         "records/min.js:2:needle short")

    def test_grep_finds_and_caps(self):
        r = rt.grep(self.root, {"pattern": "hello"})
        self.assertEqual(text_of(r), "records/tasks/TASK-0001.md:3:hello")
        (self.root / "records/many.md").write_text("hit\n" * 500)
        lines = text_of(rt.grep(self.root, {"pattern": "hit"})).splitlines()
        self.assertEqual(len(lines), 201)  # 200 hits + the cap note

    def test_grep_skips_refused_paths(self):
        out = text_of(rt.grep(self.root, {"pattern": "SECRET_TOKEN"}))
        self.assertEqual(out.splitlines(), ["records/tasks/TASK-0001.md:2:SECRET_TOKEN=abc"])
        self.assertTrue(rt.grep(self.root, {"pattern": "SECRET", "path": ".env"}).get("is_error"))
        self.assertTrue(rt.grep(self.root, {"pattern": "SECRET", "path": "."}).get("is_error"))

    def test_glob_walks_only_the_folder_the_pattern_names(self):
        with mock.patch.object(rt.os, "walk", wraps=os.walk) as walk:
            self.assertIn("records/tasks/TASK-0001.md", text_of(rt.glob(self.root, {"pattern": "records/tasks/*.md"})))
        self.assertEqual([c.args[0] for c in walk.call_args_list], [self.root.resolve() / "records/tasks"])

    def test_grep_refuses_a_denied_file_named_directly(self):
        notes = self.root / "records/teams/Product/notes.md"
        notes.parent.mkdir(parents=True)
        notes.write_text("- 팀만 아는 말\n", encoding="utf-8")
        for path in ("records/teams/Product/notes.md", "records/teams/Product", "records/teams"):
            with self.subTest(path=path):
                r = rt.grep(self.root, {"pattern": "팀만", "path": path}, ("records/teams",))
                self.assertNotIn("팀만 아는 말", text_of(r))
        self.assertIn("팀만 아는 말", text_of(rt.grep(self.root, {"pattern": "팀만", "path": "records/teams"})))

    def test_grep_glob_filter_and_bad_regex(self):
        self.assertIn("SKILL.md", text_of(rt.grep(self.root, {"pattern": "skill", "glob": "*.md"})))
        r = rt.grep(self.root, {"pattern": "("})  # literal, so no regex error
        self.assertNotIn("is_error", r)

    def test_grep_is_literal_and_case_insensitive(self):
        self.assertIn("TASK-0001.md:3:hello", text_of(rt.grep(self.root, {"pattern": "HELLO"})))
        self.assertIn("(일치하는 줄 없음)", text_of(rt.grep(self.root, {"pattern": "hel+o"})))

    def test_grep_cannot_be_stalled_by_regex_syntax(self):
        (self.root / "records/a.md").write_text("a" * 2000 + "\n")
        start = time.monotonic()
        r = rt.grep(self.root, {"pattern": "(a+)+$"})
        self.assertLess(time.monotonic() - start, 2)
        self.assertNotIn("is_error", r)
        self.assertIn("(일치하는 줄 없음)", text_of(r))

    def test_glob_lists_only_allowed(self):
        out = text_of(rt.glob(self.root, {"pattern": "**/*"})).splitlines()
        self.assertIn("records/tasks/TASK-0001.md", out)
        self.assertIn("AGENTS.md", out)
        for bad in (".env", "records/.env", ".aljal/state.db", ".git/config", "bot/agent.py"):
            self.assertNotIn(bad, out)
        self.assertFalse([p for p in out if p.startswith("records/evil") or p == "records/envlink"])

    def test_glob_caps_and_rejects_escape(self):
        for i in range(600):
            (self.root / "records" / f"f{i}.md").write_text("x")
        out = text_of(rt.glob(self.root, {"pattern": "records/*.md"})).splitlines()
        self.assertEqual(len(out), 501)
        self.assertTrue(rt.glob(self.root, {"pattern": "../*"}).get("is_error"))

    def test_never_raises_on_bad_args(self):
        self.assertTrue(rt.read_file(self.root, {}).get("is_error"))
        self.assertTrue(rt.glob(self.root, {}).get("is_error"))
        self.assertTrue(rt.grep(self.root, {}).get("is_error"))

    def test_tool_defs(self):
        self.assertEqual([d["name"] for d in rt.TOOL_DEFS], ["read_file", "glob", "grep"])


if __name__ == "__main__":
    unittest.main()
