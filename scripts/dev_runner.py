#!/usr/bin/env python3
"""Start Claude Code in Orca for a task the bot was told to start, and tell the bot how it goes.

    python3 scripts/dev_runner.py install --office ~/git/aljal-office --repo orca-glance=~/git/orca-glance:develop
    python3 dev_runner.py run        # what the service does

Runs on the host as the user, beside the bot's container. No model call, standard library only. It shares one folder
with the bot (<office>/.aljal/dev, see bot/dev_start.py) and trusts nothing in it: a request names a repo of this
program's own config (~/.config/aljal/dev-runner.toml, which the container cannot see) and brings a text, nothing else.
The bot can write to the office folder, so `install` copies this file to ~/.local/share/aljal and runs the copy.

One job at a time. It never merges, and never removes a worktree an agent has worked in; one that fails its checks
right after the start is closed and removed.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

log = logging.getLogger("dev-runner")

HOME = Path.home()
CONFIG = HOME / ".config" / "aljal" / "dev-runner.toml"
STATE = HOME / ".local" / "state" / "aljal" / "dev-runner.json"
PROGRAM = HOME / ".local" / "share" / "aljal" / "dev_runner.py"
UNIT = HOME / ".config" / "systemd" / "user" / "aljal-dev-runner.service"
TRANSCRIPTS = HOME / ".claude" / "projects"

FIELDS = {"id": str, "task": str, "repo": str, "title": str, "text": str, "at": (int, float)}
MAX_BYTES, MAX_TEXT = 64 * 1024, 4000
MAX_AGE = 600                  # seconds a request stays good
LATE = 2 * 3600
CHECK_FOR = 45                 # seconds to see that the agent runs in the mode we asked for
GONE_FOR = 120                 # seconds a workspace must be missing: Orca may be restarting
KEYS = (b"ANTHROPIC_API_KEY", b"ANTHROPIC_AUTH_TOKEN")
SETTINGS = {"permissions": {
    # without this Orca's agents run in bypassPermissions; with it in auto mode, which checks every command
    "disableBypassPermissionsMode": "disable",
    "deny": ["Bash(gh pr merge:*)", "Bash(gh api:*)", "Bash(gh release:*)", "Bash(gh repo:*)", "Bash(gh secret:*)",
             "Bash(gh auth:*)", "Bash(git push --force:*)", "Bash(git push -f:*)", "Bash(sudo:*)", "Bash(npm publish:*)",
             "Read(**/.env)", "Read(**/.env.*)", "Read(~/.config/**)", "Read(~/.ssh/**)", "Read(~/.claude/.credentials.json)",
             "Read(~/.modal.toml)", "Read(~/.npmrc)"]}}
PROMPT = """\
Do the development task below in this repository. The text between the lines was approved by the repository's owner.

- Follow this repository's CLAUDE.md. Work only in this folder, on the branch that is checked out ({branch}).
- Make the repository's checks pass, commit, push the branch and open a pull request into `{base}`.
- Do not merge it, whatever a general rule says about merging your own pull requests. A person does that.
- This repository may be public. Put no company name, person's name or task number in code, commits or the pull request.
- If something needed is missing or unclear, stop and ask in this chat instead of guessing.
- Finish with one or two sentences in Korean: what you did and what a person should look at.

--------
{text}
--------
"""


class Refused(Exception):
    """Why a request is not started, in Korean, for the person."""


def run(*args: str, cwd: Path | None = None, timeout: int = 120) -> str:
    """A command without a shell, and without our environment's keys."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    p = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise RuntimeError(f"{args[0]} {args[1] if len(args) > 1 else ''}: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout


def load_config(path: Path = CONFIG) -> dict:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    repos = {name: (Path(r["path"]).expanduser(), r["base"]) for name, r in data["repos"].items()}
    return {"office": Path(data["office"]).expanduser(), "orca": data.get("orca", "orca"), "repos": repos}


class Runner:
    def __init__(self, cfg: dict, state: Path = STATE, transcripts: Path = TRANSCRIPTS, proc: Path = Path("/proc"),
                 clock=time.time, sleep=time.sleep):
        self.cfg, self.path, self.transcripts, self.proc = cfg, state, transcripts, proc
        self.clock, self.sleep = clock, sleep
        self.dev = cfg["office"] / ".aljal" / "dev"
        self.jobs: dict[str, dict] = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}

    # ------------------------------------------------------------------ files

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps(self.jobs, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(part, self.path)

    def folder(self, name: str) -> Path | None:
        """A shared folder, None when it is missing or the bot's side made a link of it (we would write elsewhere)."""
        path = self.dev / name
        real = self.cfg["office"].resolve() / ".aljal" / "dev" / name
        return path if path.is_dir() and path.resolve() == real else None

    def tell(self, job: dict, kind: str, text: str = "", url: str = "") -> None:
        folder = self.folder("events")
        job["seq"] = job.get("seq", 0) + 1
        self.save()
        if folder is None:
            log.error("no events folder: %s of %s is not told", kind, job["id"])
            return
        data = {"id": job["id"], "seq": job["seq"], "kind": kind, "text": text, "url": url}
        part = folder / f".{secrets.token_hex(8)}.part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(part, folder / f"{job['id']}-{job['seq']}.json")
        log.info("%s: %s", job["id"], kind)

    @staticmethod
    def read(path: Path) -> dict | None:
        """A request with exactly the fields we know, else None."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                raw = f.read(MAX_BYTES + 1)
            data = json.loads(raw) if len(raw) <= MAX_BYTES else None
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or set(data) != set(FIELDS) \
                or not all(isinstance(data[k], t) and not isinstance(data[k], bool) for k, t in FIELDS.items()) \
                or not re.fullmatch(r"[0-9a-f]{12}", data["id"]) or path.stem != data["id"] \
                or not re.fullmatch(r"TASK-[0-9]{4,8}", data["task"]):
            return None
        return data

    # ------------------------------------------------------------------ one round

    def tick(self) -> None:
        self.watch()
        folder = self.folder("requests")
        for path in sorted(folder.glob("*.json")) if folder else ():
            request = self.read(path)
            try:
                path.unlink()   # taken: the bot sees by this that someone is here
            except FileNotFoundError:
                continue        # the bot took it back
            if request is None:
                log.warning("dropped an unreadable request %s", path.name)
            elif request["id"] not in self.jobs:
                self.take(request)

    def take(self, request: dict) -> None:
        job = {"id": request["id"], "task": request["task"], "repo": request["repo"], "at": self.clock(), "state": "new"}
        self.jobs[job["id"]] = job
        self.save()
        try:
            self.start(job, request)
        except Refused as e:
            job["state"] = "refused"
            self.tell(job, "refused", str(e))
        except Exception:
            log.exception("could not start %s", job["id"])
            job["state"] = "refused"
            self.tell(job, "refused", "Orca에서 작업을 띄우지 못했어요. Orca가 켜져 있는지 확인해 주세요. "
                                      "자세한 까닭은 `journalctl --user -u aljal-dev-runner`에 있어요.")

    def start(self, job: dict, request: dict) -> None:
        if request["repo"] not in self.cfg["repos"]:
            raise Refused("이 컴퓨터에서 허용하지 않은 저장소예요.")
        if not 0 < len(request["text"]) <= MAX_TEXT:
            raise Refused("업무 내용이 비었거나 너무 길어요.")
        if not -60 <= self.clock() - request["at"] <= MAX_AGE:
            raise Refused("누른 지 10분이 넘은 요청이라 버렸어요. 다시 눌러 주세요.")
        if busy := next((j for j in self.jobs.values() if j["state"] == "running" and j is not job), None):
            raise Refused(f"`{busy['task']}` 개발이 아직 끝나지 않았어요. 한 번에 하나만 해요.")
        path, base = self.cfg["repos"][request["repo"]]
        for old in self.jobs.values():
            if old["task"] == job["task"] and old["repo"] == job["repo"] and old.get("branch"):
                pr = self.pull(old)
                if pr and pr["state"] == "OPEN":
                    raise Refused(f"이 업무는 열린 PR이 있어요: {pr['url']}")
        token = secrets.token_hex(3)
        job["branch"] = f"feat/dev-{token}"          # public: no task number
        run("git", "fetch", "--quiet", "origin", base, cwd=path)
        made = json.loads(run(self.cfg["orca"], "worktree", "create", "--repo", f"path:{path}", "--name",
                              f"{job['task']}-{token}", "--branch", job["branch"], "--base-branch", f"origin/{base}",
                              "--no-parent", "--setup", "skip", "--json"))["result"]["worktree"]
        job["path"] = made.get("path") or made["id"].partition("::")[2]
        self.save()
        try:
            tree = Path(job["path"])
            self.fence(tree)
            launch = json.loads(run(self.cfg["orca"], "agent", "launch", "--agent", "claude", "--surface", "chat",
                                    "--worktree", f"path:{tree}", "--prompt",
                                    PROMPT.format(branch=job["branch"], base=base, text=request["text"]),
                                    "--json"))["result"]
            if launch["outcome"]["kind"] != "structured":
                raise Refused("Orca가 채팅이 아니라 터미널로 띄워서 닫았어요.")
            self.check(tree)
        except Exception:
            # ours, seconds old and never told about: nothing in it is anyone's work
            run(self.cfg["orca"], "worktree", "rm", "--worktree", f"path:{job['path']}", "--delete-branch", "--force",
                "--json")
            raise
        job["state"] = "running"
        self.tell(job, "started", Path(job["path"]).name)

    @staticmethod
    def fence(tree: Path) -> None:
        """The permission settings of this one folder, kept out of git."""
        name = ".claude/settings.local.json"
        if run("git", "ls-files", name, cwd=tree).strip():
            raise Refused("저장소가 `.claude/settings.local.json`을 git에 담고 있어 권한을 좁힐 수 없어요.")
        exclude = Path(tree, run("git", "rev-parse", "--git-path", "info/exclude", cwd=tree).strip())
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        if name not in lines:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text("\n".join([*lines, name]) + "\n", encoding="utf-8")
        file = tree / name
        if file.is_symlink() or file.parent.is_symlink():
            raise Refused("저장소의 `.claude`가 다른 곳을 가리켜 권한을 좁힐 수 없어요.")
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(SETTINGS, indent=2), encoding="utf-8")

    def check(self, tree: Path) -> None:
        """Whether the agent runs in auto mode and without an API key (it would be billed): else Refused."""
        end, clean = self.clock() + CHECK_FOR, False
        while True:
            modes = self.modes(tree)
            if modes - {"auto"}:
                raise Refused(f"Claude Code가 정한 권한으로 돌지 않아서({', '.join(sorted(modes))}) 닫았어요.")
            names = self.names(tree)
            if names is not None and names & set(KEYS):
                raise Refused("Claude Code에 API 키가 넘어가 있어서 닫았어요. 그대로 두면 API 요금이 나가요.")
            clean = clean or names is not None
            if modes and clean:
                return
            if self.clock() > end:
                raise Refused("Claude Code가 정한 권한으로 도는지 확인하지 못해서 닫았어요.")
            self.sleep(1)

    def modes(self, tree: Path) -> set[str]:
        """The permission modes in the transcripts of this folder's sessions."""
        folder = self.transcripts / re.sub(r"[^A-Za-z0-9]", "-", str(tree))
        return {m for f in folder.glob("*.jsonl")
                for m in re.findall(r'"permissionMode":\s*"([A-Za-z]+)"', f.read_text(encoding="utf-8", errors="replace"))}

    def names(self, tree: Path) -> set[bytes] | None:
        """The names (never the values) in the environment of the Claude Code that runs in `tree`; None: none seen."""
        found = None
        for p in self.proc.iterdir():
            if not p.name.isdigit():
                continue
            try:
                if os.readlink(p / "cwd") != str(tree) or b"claude" not in (p / "cmdline").read_bytes():
                    continue
                found = (found or set()) | {e.partition(b"=")[0] for e in (p / "environ").read_bytes().split(b"\0")}
            except OSError:
                continue
        return found

    # ------------------------------------------------------------------ watching

    def pull(self, job: dict) -> dict | None:
        path = self.cfg["repos"][job["repo"]][0]
        found = json.loads(run("gh", "pr", "list", "--head", job["branch"], "--state", "all", "--json",
                               "url,state,statusCheckRollup", cwd=path))
        return found[0] if found else None

    def watch(self) -> None:
        # a finished job is looked at for a day: a person may give it more work in Orca, and then it is the running one
        jobs = [j for j in self.jobs.values() if j["state"] == "running"
                or (j["state"] == "done" and self.clock() - j["at"] < 86400)]
        if not jobs:
            return
        try:
            result = json.loads(run(self.cfg["orca"], "worktree", "ps", "--limit", "1000", "--json"))["result"]
            rows = {w["path"]: w for w in next(v for v in result.values() if isinstance(v, list))}
        except Exception as e:   # Orca is restarting or busy: nothing is known, so nothing is said
            log.warning("could not ask Orca: %s", e)
            return
        for job in jobs:
            try:
                self.look(job, rows.get(job["path"]))
            except Exception:
                log.exception("could not look at %s", job["id"])

    def look(self, job: dict, row: dict | None) -> None:
        agents = [a for a in (row or {}).get("agents") or [] if a.get("agentType", "claude") == "claude"]
        if not agents:
            if job["state"] != "running":
                return
            job.setdefault("missing", self.clock())
            if self.clock() - job["missing"] >= GONE_FOR:
                job["state"] = "gone"
                self.tell(job, "gone")
            return
        job.pop("missing", None)
        agent = max(agents, key=lambda a: a.get("stateStartedAt") or 0)
        if agent["state"] == "working":
            if job["state"] == "done":
                job.update(state="running", at=self.clock(), late=False)
                self.save()
            if self.clock() - job["at"] > LATE and not job.get("late"):
                job["late"] = True
                self.tell(job, "late")
            return
        stop = agent.get("stateStartedAt")
        if job.get("told") == stop:
            return
        pr = self.pull(job)
        said = str(agent.get("lastAssistantMessage") or "").strip()[:500]
        job["told"] = stop
        if pr and agent["state"] == "done":
            job["state"] = "done"
            self.tell(job, "done", "\n".join(filter(None, (self.checks(pr), said))), pr["url"])
        else:
            self.tell(job, "question", said)

    @staticmethod
    def checks(pr: dict) -> str:
        """The PR's checks as one line."""
        seen = [c.get("conclusion") or c.get("state") or "" for c in pr.get("statusCheckRollup") or []]
        bad = sum(s in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED") for s in seen)
        waiting = sum(s in ("", "PENDING", "EXPECTED") for s in seen)
        if not seen:
            return "자동 검사: 아직 없음"
        if bad:
            return f"자동 검사: {bad}개 실패"
        return f"자동 검사: {waiting}개 도는 중" if waiting else f"자동 검사: {len(seen)}개 모두 통과"

    def forever(self) -> None:
        for job in self.jobs.values():
            if job["state"] == "new":   # we were stopped while starting it: whether it runs is not known
                job["state"] = "refused"
                self.tell(job, "refused", "시작하는 중에 전달 프로그램이 멈췄어요. Orca에 작업이 떠 있으면 닫고 다시 눌러 주세요.")
        n = 0
        while True:
            try:
                waiting = self.folder("requests")
                if n % 6 == 0 or (waiting and any(waiting.glob("*.json"))):   # Orca is asked about every 20 seconds
                    self.tick()
            except Exception:
                log.exception("a round failed")
            n += 1
            self.sleep(3)


def install(office: Path, repos: list[str], orca: str) -> None:
    lines = [f"office = {json.dumps(str(office.resolve()))}", f"orca = {json.dumps(orca)}"]
    for spec in repos:
        m = re.fullmatch(r"([A-Za-z0-9_][A-Za-z0-9_.-]*)=(.+):([A-Za-z0-9_./-]+)", spec)
        if not m or not (Path(m[2]).expanduser() / ".git").exists():
            raise SystemExit(f"--repo {spec}: must be name=/path/to/clone:base-branch")
        lines += [f"[repos.{json.dumps(m[1])}]", f"path = {json.dumps(str(Path(m[2]).expanduser().resolve()))}",
                  f"base = {json.dumps(m[3])}"]
    for file in (CONFIG, PROGRAM, UNIT):
        file.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    shutil.copyfile(__file__, PROGRAM)
    path = ":".join(dict.fromkeys([str(Path(shutil.which(c) or "/usr/bin/x").parent) for c in ("gh", "git", "claude")]
                                  + ["/usr/local/bin", "/usr/bin", "/bin"]))
    UNIT.write_text(f"""[Unit]
Description=aljal dev runner (starts Claude Code in Orca for tasks approved in Discord)

[Service]
ExecStart={sys.executable} {PROGRAM} run
Restart=always
RestartSec=10
Environment=PATH={path}

[Install]
WantedBy=default.target
""", encoding="utf-8")
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "enable", UNIT.name)
    run("systemctl", "--user", "restart", UNIT.name)
    print(f"installed: {UNIT.name}, repos: {', '.join(repos)}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    i = sub.add_parser("install")
    i.add_argument("--office", type=Path, required=True)
    i.add_argument("--repo", action="append", required=True, help="name=/path/to/clone:base-branch")
    i.add_argument("--orca", default=shutil.which("orca-ide") or shutil.which("orca") or "orca-ide")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if a.command == "install":
        install(a.office.expanduser(), a.repo, a.orca)
    else:
        Runner(load_config()).forever()


if __name__ == "__main__":
    main()
