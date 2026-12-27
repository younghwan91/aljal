"""scripts/dev_runner.py with fake `orca`, `gh` and `git fetch`: what it starts, refuses, closes and tells."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import dev_runner  # noqa: E402

ID = "0123456789ab"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.office = self.tmp / "office"
        for name in ("requests", "events"):
            (self.office / ".aljal/dev" / name).mkdir(parents=True)
        self.tree = self.tmp / "tree"
        subprocess.run(["git", "init", "-q", self.tree], check=True)
        self.now, self.calls, self.prs, self.agents = 1000.0, [], [], []
        self.kind, self.mode, self.env = "structured", "auto", b"HOME=/x\0PATH=/bin"
        self.rows = True
        real = dev_runner.run

        def run(*args, cwd=None, timeout=120):
            self.calls.append(args)
            if args[:2] == ("git", "fetch"):
                return ""
            if args[0] == "git":
                return real(*args, cwd=cwd, timeout=timeout)
            if args[0] == "gh":
                return json.dumps(self.prs)
            if args[1:3] == ("worktree", "create"):
                return json.dumps({"result": {"worktree": {"path": str(self.tree)}}})
            if args[1:3] == ("agent", "launch"):
                self.launched()
                return json.dumps({"result": {"outcome": {"kind": self.kind}}})
            if args[1:3] == ("worktree", "ps"):
                return json.dumps({"result": {"worktrees": [{"path": str(self.tree), "agents": self.agents}]
                                              if self.rows else []}})
            return "{}"
        patch = mock.patch.object(dev_runner, "run", run)
        patch.start()
        self.addCleanup(patch.stop)
        self.runner = self.new()

    def new(self):
        def sleep(seconds):
            self.now += seconds
        return dev_runner.Runner({"office": self.office, "orca": "orca", "repos": {"demo": (self.tree, "develop")}},
                                 self.tmp / "state.json", self.tmp / "projects", self.tmp / "proc", lambda: self.now, sleep)

    def launched(self):
        folder = self.tmp / "projects" / dev_runner.re.sub(r"[^A-Za-z0-9]", "-", str(self.tree))
        folder.mkdir(parents=True, exist_ok=True)
        if self.mode:
            (folder / "s.jsonl").write_text(json.dumps({"permissionMode": self.mode}, separators=(",", ":")))
        p = self.tmp / "proc/42"
        p.mkdir(parents=True, exist_ok=True)
        if not (p / "cwd").is_symlink():
            (p / "cwd").symlink_to(self.tree)
        (p / "cmdline").write_bytes(b"/bin/claude\0--x")
        (p / "environ").write_bytes(self.env)

    def request(self, id_=ID, **changes):
        data = {"id": id_, "task": "TASK-0001", "repo": "demo", "title": "t", "text": "시각 표시", "at": self.now, **changes}
        (self.office / ".aljal/dev/requests" / f"{id_}.json").write_text(json.dumps(data))
        self.runner.tick()

    def events(self):
        files = sorted((self.office / ".aljal/dev/events").glob("*.json"), key=lambda f: f.stat().st_mtime_ns)
        return [(e["kind"], e["text"], e["url"]) for e in (json.loads(f.read_text()) for f in files)]

    def did(self, *what):
        return [c for c in self.calls if c[1:1 + len(what)] == what]

    def agent(self, state, at, said=""):
        self.agents = [{"agentType": "claude", "state": state, "stateStartedAt": at, "lastAssistantMessage": said}]
        self.runner.tick()

    def test_a_request_starts_a_fenced_agent(self):
        self.request()
        self.assertEqual(self.events(), [("started", "tree", "")])
        (create,), (launch,) = self.did("worktree", "create"), self.did("agent", "launch")
        self.assertIn("origin/develop", create)
        branch = create[create.index("--branch") + 1]
        self.assertRegex(branch, r"^feat/dev-[0-9a-f]{6}$")
        prompt = launch[launch.index("--prompt") + 1]
        self.assertIn("시각 표시", prompt)
        self.assertNotIn("TASK-", prompt + branch)
        self.assertEqual(launch[launch.index("--surface") + 1], "chat")
        settings = json.loads((self.tree / ".claude/settings.local.json").read_text())["permissions"]
        self.assertEqual(settings["disableBypassPermissionsMode"], "disable")
        self.assertIn("Bash(gh pr merge:*)", settings["deny"])
        status = subprocess.run(["git", "status", "--porcelain"], cwd=self.tree, capture_output=True, text=True).stdout
        self.assertEqual(status, "")                          # never in a commit
        self.assertEqual(list((self.office / ".aljal/dev/requests").iterdir()), [])

    def test_requests_that_run_nothing(self):
        for changes, told in (({"repo": "other"}, 1), ({"at": 0}, 1), ({"text": ""}, 1), ({"text": "x" * 5000}, 1),
                              ({"path": "/etc"}, 0), ({"task": "../x"}, 0), ({"id": "../../x"}, 0), ({"at": True}, 0)):
            with self.subTest(changes):
                self.calls.clear()
                self.now += 1000
                self.runner = self.new()
                before = len(self.events())
                self.request(f"{int(self.now):012x}", **changes)
                self.assertEqual(self.calls, [])
                self.assertEqual(len(self.events()) - before, told)

    def test_a_link_instead_of_a_request_or_the_events_folder_is_not_followed(self):
        secret = self.tmp / "secret"
        secret.write_text(json.dumps({"id": ID, "task": "TASK-0001", "repo": "demo", "title": "", "text": "x", "at": self.now}))
        (self.office / f".aljal/dev/requests/{ID}.json").symlink_to(secret)
        self.runner.tick()
        self.assertEqual(self.calls, [])
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.office / ".aljal/dev/events").rmdir()
        (self.office / ".aljal/dev/events").symlink_to(elsewhere)
        self.request()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_an_agent_that_does_not_run_as_asked_is_closed(self):
        for name, value, word in (("mode", "bypassPermissions", "bypassPermissions"), ("mode", "", "확인하지 못해서"),
                                  ("env", b"ANTHROPIC_API_KEY=never-shown\0A=1", "API 키"), ("kind", "terminal", "터미널")):
            with self.subTest(name=name, value=value), mock.patch.object(self, name, value):
                dev_runner.shutil.rmtree(self.tmp / "projects", ignore_errors=True)
                self.calls.clear()
                self.now += 1
                self.request(f"{int(self.now):012x}")
                self.assertEqual(list(self.runner.jobs.values())[-1]["state"], "refused")
                self.assertEqual(self.events()[-1][0], "refused")
                self.assertIn(word, self.events()[-1][1])
                self.assertNotIn("never-shown", str(self.events()))
                self.assertEqual(len(self.did("worktree", "rm")), 1)

    def test_one_at_a_time_and_an_id_only_once(self):
        self.request()
        self.request("aaaaaaaaaaaa", task="TASK-0002")
        self.assertIn("한 번에 하나만", self.events()[-1][1])
        self.request()
        self.assertEqual(len(self.did("worktree", "create")), 1)

    def test_question_then_done_then_more_work(self):
        self.request()
        self.agent("working", 1)
        self.agent("done", 2, "어느 색으로 할까요?")
        self.agent("done", 2, "어느 색으로 할까요?")           # said once
        self.assertEqual(self.events()[1:], [("question", "어느 색으로 할까요?", "")])
        self.request("aaaaaaaaaaaa", task="TASK-0002")        # waits for an answer: the slot is taken
        self.assertEqual(self.runner.jobs["aaaaaaaaaaaa"]["state"], "refused")
        self.agent("working", 3)
        self.prs = [{"url": "https://github.com/a/b/pull/1", "state": "OPEN", "statusCheckRollup": [{"conclusion": "SUCCESS"}]}]
        self.agent("done", 4, "했어요")
        self.assertEqual(self.events()[-1], ("done", "자동 검사: 1개 모두 통과\n했어요", "https://github.com/a/b/pull/1"))
        self.request("bbbbbbbbbbbb")                           # the same task: its PR is open
        self.assertIn("열린 PR", self.events()[-1][1])
        self.agent("working", 5)
        self.assertEqual(self.runner.jobs[ID]["state"], "running")
        self.assertEqual(self.did("worktree", "rm"), [])       # never what an agent worked in

    def test_late_once_and_gone_only_after_a_while(self):
        self.request()
        self.agent("working", 1)
        self.now += dev_runner.LATE + 1
        self.runner.tick()
        self.runner.tick()
        self.assertEqual([k for k, *_ in self.events()], ["started", "late"])
        self.rows = False
        self.runner.tick()
        self.assertEqual(self.runner.jobs[ID]["state"], "running")
        self.now += dev_runner.GONE_FOR
        self.runner = self.new()                               # a restart forgets nothing
        self.runner.jobs[ID].setdefault("missing", self.now - dev_runner.GONE_FOR)
        self.runner.tick()
        self.assertEqual(self.events()[-1][0], "gone")


if __name__ == "__main__":
    unittest.main()
