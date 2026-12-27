"""Tests for scripts/catchup.py (the records half of '놓친 거'): on the shipped examples, and on a small
git repository whose history says what each status was before --since."""
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import catchup  # noqa: E402
import report  # noqa: E402

EXAMPLES = ROOT / "examples" / "records"
KST = dt.timezone(dt.timedelta(hours=9))


def run(*argv) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        catchup.main([*argv])
    return out.getvalue()


def record(folder: Path, data: dict) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in data.items()] + ["---", "", "# x", ""]
    path = folder / f"{data['id']}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def git(root: Path, *args: str, when: str | None = None) -> None:
    env = dict(os.environ)
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


def identity() -> tuple[str, str]:
    def get(key):
        return subprocess.run(["git", "-C", str(ROOT), "config", "--get", key], capture_output=True,
                              text=True).stdout.strip()
    return get("user.name") or "Records Bot", get("user.email") or "records-bot@example.com"


class ExampleTests(unittest.TestCase):
    def test_new_decisions_tasks_and_approvals_since_a_day(self):
        docs = report.load(EXAMPLES)
        data = catchup.build(docs, catchup.parse_since("2026-12-07", KST), "@jun", before=None)
        self.assertEqual([x["doc"] for x in data["decisions"]], ["DEC-0002", "DEC-0003"])   # team-wide, 12/7 on
        self.assertTrue(all(x["date"] >= "2026-12-07" for x in data["tasks"]))
        self.assertTrue(all(x["doc"].startswith("TASK-") for x in data["tasks"]))
        self.assertEqual(data["source"], "fields")

    def test_approvals_waiting_for_the_approver(self):
        docs = [{"path": Path("APR-0009.md"), "body": "", "data": {
            "type": "approval", "id": "APR-0009", "title": "노트북", "date": "2026-12-10", "owner": "@jun",
            "status": "requested", "approver": "@minji", "amount": 1500000, "needed_by": "2026-12-20"}}]
        data = catchup.build(docs, catchup.parse_since("2026-12-08", KST), "@minji", before=None)
        self.assertEqual([x["doc"] for x in data["approvals"]], ["APR-0009"])
        text = catchup.to_markdown(data, catchup.parse_since("2026-12-08", KST), "@minji")
        self.assertIn("- APR-0009 노트북 1,500,000원 (@jun 요청, 2026-12-20까지 필요)", text)
        self.assertEqual(catchup.build(docs, catchup.parse_since("2026-12-11", KST), "@minji")["approvals"], [])

    def test_who_leaves_is_only_in_a_persons_own_catch_up(self):
        docs = [{"path": Path("OFF-1.md"), "body": "", "data": {
            "type": "offboarding", "id": "OFF-20261231-jun", "title": "@jun", "date": "2026-12-10", "owner": "@minji",
            "status": "done", "done_at": "2026-12-10"}}]
        for owner, listed in ((None, []), ("@minji", ["OFF-20261231-jun"])):
            data = catchup.build(docs, catchup.parse_since("2026-12-08", KST), owner)
            self.assertEqual([x["doc"] for x in data["changes"]], listed)

    def test_nothing_changed(self):
        text = run(str(EXAMPLES), "--owner", "@jun", "--since", "2027-06-01")
        self.assertIn("# 놓친 기록 6/1 이후 · @jun", text)
        self.assertIn("그동안 바뀐 기록이 없습니다.", text)

    def test_moment_and_chat_format(self):
        text = run(str(EXAMPLES), "--owner", "@jun", "--since", "2026-12-07T14:03:00+09:00", "--format", "slack")
        self.assertEqual(text.splitlines()[0], "*놓친 기록 12/7 14:03 이후 · <@U01EXAMPLE2>*")   # INV-PEOPLE
        self.assertIn("*새 결정", text)

    def test_bad_since(self):
        with self.assertRaises(SystemExit):
            run(str(EXAMPLES), "--since", "지난주")


class GitTests(unittest.TestCase):
    """Statuses before --since come from the last commit before it."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="aljal-catchup-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        rec = self.root / "records"
        record(rec / "tasks", {"type": "task", "id": "TASK-0001", "title": "견적서 보내기", "date": "2026-12-01",
                               "owner": "@jun", "requested_by": "@minji", "status": "open", "due": "2026-12-12"})
        record(rec / "tasks", {"type": "task", "id": "TASK-0002", "title": "회의실 예약", "date": "2026-12-01",
                               "owner": "@seoyeon", "requested_by": "@minji", "status": "open"})
        record(rec / "approvals", {"type": "approval", "id": "APR-0001", "title": "모니터", "date": "2026-12-02",
                                   "owner": "@jun", "approver": "@minji", "status": "requested", "amount": 640000})
        name, email = identity()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", name)
        git(self.root, "config", "user.email", email)
        git(self.root, "config", "commit.gpgsign", "false")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "init", when="2026-12-02T10:00:00+09:00")
        # after --since: the approval is decided, @seoyeon's task is done, a new task comes to @jun
        text = (rec / "approvals" / "APR-0001.md").read_text(encoding="utf-8")
        (rec / "approvals" / "APR-0001.md").write_text(text.replace('"requested"', '"approved"'), encoding="utf-8")
        text = (rec / "tasks" / "TASK-0002.md").read_text(encoding="utf-8")
        (rec / "tasks" / "TASK-0002.md").write_text(text.replace('"open"', '"done"'), encoding="utf-8")
        record(rec / "tasks", {"type": "task", "id": "TASK-0003", "title": "데모 영상", "date": "2026-12-11",
                               "owner": "@jun", "requested_by": "@minji", "status": "proposed", "due": "2026-12-18"})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "changes", when="2026-12-11T09:00:00+09:00")
        # and an edit not committed yet
        text = (rec / "tasks" / "TASK-0001.md").read_text(encoding="utf-8")
        (rec / "tasks" / "TASK-0001.md").write_text(text.replace('"open"', '"doing"'), encoding="utf-8")

    def test_status_changes_of_one_person(self):
        out = json.loads(run(str(self.root / "records"), "--owner", "@jun", "--since", "2026-12-10",
                             "--format", "json"))
        self.assertEqual(out["source"], "git")
        self.assertEqual([(c["doc"], c["from"], c["to"]) for c in out["changes"]],
                         [("APR-0001", "requested", "approved"), ("TASK-0001", "open", "doing")])
        self.assertEqual([t["doc"] for t in out["tasks"]], ["TASK-0003"])     # new, not a status change

    def test_a_record_written_up_later_is_new(self):
        # Friday's meeting, minutes written on Monday: `date` is Friday
        record(self.root / "records" / "decisions", {"type": "decision", "id": "DEC-0001", "title": "가격",
                                                     "date": "2026-12-09", "status": "proposed"})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "minutes", when="2026-12-12T09:00:00+09:00")
        out = json.loads(run(str(self.root / "records"), "--since", "2026-12-10", "--format", "json"))
        self.assertEqual([d["doc"] for d in out["decisions"]], ["DEC-0001"])

    def test_whole_team_and_markdown(self):
        text = run(str(self.root / "records"), "--since", "2026-12-10")
        self.assertIn("## 상태 바뀐 기록 (3)", text)
        self.assertIn("- APR-0001 모니터: 승인 대기 → 승인", text)
        self.assertIn("- TASK-0002 회의실 예약: 열림 → 완료", text)
        self.assertNotIn("내게 온 업무", text)                                # needs --owner

    def test_since_before_any_commit(self):
        out = json.loads(run(str(self.root / "records"), "--owner", "@jun", "--since", "2026-11-01",
                             "--format", "json"))
        self.assertEqual(out["changes"], [])                                  # everything is new since then
        self.assertEqual([t["doc"] for t in out["tasks"]], ["TASK-0001", "TASK-0003"])

    def test_read_only(self):
        before = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain"], capture_output=True,
                                text=True).stdout
        run(str(self.root / "records"), "--owner", "@jun", "--since", "2026-12-10")
        after = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain"], capture_output=True,
                               text=True).stdout
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
