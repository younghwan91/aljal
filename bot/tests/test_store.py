import datetime as dt
import hashlib
import json
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bot import store as store_mod
from bot.store import (Change, DocLocks, GitSync, LockBusy, RecordStore, State, TreeLock, format_value, parse,
                       redact, set_fields)
from bot.tests import fakes

DOC = """---
type: task
id: TASK-0001
title: "견적서"
owner: "@jun"
status: proposed  # proposed | open
tags:
  - a
  - b
---

# 견적서
"""


class RemoveTests(unittest.TestCase):
    """Change(remove=True): a record goes in the same commit as the change that replaces it, or not at all."""

    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)
        self.ids = [self.store.create("task", title=t, owner="@jun", date="2026-12-07", fields={
            "due": "2026-12-11", "requested_by": "@minji", "source": "slack"}, body="## 할 일\n\n견적\n\n## 완료 기준\n\n끝\n").id for t in ("하나", "둘")]

    def remove(self, **fields):
        return self.store.write([Change(doc_id=self.ids[0], fields=fields), Change(doc_id=self.ids[1], remove=True)],
                                "records: one task")

    def test_removed_in_one_commit_and_kept_by_git(self):
        path = self.store.path_of(self.ids[1])
        before = len(fakes.git_log(self.root))
        res = self.remove(due="2026-12-12")
        self.assertTrue(res.ok, res.errors)
        self.assertIsNone(self.store.read(self.ids[1]))
        self.assertEqual((path.exists(), fakes.git_status(self.root), len(fakes.git_log(self.root))),
                         (False, "", before + 1))
        self.assertEqual(self.store.check_all(), {})

    def test_everything_stays_when_the_write_is_refused(self):
        def refused(**fields):
            self.assertFalse(self.remove(**fields).ok)
            self.assertIsNotNone(self.store.read(self.ids[1]))
            self.assertEqual(self.store.read(self.ids[0])[0]["due"], "2026-12-11")
        refused(due="no date")                                    # the other change is not valid
        with mock.patch.object(self.store, "commit", side_effect=store_mod.ScriptError("no")):
            refused(due="2026-12-12")
        self.assertEqual(fakes.git_status(self.root), "")
        self.assertTrue(self.store.update(self.ids[0], {}, body=f"# 하나\n\n## 할 일\n\n{self.ids[1]} 다음\n\n## 완료 기준\n\n끝\n").ok)
        self.assertEqual(self.store.referring(self.ids[1]), [self.ids[0]])
        refused(due="2026-12-12")                                 # a record names it
        path = self.store.path_of(self.ids[0])
        self.assertFalse(self.store.in_git(self.root / "none.md"))
        path.write_text(path.read_text(encoding="utf-8") + "x", encoding="utf-8")
        self.assertFalse(self.store.in_git(path))                 # a person's edit git does not have


class FrontmatterTests(unittest.TestCase):
    def test_format_value(self):
        self.assertEqual(format_value(45000), "45000")
        self.assertEqual(format_value("1234"), '"1234"')            # would read as a number
        self.assertEqual(format_value("2026-12-07"), "2026-12-07")
        self.assertEqual(format_value("2026-12-07 14:30"), '"2026-12-07 14:30"')
        self.assertEqual(format_value("@jun"), '"@jun"')
        self.assertEqual(format_value("needs_info"), "needs_info")
        self.assertEqual(format_value("true"), '"true"')
        self.assertEqual(format_value('그가 "네" 했다'), "'그가 \"네\" 했다'")
        self.assertEqual(format_value(["@a", "TASK-0001"]), '["@a", TASK-0001]')
        self.assertEqual(format_value(None), '""')

    def test_a_list_with_a_comment_inside_is_replaced_whole(self):
        doc = '---\nattendees:\n  - "@jun"\n  # 손님\n\n  - "@minji"\n# 상태\nstatus: draft\n---\n\n본문\n'
        text = set_fields(doc, {"attendees": ["@jun"]})
        self.assertEqual(text, '---\nattendees: ["@jun"]\n# 상태\nstatus: draft\n---\n\n본문\n')

    def test_a_key_with_nothing_after_it_is_empty_not_a_list(self):
        data, _ = parse("---\napproval:\nexpenses:\n  - EXP-20261205-01\nowner: x\n---\n")
        self.assertEqual(data, {"approval": None, "expenses": ["EXP-20261205-01"], "owner": "x"})

    def test_parse_and_set_fields(self):
        data, body = parse(DOC)
        self.assertEqual(data["tags"], ["a", "b"])
        text = set_fields(DOC, {"status": "open", "reviewed_by": "@jun", "tags": ["x"], "title": None})
        data, body2 = parse(text)
        self.assertEqual(data["status"], "open")
        self.assertEqual(data["reviewed_by"], "@jun")
        self.assertEqual(data["tags"], ["x"])
        self.assertNotIn("title", data)
        self.assertEqual(body2, body)
        self.assertEqual(parse(set_fields(DOC, {"amount": 1200}))[0]["amount"], 1200)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)

    def expense_fields(self, **kw):
        f = {"status": "needs_info", "amount": 12000, "merchant": "카페", "payment_method": "corp_card",
             "evidence": "card_slip", "category": "회의비", "match_state": "unmatched"}
        f.update(kw)
        return f

    def test_valid_write_is_committed_with_repo_author(self):
        before = len(fakes.git_log(self.root))
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                                fields=self.expense_fields(), body="## 내용\n\n회의\n",
                                message="records: add {ids}")
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.id, "EXP-20261207-01")
        self.assertTrue(res.committed)
        log = fakes.git_log(self.root)
        self.assertEqual(len(log), before + 1)
        self.assertEqual(log[0], f"{fakes.author(self.root)}|records: add EXP-20261207-01")
        text = (self.root / "records/expenses/EXP-20261207-01.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", text)            # optional placeholder line dropped, body replaced
        self.assertIn("# 카페", text)
        self.assertIn("amount: 12000", text)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_invalid_write_is_refused_and_rolled_back(self):
        before = fakes.git_log(self.root)
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                                fields=self.expense_fields(amount="12,000원"), body="## 내용\n\nx\n")
        self.assertFalse(res.ok)
        self.assertTrue(any("amount" in e for e in res.errors), res.errors)
        self.assertFalse((self.root / "records/expenses/EXP-20261207-01.md").exists())
        self.assertEqual(fakes.git_log(self.root), before)
        self.assertEqual(fakes.git_status(self.root), "")

    def test_missing_required_field_is_reported(self):
        f = self.expense_fields()
        del f["merchant"]
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07", fields=f, body="x")
        self.assertFalse(res.ok)
        self.assertTrue(any("merchant" in e for e in res.errors), res.errors)

    def test_invalid_update_restores_the_file(self):
        res = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                                fields=self.expense_fields(), body="x")
        path = self.root / "records/expenses/EXP-20261207-01.md"
        original = path.read_text(encoding="utf-8")
        bad = self.store.update(res.id, {"status": "recorded"})   # agent-made, final, no reviewed_by
        self.assertFalse(bad.ok)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        good = self.store.update(res.id, {"status": "recorded", "reviewed_by": "@jun"})
        self.assertTrue(good.ok, good.errors)
        self.assertEqual(self.store.read(res.id)[0]["reviewed_by"], "@jun")

    def test_multi_change_write_is_atomic(self):
        a = self.store.create("expense", title="카페", owner="@jun", date="2026-12-07",
                              fields=self.expense_fields(), body="x")
        before = fakes.git_log(self.root)
        res = self.store.write([Change(doc_id=a.id, fields={"merchant": "다른 카페"}),
                                Change(doc_id=a.id, fields={"amount": "x"})], "records: two")
        self.assertFalse(res.ok)
        self.assertEqual(self.store.read(a.id)[0]["merchant"], "카페")
        self.assertEqual(fakes.git_log(self.root), before)

    def test_attachment_path_and_hash(self):
        data = b"\xff\xd8 fake jpeg"
        rel, sha = self.store.save_attachment(data, "JPG", "receipts", dt.date(2026, 12, 7))
        self.assertEqual(sha, hashlib.sha256(data).hexdigest())
        self.assertEqual(rel, f"attachments/receipts/2026/12/{sha}.jpg")
        self.assertEqual((self.root / rel).read_bytes(), data)
        self.store.discard_attachment(rel)
        self.assertFalse((self.root / rel).exists())

    def test_without_git_writes_are_kept_but_not_committed(self):
        root = fakes.make_repo(with_git=False)
        with self.assertLogs("bot.store", "WARNING"):
            res = RecordStore(root).create("expense", title="카페", owner="@jun", date="2026-12-07",
                                           fields=self.expense_fields(), body="x")
        self.assertTrue(res.ok, res.errors)
        self.assertFalse(res.committed)


class RealScriptsTests(unittest.TestCase):
    """The store against this repository's real new.py and validate.py, for a type that exists on main."""

    def setUp(self):
        self.root = fakes.real_repo()
        self.store = RecordStore(self.root)

    BODY = ("# 회의록 도구를 바꾼다\n\n## 배경\n\n녹취 정리가 늦다.\n\n## 선택지\n\n### 1. 바꾼다\n\n- 장점: 빠르다\n"
            "- 단점: (논의되지 않음)\n\n### 2. 바꾸지 않는다(현행 유지)\n\n- 장점: 비용 없음\n- 단점: 늦다\n\n"
            "## 결정\n\n1번을 고른다.\n\n## 영향\n\n- 회의록이 빨라진다\n")

    def test_create_validates_with_the_real_scripts(self):
        res = self.store.create("decision", title="회의록 도구를 바꾼다", owner="@minji", date="2026-12-07",
                                fields={"status": "proposed", "deciders": ["@minji"]}, body=self.BODY)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.id, "DEC-0001")
        data, _ = self.store.read("DEC-0001")
        self.assertEqual((data["created_by"], data["deciders"]), ("agent", ["@minji"]))
        self.assertNotIn("supersedes", data)    # optional template lines were dropped

    def test_real_validator_refuses_agent_finalising(self):
        res = self.store.create("decision", title="회의록 도구를 바꾼다", owner="@minji", date="2026-12-07",
                                fields={"status": "accepted", "deciders": ["@minji"]}, body=self.BODY)
        self.assertFalse(res.ok)
        self.assertTrue(any("reviewed_by" in e for e in res.errors), res.errors)
        self.assertFalse((self.root / "records/decisions/DEC-0001.md").exists())


TASK = {"type": "task", "title": "견적서", "date": "2026-12-07", "owner": "@jun", "status": "open",
        "created_by": "human", "requested_by": "@minji", "due": "2026-12-20", "source": "slack"}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


class IndexTests(unittest.TestCase):
    """The in-memory index: loaded once, refreshed when git HEAD moves or after the store's own writes."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.store = RecordStore(self.root)

    def test_reads_follow_head_and_own_writes(self):
        self.assertEqual(self.store.all_of("task"), [])
        fakes.write_record(self.root, "tasks", {**TASK, "id": "TASK-0001"})        # committed by someone else
        self.assertEqual([t["id"] for t in self.store.all_of("task")], ["TASK-0001"])
        res = self.store.update("TASK-0001", {"status": "doing"})
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(self.store.all_of("task")[0]["status"], "doing")
        res = self.store.create("task", title="두 번째", owner="@jun", date="2026-12-07",
                                fields={"requested_by": "@minji", "due": "2026-12-20", "source": "slack"}, body="x")
        self.assertTrue(res.ok, res.errors)
        self.assertEqual([t["id"] for t in self.store.all_of("task")], ["TASK-0001", "TASK-0002"])

    def test_uncommitted_edits_wait_for_head_but_new_files_are_found(self):
        path = fakes.write_record(self.root, "tasks", {**TASK, "id": "TASK-0001"})
        self.assertEqual(self.store.all_of("task")[0]["status"], "open")
        path.write_text(path.read_text(encoding="utf-8").replace("status: open", "status: doing"), encoding="utf-8")
        self.assertEqual(self.store.all_of("task")[0]["status"], "open")   # HEAD did not move
        self.assertEqual(self.store.read("TASK-0001")[0]["status"], "doing")   # one file is read from disk
        fakes.write_record(self.root, "tasks", {**TASK, "id": "TASK-0002"}, commit=False)
        self.assertIsNotNone(self.store.path_of("TASK-0002"))
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "hand edit")
        self.assertEqual([t["status"] for t in self.store.all_of("task")], ["doing", "open"])

    def test_head_is_read_from_files(self):
        head = self.store.head()
        self.assertEqual(head, "refs/heads/main@" + git(self.root, "rev-parse", "HEAD"))
        git(self.root, "pack-refs", "--all")
        self.assertEqual(self.store.head(), head)
        self.assertIsNone(RecordStore(fakes.make_repo(with_git=False)).head())

    def test_returned_dicts_are_copies(self):
        fakes.write_record(self.root, "tasks", {**TASK, "id": "TASK-0001", "tags": ["a"]})
        self.store.all_of("task")[0]["tags"].append("b")
        self.assertEqual(self.store.all_of("task")[0]["tags"], ["a"])

    def test_without_git_every_read_checks_the_files(self):
        root = fakes.make_repo(with_git=False)
        store = RecordStore(root)
        self.assertEqual(store.all_of("task"), [])
        fakes.write_record(root, "tasks", {**TASK, "id": "TASK-0001"})
        self.assertEqual(len(store.all_of("task")), 1)


class InProcessTests(unittest.TestCase):
    """new.py, validate.py and index.py run in process; an older repo's scripts still run as before."""

    def test_no_subprocess_but_git_with_the_real_scripts(self):
        root = fakes.real_repo()
        store = RecordStore(root)
        store.all_of("task")
        calls = []
        real = subprocess.run

        def spy(cmd, *a, **kw):
            calls.append(cmd)
            return real(cmd, *a, **kw)
        with mock.patch.object(store_mod.subprocess, "run", spy):
            res = store.create("decision", title="회의록 도구를 바꾼다", owner="@minji", date="2026-12-07",
                               fields={"status": "proposed", "deciders": ["@minji"]}, body=RealScriptsTests.BODY)
        self.assertTrue(res.ok and res.committed, res.errors)
        self.assertEqual({c[0] for c in calls}, {"git"})
        self.assertEqual(fakes.git_status(root), "")   # no __pycache__ left in the records repo
        hits = store.search_sql("SELECT id FROM docs WHERE type = 'decision'")
        self.assertEqual(hits, (["id"], [("DEC-0001",)]))

    def test_an_older_repo_runs_its_scripts(self):
        root = fakes.make_repo(in_process=False)
        store = RecordStore(root)
        with mock.patch.object(store, "run_script", wraps=store.run_script) as run:
            res = store.create("task", title="x", owner="@jun", date="2026-12-07",
                               fields={"requested_by": "@minji", "due": "2026-12-20", "source": "slack"}, body="x")
            bad = store.update(res.id, {"status": "done"})
        self.assertTrue(res.ok, res.errors)
        self.assertFalse(bad.ok)
        self.assertEqual([c.args[0] for c in run.call_args_list], ["new.py", "validate.py", "validate.py"])

    def test_scripts_changed_by_a_pull_are_imported_again(self):
        root = fakes.make_repo()
        store = RecordStore(root)
        store.all_of("task")
        first = store._script("validate")
        self.assertIs(store._script("validate"), first)
        path = root / "scripts" / "validate.py"
        path.write_text(path.read_text(encoding="utf-8") + "\nNEW_RULE = 1\n", encoding="utf-8")
        fakes.write_record(root, "tasks", {**TASK, "id": "TASK-0001"})   # a commit: HEAD moves
        store.all_of("task")
        self.assertTrue(store._script("validate").NEW_RULE)

    def test_validator_sees_other_writes_in_progress_as_before(self):
        root = fakes.real_repo()
        store = RecordStore(root)
        store._pend([root / "records/decisions/DEC-0009.md"], True)
        with mock.patch.object(store, "_validator_obj", wraps=store._validator_obj):
            v = store._validator_obj()
            with mock.patch.object(v, "errors", wraps=v.errors) as errors:
                store.create("decision", title="x", owner="@minji", date="2026-12-07",
                             fields={"status": "proposed", "deciders": ["@minji"]}, body=RealScriptsTests.BODY)
        self.assertEqual(errors.call_args.kwargs["hold"], [root / "records/decisions/DEC-0009.md"])


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.real_repo()
        shutil.rmtree(self.root / "records")
        shutil.copytree(fakes.REPO / "examples" / "records", self.root / "records")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "examples")
        self.store = RecordStore(self.root)

    def test_search_and_prep_from_memory_match_the_cli(self):
        ids = [h["id"] for h in self.store.search("노트북", "approval")]
        self.assertEqual(ids, ["APR-0001"])
        proc = self.store.run_script("search.py", "노트북", "--type", "approval", "--json")
        self.assertIn('"APR-0001"', proc.stdout)                    # index.db was built on the first read
        b = self.store.prep("한빛정밀", dt.date(2026, 12, 8))
        self.assertTrue(b["found"])
        cli = self.store.run_script("prep.py", "--json", "--today", "2026-12-08", "--", "한빛정밀")
        self.assertEqual(b, json.loads(cli.stdout))

    def test_a_write_is_searchable_at_once(self):
        res = self.store.create("decision", title="물류 창고 계약", owner="@minji", date="2026-12-14",
                                fields={"status": "proposed", "deciders": ["@minji"]}, body=RealScriptsTests.BODY)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual([h["id"] for h in self.store.search("물류 창고")], [res.id])
        names, rows = self.store.search_sql(f"SELECT title FROM docs WHERE id = '{res.id}'")
        self.assertEqual(rows, [("물류 창고 계약",)])

    def test_no_search_in_the_repo(self):
        with self.assertRaises(store_mod.ScriptError):
            RecordStore(fakes.make_repo()).search("x")


class LockTests(unittest.TestCase):
    def test_same_key_waits_other_keys_do_not(self):
        locks = DocLocks(timeout=0.3)
        inside = threading.Event()
        release = threading.Event()

        def hold():
            with locks.hold("TASK-0001"):
                inside.set()
                release.wait(5)
        t = threading.Thread(target=hold)
        t.start()
        inside.wait(5)
        with locks.hold("TASK-0002"):
            pass
        with self.assertRaises(LockBusy):
            with locks.hold("TASK-0002", "TASK-0001"):
                pass
        release.set()
        t.join(5)
        with locks.hold("TASK-0001", "TASK-0002"):
            with locks.hold("TASK-0001"):   # reentrant
                pass
        self.assertEqual(len(locks), 0)      # nothing held: the table is empty again

    def test_crossed_holders_do_not_deadlock(self):
        locks = DocLocks(timeout=1.0)
        both = threading.Barrier(2)
        results = []

        def run(mine, theirs):
            with locks.hold(mine):
                both.wait(5)
                try:
                    with locks.hold(theirs):
                        results.append("ok")
                except LockBusy:
                    results.append("busy")
        ts = [threading.Thread(target=run, args=a) for a in (("A", "B"), ("B", "A"))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertFalse(any(t.is_alive() for t in ts))
        self.assertEqual(len(results), 2)
        self.assertIn("busy", results)    # the first to give up lets the other one through, or both give up

    def test_exclusive_waits_for_shared_and_blocks_new_ones(self):
        tree = TreeLock()
        order = []
        with tree.shared():
            done = threading.Event()

            def excl():
                with tree.exclusive(5):
                    order.append("exclusive")
                done.set()
            t = threading.Thread(target=excl)
            t.start()
            time.sleep(0.05)
            with tree.shared():       # reentrant while an exclusive holder waits
                order.append("nested shared")
            self.assertEqual(order, ["nested shared"])
        done.wait(5)
        self.assertEqual(order, ["nested shared", "exclusive"])
        with tree.shared():
            with self.assertRaises(LockBusy):
                with tree.exclusive(0.05):
                    pass

    def test_parallel_creates_get_distinct_ids_and_commits(self):
        root = fakes.make_repo()
        store = RecordStore(root)
        before = len(fakes.git_log(root))
        results = []

        def create(n):
            results.append(store.create("task", title=f"할 일 {n}", owner="@jun", date="2026-12-07",
                                        fields={"requested_by": "@minji", "due": "2026-12-20", "source": "slack"},
                                        body="x"))
        ts = [threading.Thread(target=create, args=(n,)) for n in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertTrue(all(r.ok and r.committed for r in results), [r.errors for r in results])
        self.assertEqual(sorted(r.id for r in results), ["TASK-0001", "TASK-0002", "TASK-0003", "TASK-0004"])
        self.assertEqual(len(fakes.git_log(root)), before + 4)
        self.assertEqual(fakes.git_status(root), "")


class SyncTests(unittest.TestCase):
    """GitSync against a bare remote: push after commit, retries, and a conflict that keeps the local commit."""

    def setUp(self):
        self.root = fakes.make_repo()
        self.remote = self.root.parent / (self.root.name + "-remote.git")
        git(self.root.parent, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.addCleanup(shutil.rmtree, self.remote, True)
        git(self.root, "remote", "add", "origin", str(self.remote))
        git(self.root, "push", "-q", "-u", "origin", "main")
        self.store = RecordStore(self.root, git_push=True)
        self.store.sync = GitSync(self.store, delays=(0, 0), interval=3600, net_timeout=30)
        self.told = []
        self.store.on_sync_failure = self.told.append
        self.store.sync.request = mock.Mock()   # tests run the sync themselves; one test starts the worker

    def remote_log(self):
        return git(self.root, "--git-dir", str(self.remote), "log", "--format=%s", "main").splitlines()

    def create(self, title="x"):
        return self.store.create("task", title=title, owner="@jun", date="2026-12-07",
                                 fields={"requested_by": "@minji", "due": "2026-12-20", "source": "slack"},
                                 body="x", message="records: add {ids}")

    def test_commit_answers_first_and_the_worker_pushes(self):
        res = self.create()
        self.assertTrue(res.committed)
        self.store.sync.request.assert_called_once()
        self.assertNotIn("records: add TASK-0001", self.remote_log())   # not pushed inside the write
        GitSync.request(self.store.sync)                                # the real worker thread
        self.addCleanup(self.store.sync.stop)
        for _ in range(200):
            if "records: add TASK-0001" in self.remote_log():
                break
            time.sleep(0.05)
        self.assertEqual(self.remote_log()[0], "records: add TASK-0001")
        self.assertIsNone(self.store.sync_problem())

    def test_remote_changes_are_rebased_and_read(self):
        other = self.clone()
        fakes.write_record(other, "tasks", {**TASK, "id": "TASK-0007"})
        git(other, "push", "-q")
        self.create()
        self.assertTrue(self.store.sync.run_once())
        self.assertEqual(self.remote_log()[:2], ["records: add TASK-0001", "add TASK-0007"])
        self.assertEqual(sorted(t["id"] for t in self.store.all_of("task")), ["TASK-0001", "TASK-0007"])

    def test_a_sync_waits_for_a_write_before_it_rebases(self):
        other = self.clone()
        fakes.write_record(other, "tasks", {**TASK, "id": "TASK-0007"})
        git(other, "push", "-q")
        fetched, done = threading.Event(), []
        net = self.store.sync._net

        def fetch(*args):
            out = net(*args)
            fetched.set()
            return out
        head = git(self.root, "rev-parse", "HEAD")
        with mock.patch.object(self.store.sync, "_net", fetch):
            worker = threading.Thread(target=lambda: done.append(self.store.sync._attempt()))
            with self.store.writing():
                worker.start()
                self.assertTrue(fetched.wait(30))
                worker.join(0.5)                     # without the lock the rebase would be over by now
                self.assertEqual((done, git(self.root, "rev-parse", "HEAD")), ([], head))
            worker.join(30)
        self.assertEqual(done, ["ok"])
        self.assertNotEqual(git(self.root, "rev-parse", "HEAD"), head)

    def clone(self):
        other = self.root.parent / (self.root.name + "-other")
        git(self.root.parent, "clone", "-q", str(self.remote), str(other))
        self.addCleanup(shutil.rmtree, other, True)
        for key in ("user.name", "user.email"):
            git(other, "config", key, git(self.root, "config", key))
        return other

    def test_conflict_keeps_the_local_commit_and_tells_the_admin_once(self):
        self.create("우리 쪽")
        other = self.clone()
        fakes.write_record(other, "tasks", {**TASK, "id": "TASK-0001", "title": "저쪽"})
        git(other, "push", "-q")
        mine = git(self.root, "rev-parse", "HEAD")
        self.assertFalse(self.store.sync.run_once())
        self.assertFalse(self.store.sync.run_once())
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), mine)     # local commit kept, not rebased
        self.assertEqual(fakes.git_status(self.root), "")              # no rebase left half done
        self.assertEqual(len(self.told), 1)
        self.assertTrue(self.told[0].startswith("원격 동기화 실패"))
        self.assertEqual(self.store.sync_problem(), self.told[0])
        self.assertEqual(self.store.read("TASK-0001")[0]["title"], "우리 쪽")

    def test_unreachable_remote_is_retried_then_reported_and_recovers(self):
        self.create()
        moved = self.remote.with_name(self.remote.name + ".away")
        self.remote.rename(moved)
        with mock.patch.object(self.store.sync, "_attempt", wraps=self.store.sync._attempt) as attempt:
            self.assertFalse(self.store.sync.run_once())
        self.assertEqual(attempt.call_count, 3)                     # first try + one per delay
        self.assertEqual(len(self.told), 1)
        self.assertIn("원격 동기화 실패", self.store.sync_problem())
        moved.rename(self.remote)
        self.assertTrue(self.store.sync.run_once())
        self.assertIsNone(self.store.sync_problem())
        self.assertEqual(self.remote_log()[0], "records: add TASK-0001")

    def test_credentials_never_reach_the_log(self):
        self.assertEqual(redact("fatal: unable to access 'https://bot:ghp_secret@github.com/acme/records.git/'"),
                         "fatal: unable to access 'https://***@github.com/acme/records.git/'")
        with mock.patch.object(self.store.sync, "_net", return_value=subprocess.CompletedProcess(
                [], 128, "", "fatal: https://bot:ghp_secret@github.com/x")), \
                self.assertLogs("bot.store", "WARNING") as logs:
            self.store.sync.run_once()
        self.assertNotIn("ghp_secret", "\n".join(logs.output))
        self.assertNotIn("ghp_secret", self.told[0])


class StateTests(unittest.TestCase):
    def test_sent_and_cards(self):
        root = fakes.make_repo(with_git=False)
        st = State(root / ".aljal" / "state.db")
        self.assertFalse(st.was_sent("k"))
        st.mark_sent("k")
        st.mark_sent("k")
        self.assertTrue(State(root / ".aljal" / "state.db").was_sent("k"))
        st.set_card("TASK-0001", "D1", "1.2")
        self.assertEqual(st.card("TASK-0001"), ("D1", "1.2"))


if __name__ == "__main__":
    unittest.main()
