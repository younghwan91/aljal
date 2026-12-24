"""The store when things go wrong: hostile field values, a commit that fails, a disk that fills, a person working in
the records repo, and the sync meeting their half-done merge."""
from __future__ import annotations

import contextlib
import datetime as dt
import shutil
import subprocess
import threading
import unittest
from pathlib import Path
from unittest import mock

from bot import drafts
from bot.agent import PendingQuestions, RunContext, Toolbox
from bot.config import load_app_config
from bot.people import People
from bot.store import GitSync, RecordStore, parse
from bot.tests import fakes

try:
    import resource
except ImportError:   # Windows
    resource = None

BODY = "## 할 일\n\n견적서 보내기\n\n## 완료 기준\n\n- 메일 발송\n"
FIELDS = {"status": "proposed", "requested_by": "@minji", "due": "2026-12-20", "source": "slack"}
LINE_BREAKS = ("\n", "\r", "\r\n", "\x0b", "\x0c", "\x85", "\u2028", "\u2029")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def task(store: RecordStore, title: str = "견적서", **fields):
    return store.create("task", title=title, owner="@jun", date="2026-12-07", fields={**FIELDS, **fields}, body=BODY)


@contextlib.contextmanager
def disk_full_after(limit: int):
    """Writing a file past `limit` bytes fails with OSError after `limit` bytes are on disk, as a full disk does."""
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))   # Python ignores SIGXFSZ
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


class InjectionTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)

    def assert_still_a_draft(self, doc_id: str):
        doc, _ = self.store.read(doc_id)
        self.assertEqual((doc["status"], doc["created_by"], doc["reviewed_by"]), ("proposed", "agent", ""))
        self.assertNotIn("decided_by", doc)
        self.assertNotIn("done_at", doc)

    def test_a_title_with_line_breaks_adds_no_frontmatter(self):
        for nl in LINE_BREAKS:
            with self.subTest(nl=repr(nl)):
                title = nl.join(["x", "date: 2026-12-07", 'owner: "@jun"', "status: done", "created_by: human",
                                 'reviewed_by: "@minji"', "---", "z"])
                res = self.store.create("task", title=title, owner="@jun", date="2026-12-07",
                                        fields={k: v for k, v in FIELDS.items() if k != "status"}, body=BODY)
                self.assertTrue(res.ok, res.errors)
                self.assert_still_a_draft(res.id)

    def test_a_value_with_line_breaks_adds_no_keys(self):
        doc_id = task(self.store).id
        for nl in LINE_BREAKS:
            with self.subTest(nl=repr(nl)):
                res = self.store.update(doc_id, {"quote": nl.join(["q", "done_at: 2026-12-07", "---"])})
                self.assertTrue(res.ok, res.errors)
                self.assert_still_a_draft(doc_id)

    def test_a_field_name_with_a_line_break_is_refused(self):
        doc_id = task(self.store).id
        before = self.store.path_of(doc_id).read_bytes()
        for key in ("tags: [a]\ndone_at", "tags: [a]\rdone_at", "done_at ", "a: b"):
            with self.subTest(key=key):
                res = self.store.update(doc_id, {key: "2026-12-07"})
                self.assertFalse(res.ok)
                self.assertEqual(self.store.path_of(doc_id).read_bytes(), before)


class CommitFailureTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.store.INDEX_LOCK_DELAYS = (0.01, 0.02)
        self.doc_id = task(self.store).id
        self.head = git(self.root, "rev-parse", "HEAD")
        self.text = self.store.path_of(self.doc_id).read_text(encoding="utf-8")

    def failing_hook(self):
        hooks = self.root / ".git" / "test-hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        git(self.root, "config", "core.hooksPath", str(hooks))   # this throwaway repo only

    def assert_nothing_happened(self):
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        self.assertEqual(fakes.git_status(self.root), "")
        self.assertEqual(self.store.path_of(self.doc_id).read_text(encoding="utf-8"), self.text)
        self.assertEqual([t["id"] for t in self.store.all_of("task")], [self.doc_id])

    def test_a_failing_hook_rolls_back_a_create_and_an_update(self):
        self.failing_hook()
        for res in (task(self.store, "둘째"), self.store.update(self.doc_id, {"status": "open"})):
            self.assertFalse(res.ok)
            self.assertFalse(res.committed)
            self.assertIn("hook says no", res.errors[0])
            self.assert_nothing_happened()

    def test_a_missing_identity_rolls_back(self):
        git(self.root, "config", "user.name", "")
        res = self.store.update(self.doc_id, {"status": "open"})
        self.assertFalse(res.ok)
        self.assert_nothing_happened()

    def test_a_failing_hook_rolls_back_an_edited_file(self):
        self.failing_hook()
        res = self.store.edit_file("records/notes.txt", lambda old: "x\n", "note")
        self.assertFalse(res.ok)
        self.assertFalse((self.root / "records" / "notes.txt").exists())
        self.assert_nothing_happened()

    def test_a_short_index_lock_is_waited_out(self):
        self.store.INDEX_LOCK_DELAYS = RecordStore.INDEX_LOCK_DELAYS
        lock = self.root / ".git" / "index.lock"
        lock.touch()
        timer = threading.Timer(0.2, lock.unlink)
        timer.start()
        self.addCleanup(timer.join)
        res = self.store.update(self.doc_id, {"status": "open"})
        self.assertTrue(res.ok and res.committed, res.errors)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_a_stale_index_lock_refuses_the_write(self):
        lock = self.root / ".git" / "index.lock"
        lock.touch()
        res = self.store.update(self.doc_id, {"status": "open"})
        self.assertFalse(res.ok)
        self.assertIn("index.lock", res.errors[0])
        lock.unlink()
        self.assert_nothing_happened()

    def test_a_merge_left_open_refuses_the_write_and_stays(self):
        git(self.root, "checkout", "-q", "-b", "side")
        (self.root / "side.txt").write_text("side\n", encoding="utf-8")
        git(self.root, "add", "side.txt")
        git(self.root, "commit", "-q", "-m", "side")
        git(self.root, "checkout", "-q", "main")
        git(self.root, "merge", "-q", "--no-ff", "--no-commit", "side")
        res = self.store.update(self.doc_id, {"status": "open"})
        self.assertFalse(res.ok)
        self.assertIn("MERGE_HEAD", res.errors[0])
        self.assertTrue((self.root / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(self.store.path_of(self.doc_id).read_text(encoding="utf-8"), self.text)

    def test_a_person_s_non_utf8_file_does_not_block_other_writes(self):
        root = fakes.real_repo()
        (root / "records" / "tasks").mkdir()
        (root / "records" / "tasks" / "TASK-0900.md").write_bytes("---\ntitle: 견적\n---\n".encode("cp949"))
        res = task(RecordStore(root))
        self.assertTrue(res.ok, res.errors)


@unittest.skipIf(resource is None, "needs resource.RLIMIT_FSIZE")
class DiskFullTests(unittest.TestCase):
    """A write cut short leaves the old file, or none."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)

    def tmp_files(self) -> list[Path]:
        return list(self.root.rglob("*.tmp"))

    def test_an_update(self):
        doc_id = task(self.store).id
        before = self.store.path_of(doc_id).read_bytes()
        with disk_full_after(2000):
            res = self.store.update(doc_id, {}, body="x" * 5000)
        self.assertFalse(res.ok)
        self.assertEqual(self.store.path_of(doc_id).read_bytes(), before)
        self.assertEqual((fakes.git_status(self.root), self.tmp_files()), ("", []))

    def test_a_create(self):
        with disk_full_after(2000):
            res = self.store.create("task", title="x", owner="@jun", date="2026-12-07", fields=FIELDS, body="x" * 5000)
        self.assertFalse(res.ok)
        self.assertEqual(list((self.root / "records" / "tasks").iterdir()), [])
        self.assertEqual(fakes.git_status(self.root), "")

    def test_an_attachment(self):
        data = b"x" * 5000
        with disk_full_after(2000), self.assertRaises(OSError):
            self.store.save_attachment(data, "jpg", "receipts", dt.date(2026, 12, 7))
        rel, _ = self.store.save_attachment(data, "jpg", "receipts", dt.date(2026, 12, 7))
        self.assertEqual((self.root / rel).read_bytes(), data)   # not the half file of the first try
        self.assertEqual(self.tmp_files(), [])

    def test_a_draft_update(self):
        rel, _ = drafts.write(self.store, "a", "mail", "---\nstatus: draft\n---\n\nbody\n", "draft")
        before = (self.root / rel).read_bytes()
        with disk_full_after(100), self.assertRaises(OSError):
            drafts.update(self.store, {rel: {"status": "x" * 500}}, "update")
        self.assertEqual((self.root / rel).read_bytes(), before)


class IndexDbTests(unittest.TestCase):
    def test_a_failed_update_is_rebuilt_on_the_next_search(self):
        root = fakes.real_repo()
        store = RecordStore(root)
        task(store, "첫째")
        store.search_sql("SELECT id FROM docs")   # the index exists
        with mock.patch.object(store.script("index", "update"), "update", side_effect=OSError("database is locked")):
            task(store, "둘째")
        rows = store.search_sql("SELECT id FROM tasks ORDER BY id")[1]
        self.assertEqual(rows, [("TASK-0001",), ("TASK-0002",)])


class AgentUpdateTests(unittest.TestCase):
    def test_an_approval_given_meanwhile_is_not_overwritten(self):
        root = fakes.make_repo()
        store = RecordStore(root)
        apr = store.create("approval", title="노트북", owner="@jun", date="2026-12-07", body="x",
                           fields={"status": "requested", "approver": "@minji", "amount": 400000,
                                   "payment_method": "corp_card"}).id
        ctx = RunContext(flow="task", requester="@jun", requester_user="U0JUN", channel="D1", thread=None,
                         today=dt.date(2026, 12, 7), say=lambda *_: None)
        box = Toolbox(store, People(root), load_app_config(root), ctx, PendingQuestions(), ask_timeout=1)
        read, results = threading.Event(), []
        real_read = store.read

        def watched_read(doc_id):
            out = real_read(doc_id)
            if threading.current_thread().name == "agent":
                read.set()
            return out

        agent = threading.Thread(name="agent", target=lambda: results.append(
            box.update_record({"id": apr, "fields": {"amount": 900000}})))
        with mock.patch.object(store, "read", watched_read):
            with store.doc_lock(apr):   # the approver's click, under way
                agent.start()
                read.wait(0.3)          # an unlocked update has read the request by now
                res = store.update(apr, {"status": "approved", "decided_by": "@minji", "reviewed_by": "@minji"})
                self.assertTrue(res.ok, res.errors)
            agent.join(10)
        self.assertTrue(results[0].get("is_error"), results[0])
        self.assertEqual(store.read(apr)[0]["amount"], 400000)


class SyncWithAPersonTests(unittest.TestCase):
    """The person on the server is merging or rebasing by hand, as the conflict message asks them to."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.remote = self.root.parent / (self.root.name + "-remote.git")
        self.other = self.root.parent / (self.root.name + "-other")
        for path in (self.remote, self.other):
            self.addCleanup(shutil.rmtree, path, True)
        git(self.root.parent, "init", "-q", "--bare", "-b", "main", str(self.remote))
        (self.root / "shared.txt").write_text("one\n", encoding="utf-8")
        git(self.root, "add", "shared.txt")
        git(self.root, "commit", "-q", "-m", "shared")
        git(self.root, "remote", "add", "origin", str(self.remote))
        git(self.root, "push", "-q", "-u", "origin", "main")
        git(self.root.parent, "clone", "-q", str(self.remote), str(self.other))
        for key in ("user.name", "user.email"):
            git(self.other, "config", key, git(self.root, "config", key))
        self.store = RecordStore(self.root, git_push=True)
        self.store.sync = GitSync(self.store, delays=(), interval=3600, net_timeout=30)
        self.store.sync.request = mock.Mock()
        self.told = []
        self.store.on_sync_failure = self.told.append

    def push_from_elsewhere(self, name: str, text: str):
        (self.other / name).write_text(text, encoding="utf-8")
        git(self.other, "add", name)
        git(self.other, "commit", "-q", "-m", f"their {name}")
        git(self.other, "push", "-q")

    def test_a_resolved_merge_waiting_for_its_commit_is_left_alone(self):
        self.push_from_elsewhere("theirs.txt", "x\n")
        git(self.root, "fetch", "-q")
        git(self.root, "merge", "-q", "--no-ff", "--no-commit", "origin/main")
        self.assertFalse(self.store.sync.run_once())
        self.assertTrue((self.root / ".git" / "MERGE_HEAD").exists())
        self.assertEqual(self.store.sync.kind, "unfinished")

    def test_a_merge_begun_during_the_fetch_is_left_alone(self):
        self.push_from_elsewhere("theirs.txt", "x\n")
        task(self.store)                                  # a commit of ours: the rebase would have work to do
        net, merging = self.store.sync._net, []

        def state():
            return [git(self.root, *a) for a in (("rev-parse", "HEAD"), ("status", "--porcelain"), ("stash", "list"))]

        def fetch(*args):
            out = net(*args)
            git(self.root, "merge", "-q", "--no-ff", "--no-commit", "origin/main")
            merging.append(state())
            return out
        with mock.patch.object(self.store.sync, "_net", fetch):
            self.assertEqual(self.store.sync._attempt(), "unfinished")
        self.assertTrue((self.root / ".git" / "MERGE_HEAD").exists())
        self.assertEqual([state()], merging)

    def test_a_hand_edit_that_conflicts_with_the_remote_is_reported(self):
        doc_id = task(self.store).id
        path = self.store.path_of(doc_id)
        git(self.root, "push", "-q")
        git(self.other, "pull", "-q")
        rel = self.store.rel(path)
        theirs = (self.other / rel).read_text(encoding="utf-8").replace("견적서 보내기", "저쪽에서 고침")
        self.push_from_elsewhere(rel, theirs)
        path.write_text(path.read_text(encoding="utf-8").replace("견적서 보내기", "손으로 고치는 중"), encoding="utf-8")
        head = git(self.root, "rev-parse", "HEAD")
        self.assertFalse(self.store.sync.run_once())
        self.assertFalse(self.store.sync.run_once())   # still there: not "works again"
        self.assertEqual(self.store.sync.kind, "unfinished")
        self.assertEqual(len(self.told), 1)
        conflicted = path.read_text(encoding="utf-8")
        self.assertIn("<<<<<<<", conflicted)
        head = git(self.root, "rev-parse", "HEAD")
        res = self.store.update(doc_id, {"status": "open"})   # must not commit the markers and call it resolved
        self.assertFalse(res.ok)
        self.assertEqual((git(self.root, "rev-parse", "HEAD"), path.read_text(encoding="utf-8")), (head, conflicted))
        self.assertIn(rel, git(self.root, "diff", "--name-only", "--diff-filter=U"))

    def test_an_index_lock_during_the_rebase_is_not_a_conflict(self):
        self.push_from_elsewhere("theirs.txt", "x\n")
        (self.root / ".git" / "index.lock").touch()
        self.assertFalse(self.store.sync.run_once())
        self.assertEqual(self.store.sync.kind, "push")


if __name__ == "__main__":
    unittest.main()
