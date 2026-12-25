"""The store when things go wrong: hostile field values, a commit that fails, a disk that fills, a person working in
the records repo, and the sync meeting their half-done merge."""
from __future__ import annotations

import contextlib
import datetime as dt
import os
import shutil
import signal
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bot import cards, drafts
from bot.actions import Actions
from bot.agent import PendingQuestions, RunContext, Toolbox, call_tool
from bot.config import load_app_config
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import NOT_STORED, GitSync, RecordStore, State, parse
from bot.tests import fakes
from bot.tests.test_actions import APPROVAL, APPROVAL_BODY, MINJI, press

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
        for write in (lambda: task(self.store, "둘째"), lambda: self.store.update(self.doc_id, {"status": "open"})):
            with self.assertLogs("bot.store", "WARNING") as logs:
                res = write()
            self.assertFalse(res.ok)
            self.assertFalse(res.committed)
            self.assertEqual(res.errors, [NOT_STORED])
            self.assertIn("hook says no", logs.output[0])
            self.assert_nothing_happened()

    def test_staff_read_one_korean_sentence_and_the_log_the_rest(self):
        lock = self.root / ".git" / "index.lock"
        lock.touch()
        slack = fakes.FakeSlack()
        actions = Actions(self.store, People(self.root), SlackMessenger(slack), State(self.root / ".aljal/state.db"),
                          lambda: load_app_config(self.root))
        with self.assertLogs("bot.store", "WARNING") as logs:
            self.assertEqual(actions.on_click(press(cards.TASK_DONE, self.doc_id, "U0JUN")), "invalid")
        said = slack.named("chat_postEphemeral")[-1]["text"]
        self.assertEqual(said, NOT_STORED)
        self.assertIn("index.lock", logs.output[0])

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
        with self.assertLogs("bot.store", "WARNING") as logs:
            res = self.store.update(self.doc_id, {"status": "open"})
        self.assertFalse(res.ok)
        self.assertIn("index.lock", logs.output[0])
        lock.unlink()
        self.assert_nothing_happened()

    def test_a_merge_left_open_refuses_the_write_and_stays(self):
        git(self.root, "checkout", "-q", "-b", "side")
        (self.root / "side.txt").write_text("side\n", encoding="utf-8")
        git(self.root, "add", "side.txt")
        git(self.root, "commit", "-q", "-m", "side")
        git(self.root, "checkout", "-q", "main")
        git(self.root, "merge", "-q", "--no-ff", "--no-commit", "side")
        with self.assertLogs("bot.store", "WARNING") as logs:
            res = self.store.update(self.doc_id, {"status": "open"})
        self.assertFalse(res.ok)
        self.assertIn("MERGE_HEAD", logs.output[0])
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


class AgentBodyTests(unittest.TestCase):
    """The model sends a record's whole body: one written from an older read must not erase what came in between."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)
        self.doc_id = task(self.store).id
        self.box = self.toolbox()

    def toolbox(self, **kw) -> Toolbox:
        ctx = RunContext(flow="ask", requester="@minji", requester_user="U0MINJI", channel="D1", thread=None,
                         today=dt.date(2026, 12, 7), private=True, **kw)
        return Toolbox(self.store, People(self.root), load_app_config(self.root), ctx, PendingQuestions())

    def body(self) -> str:
        return self.store.read(self.doc_id)[1]

    def press(self, line: str = "- 기한 변경"):
        res = self.store.update(self.doc_id, {"due": "2026-12-24"}, body=self.body() + f"\n{line}\n")
        self.assertTrue(res.ok, res.errors)

    def write(self, body: str, box: Toolbox | None = None, **fields) -> tuple[str, bool]:
        return call_tool(box or self.box, self.root, "update_record", {"id": self.doc_id, "body": body, "fields": fields})

    def read_file(self, **args) -> str:
        return call_tool(self.box, self.root, "read_file", {"path": f"records/tasks/{self.doc_id}.md", **args})[0]

    def test_a_line_added_after_the_read_is_kept(self):
        self.read_file()
        old = self.body()
        self.press()
        out, failed = self.write(old.replace("메일 발송", "메일과 카탈로그 발송"))
        self.assertTrue(failed)
        self.assertIn("read_file", out)
        self.assertIn(f"records/tasks/{self.doc_id}.md", out)
        self.assertIn("기한 변경", self.body())
        self.assertTrue(self.write(old)[1])                       # again without reading: still refused
        self.read_file(limit=3)                                   # nor does a part of the file do
        self.assertTrue(self.write(old)[1])
        self.assertIn("기한 변경", self.read_file())
        self.assertFalse(self.write(self.body().replace("메일 발송", "메일과 카탈로그 발송"))[1])
        self.assertIn("기한 변경", self.body())
        self.assertIn("카탈로그", self.body())

    def test_a_body_seen_some_other_way_counts_from_the_start_of_the_run(self):
        old = self.body()
        self.press()
        self.assertTrue(self.write(old)[1])
        self.assertIn("기한 변경", self.body())

    def test_nobody_else_wrote(self):
        self.assertFalse(self.write("# 하나\n")[1])               # never read, and the run's own updates
        self.assertFalse(self.write("# 둘\n")[1])
        self.press()                                              # fields only: no body to lose
        out, failed = call_tool(self.box, self.root, "update_record", {"id": self.doc_id, "fields": {"due": "2026-12-25"}})
        self.assertFalse(failed, out)
        self.assertTrue(self.write("# 셋\n")[1])                   # which does not make the other one's line known
        made, _ = call_tool(self.box, self.root, "create_record", {
            "type": "task", "title": "새 일", "owner": "@jun", "date": "2026-12-07", "body": "x",
            "fields": {"due": "2026-12-20"}})
        self.assertIn("TASK-0002", made)
        self.doc_id = "TASK-0002"
        self.assertFalse(self.write("# 새 일\n\n고침\n")[1])

    def test_a_conversation_that_goes_on_remembers_what_it_read(self):
        self.read_file()
        old = self.body()
        self.press()
        later = self.toolbox(bodies=self.box.ctx.bodies)          # staff_runner.py hands them to the next turn
        self.assertTrue(self.write(old, later)[1])
        self.assertIn("기한 변경", self.body())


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

    # ------------------------------------------------------------------ while the rebase changes files

    def approval(self) -> str:
        """An approval as the remote has it (requested), approved here and not pushed yet; its button's value."""
        fakes.write_record(self.root, "approvals", dict(APPROVAL), APPROVAL_BODY)
        git(self.root, "push", "-q")
        git(self.other, "pull", "-q")
        self.push_from_elsewhere("theirs.txt", "x\n")
        self.assertTrue(self.store.update("APR-0001", {"status": "approved", "decided_by": "@minji",
                                                       "reviewed_by": "@minji"}).ok)
        return "APR-0001"

    def hold_rebase(self):
        """(reached, go on): git stops where the files are the remote's, as a slow disk or many commits do."""
        at, go, hook = (self.root / ".git" / n for n in ("held", "go", "hooks/post-checkout"))
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch '{at}'\nfor i in $(seq 1000); do [ -e '{go}' ] && exit 0; sleep 0.01; done\n",
                        encoding="utf-8")
        hook.chmod(0o755)
        git(self.root, "config", "core.hooksPath", str(hook.parent))   # this throwaway repo only
        self.addCleanup(go.touch)
        return at, go

    def test_a_read_during_the_rebase_waits_for_the_local_version(self):
        self.approval()
        at, go = self.hold_rebase()
        sync = threading.Thread(target=self.store.sync.run_once)
        sync.start()
        fakes.wait_until(at.exists)
        self.assertIn("status: requested", (self.root / "records/approvals/APR-0001.md").read_text(encoding="utf-8"))
        seen = []
        ways = {"read": lambda: self.store.read("APR-0001")[0]["status"],
                "all_of": lambda: self.store.all_of("approval")[0]["status"],
                "locked": self.locked_read}
        readers = [threading.Thread(target=lambda n=n, f=f: seen.append((n, f()))) for n, f in ways.items()]
        for t in readers:
            t.start()
        time.sleep(0.2)
        go.touch()
        for t in (*readers, sync):
            t.join(20)
        self.assertEqual(sorted(seen), [(n, "approved") for n in sorted(ways)])
        self.assertIsNone(self.store.sync.kind)

    def locked_read(self) -> str:
        with self.store.doc_lock("APR-0001"):
            return self.store.read("APR-0001")[0]["status"]

    def test_a_press_is_over_before_the_rebase_begins(self):
        """What a press read is still true when it writes: a remote edit that came between would be overwritten."""
        doc_id = task(self.store).id
        git(self.root, "push", "-q")
        git(self.other, "pull", "-q")
        rel = self.store.rel(self.store.path_of(doc_id))
        self.push_from_elsewhere(rel, (self.other / rel).read_text(encoding="utf-8").replace(
            "견적서 보내기", "견적서 보내기\n부가세 별도"))
        sync = threading.Thread(target=self.store.sync.run_once)
        with self.store.doc_lock(doc_id):
            body = self.store.read(doc_id)[1]
            sync.start()
            sync.join(1)
            res = self.store.update(doc_id, {"status": "open"}, body=body + "\n- 수락함\n")
            self.assertTrue(res.ok, res.errors)
        sync.join(20)
        body = self.store.read(doc_id)[1]
        self.assertIn("부가세 별도", body)
        self.assertIn("- 수락함", body)

    def test_neither_a_fetch_nor_a_waiting_rebase_holds_up_a_read(self):
        self.approval()
        net, held, fetching = self.store.sync._net, threading.Event(), threading.Event()

        def fetch(*args):
            fetching.set()
            held.wait(10)
            return net(*args)
        took = []

        def read():
            began = time.monotonic()
            self.store.read("APR-0001")
            took.append(time.monotonic() - began)
        with mock.patch.object(self.store.sync, "_net", fetch):
            sync = threading.Thread(target=self.store.sync.run_once)
            sync.start()
            self.assertTrue(fetching.wait(10))
            read()
            with self.store.doc_lock("TASK-0099"):       # a press in a slow chat call: the rebase waits for it
                held.set()
                time.sleep(0.3)
                other = threading.Thread(target=lambda: (read(), self.locked_read(), took.append(0.0)))
                other.start()
                other.join(5)
                self.assertFalse(other.is_alive())       # another record's press goes on as well
            sync.join(20)
        self.assertEqual(len(took), 3)
        self.assertLess(max(took), 0.2)

    def test_a_stream_of_reads_does_not_keep_the_rebase_out(self):
        self.approval()
        sync = threading.Thread(target=self.store.sync.run_once)
        sync.start()
        end = time.monotonic() + 10
        while sync.is_alive() and time.monotonic() < end:
            self.store.read("APR-0001")
        self.assertFalse(sync.is_alive())
        self.assertIsNone(self.store.sync.kind)

    def test_presses_reads_and_rebases_at_once_do_not_deadlock(self):
        self.approval()
        ids = [task(self.store, f"일 {n}").id for n in range(3)]
        stop, errors = time.monotonic() + 3, []

        def press_two(n):
            while time.monotonic() < stop:
                a, b = ((0, 1), (1, 2), (0, 2))[n]
                a, b = ids[a], ids[b]
                with self.store.doc_lock(a):              # one inside the other, as an expense and its approval
                    self.store.read(b)
                    with self.store.doc_lock(b):
                        if not (res := self.store.update(a, {"due": f"2026-12-{20 + n}"})).ok:
                            errors.append(res.errors)

        def look():
            while time.monotonic() < stop:
                if self.store.read("APR-0001")[0]["status"] != "approved":
                    errors.append("an old version was read")
                self.store.check_all()

        def pull():
            n = 0
            while time.monotonic() < stop:
                self.push_from_elsewhere("theirs.txt", f"{(n := n + 1)}\n")
                self.store.sync.run_once()
                git(self.other, "pull", "-q", "--rebase")
        threads = [threading.Thread(target=press_two, args=(n,), daemon=True) for n in range(3)]
        threads += [threading.Thread(target=f, daemon=True) for f in (look, look, pull)]
        with mock.patch.object(self.store.locks, "timeout", 10):
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertFalse([t for t in threads if t.is_alive()])
        self.assertEqual(errors, [])

    # ------------------------------------------------------------------ a rebase that was cut off

    def kill_rebase(self):
        """kill -9 of the bot and its git in the middle of the background rebase."""
        at, go = self.hold_rebase()
        pid = os.fork()
        if pid == 0:
            os.setpgid(0, 0)
            threading.Thread(target=lambda: (fakes.wait_until(at.exists), os.killpg(0, signal.SIGKILL))).start()
            self.store.sync.run_once()
            os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), -signal.SIGKILL)
        git(self.root, "config", "--unset", "core.hooksPath")
        self.assertTrue((self.root / ".git" / "rebase-merge").exists())

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_the_bot_takes_back_its_own_rebase(self):
        self.approval()
        (self.root / "shared.txt").write_text("a person's edit\n", encoding="utf-8")   # stashed by the rebase
        head = git(self.root, "rev-parse", "HEAD")
        self.kill_rebase()
        git(self.root, "rm", "-q", "--cached", "theirs.txt")                           # cut in the middle of a checkout:
        (self.root / ".git" / "index.lock").touch()                                    # not listed yet, and still locked
        (self.root / "mine.txt").write_text("a person's new file\n", encoding="utf-8")
        store = RecordStore(self.root)
        store.INDEX_LOCK_DELAYS = (0.01,)
        store.recover_rebase()
        self.assertIsNone(store.unfinished())
        self.assertEqual((git(self.root, "rev-parse", "HEAD"), git(self.root, "branch", "--show-current")), (head, "main"))
        self.assertEqual(store.read("APR-0001")[0]["status"], "approved")
        self.assertEqual((self.root / "shared.txt").read_text(encoding="utf-8"), "a person's edit\n")
        self.assertTrue((self.root / "mine.txt").exists())
        self.assertTrue(store.update("APR-0001", {"status": "purchased"}).ok)
        self.assertTrue(self.store.sync.run_once())
        self.assertEqual(self.told, [])

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_the_next_sync_takes_it_back_too(self):
        self.approval()
        self.kill_rebase()
        self.assertTrue(self.store.sync.run_once())
        self.assertEqual(self.store.read("APR-0001")[0]["status"], "approved")
        self.assertEqual(self.told, [])

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_rebase_a_person_began_after_the_kill_is_left_alone(self):
        self.approval()
        self.kill_rebase()
        git(self.root, "rebase", "--abort")
        env = {**os.environ, "GIT_SEQUENCE_EDITOR": "sed -i 's/^pick/edit/'"}
        subprocess.run(["git", "-C", str(self.root), "rebase", "-q", "-i", "@{u}"], check=True, capture_output=True, env=env)
        self.store.recover_rebase()
        self.assertEqual(self.store.unfinished(), "rebase-merge")
        self.assertFalse(self.store.sync.run_once())
        self.assertEqual(self.store.unfinished(), "rebase-merge")
        self.assertEqual(self.store.sync.kind, "unfinished")

    def test_a_rebase_cut_before_it_moved_anything(self):
        self.approval()
        shared = self.root / "shared.txt"
        shared.write_text("a person's edit\n", encoding="utf-8")
        with self.store.own_rebase():                       # what git has done by then: the edit is stashed
            state = self.root / ".git" / "rebase-merge"
            state.mkdir()
            (state / "autostash").write_text(git(self.root, "stash", "create") + "\n", encoding="utf-8")
            git(self.root, "checkout", "-q", "--", "shared.txt")
        self.store.recover_rebase()
        self.assertIsNone(self.store.unfinished())
        self.assertEqual(shared.read_text(encoding="utf-8"), "a person's edit\n")


if __name__ == "__main__":
    unittest.main()
