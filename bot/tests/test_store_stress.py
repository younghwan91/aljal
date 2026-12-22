"""Many writers at once on one records repo (real scripts): threads of the bot, other processes running new.py and
index.py. Every outcome is checked, so the result does not depend on how they interleave."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from bot.store import Change, RecordStore, parse
from bot.tests import fakes

BODY = "## 할 일\n\n견적서 보내기\n\n## 완료 기준\n\n- 메일 발송\n"
FIELDS = {"status": "proposed", "requested_by": "@minji", "due": "2026-12-20", "source": "slack"}
HOSTILE = [
    'x"\nreviewed_by: "@jun', "x\rstatus: done", "---", "a\u2028---\u2028b", "[a, b]", "- item", "{x}", "# not a comment",
    "it's \"both\"", "@jun", "true", "0123", "23:14", "  ", "\\", "\x00nul", "\ud800", "<!-- x", "{{placeholder}}",
    "길" * 20_000,
]


class StressTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)

    def create(self, title: str):
        return self.store.create("task", title=title, owner="@jun", date="2026-12-07", fields=FIELDS, body=BODY)

    def assert_clean(self):
        """Everything is committed, every record validates and index.db holds them all."""
        self.assertEqual(fakes.git_status(self.root), "")
        paths = sorted((self.root / "records" / "tasks").glob("*.md"))
        self.assertEqual(self.store.validate(paths), {})
        con = sqlite3.connect(self.store.index_db)
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        finally:
            con.close()

    def test_creates_updates_reads_and_other_processes_at_once(self):
        target = self.create("공유").id
        updates = [("due_text", "금요일까지"), ("quote", "보내 주세요"), ("tags", ["a"]), ("slack_ts", "1.0"),
                   ("title", "새 제목"), ("source", "discord")]
        stop, broken = threading.Event(), []

        def reader():
            while not stop.is_set():
                try:
                    loaded = self.store.read(target)
                    if loaded is None or loaded[0].get("id") != target:
                        broken.append(loaded)
                except Exception as e:  # a half-written file
                    broken.append(repr(e))

        def other_process(n: int):
            cmd = [sys.executable, str(self.root / "scripts" / "new.py"), "decision", f"--title=밖 {n}",
                   "--owner=@jun", "--date=2026-12-07"]
            return subprocess.run(cmd, capture_output=True, text=True, cwd=self.root)

        def rebuild(_):
            return subprocess.run([sys.executable, str(self.root / "scripts" / "index.py")], capture_output=True,
                                  text=True, cwd=self.root)

        readers = [threading.Thread(target=reader) for _ in range(2)]
        for t in readers:
            t.start()
        try:
            with ThreadPoolExecutor(12) as pool:
                created = [pool.submit(self.create, f"할 일 {n}") for n in range(8)]
                updated = [pool.submit(self.store.update, target, {k: v}) for k, v in updates]
                outside = [pool.submit(other_process, n) for n in range(6)]
                rebuilt = [pool.submit(rebuild, n) for n in range(4)]
        finally:
            stop.set()
            for t in readers:
                t.join()

        self.assertEqual(broken[:3], [])
        results = [f.result() for f in created + updated]
        self.assertEqual([r.errors for r in results if not (r.ok and r.committed)], [])
        self.assertEqual(sorted(r.id for r in results[:8]), [f"TASK-{n:04d}" for n in range(2, 10)])
        for f in outside + rebuilt:
            self.assertEqual(f.result().returncode, 0, f.result().stderr)
        self.assertEqual(len({f.result().stdout for f in outside}), 6)   # six ids, six files
        doc, _ = self.store.read(target)
        self.assertEqual({k: doc[k] for k, _ in updates}, dict(updates))   # no update lost another's field

        for path in (self.root / "records" / "decisions").glob("*.md"):
            path.unlink()   # the other processes' unfilled drafts: not the bot's to commit
        self.assert_clean()

    def test_hostile_values_never_change_who_reviewed_or_the_status(self):
        target = self.create("대상").id
        for n, value in enumerate(HOSTILE):
            with self.subTest(n=n, value=value[:40]):
                for res in (self.create(value), self.store.update(target, {"quote": value}),
                            self.store.write([Change(doc_id=target, fields={"tags": [value, "x"]})], "m")):
                    for doc_id in res.ids if res.ok else ():
                        doc, _ = parse(self.store.path_of(doc_id).read_text(encoding="utf-8"))
                        self.assertEqual((doc["id"], doc["status"], doc["created_by"], doc["reviewed_by"]),
                                         (doc_id, "proposed", "agent", ""))
                        self.assertNotIn("done_at", doc)
                self.assertEqual(fakes.git_status(self.root), "")   # refused means nothing left behind
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
