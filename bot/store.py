"""The only way the bot writes records: write -> validate -> git commit, then push in the background.

Fast path (docs/superpowers/specs/2026-12-13-v2-runtime-design.md §4):
- `RecordIndex` reads the records once and keeps them in memory. Each read checks git HEAD (by reading files
  under .git, no subprocess) and re-reads only files whose size or mtime changed when HEAD moved; the store's
  own writes update their entries directly.
- new.py, validate.py and index.py are imported from the records repo's scripts/ and called in process
  (`new.create`, `validate.Validator`, `index.update`): only the written files are checked against the cached
  rest, and only their rows of .aljal/index.db change. An older records repo whose scripts lack these gets
  the subprocesses as before (`script(name, *needs)` is how to ask).
- Locks, always taken in this order: the worktree lock, then document ids, then the git lock, then the short ones
  inside a method (index, validator, index.db).
  * worktree (`TreeLock`): the background rebase takes it alone, everyone else shares it, reentrant per thread. A
    `doc_lock` shares it for its whole read-check-write, so no rebase changes a record between the check and the
    write; `writing` shares it from the first file write to the commit; `reading` for one read. A read waits only
    while a rebase is changing files; fetch and push hold no lock.
  * documents (`doc_lock`): one lock per id, several at once all-or-nothing.
  * git (`git_lock`): validate and commit as one step. Nothing that shares the worktree lock for the first time may
    be called while holding it.
  Whoever holds a document or the git lock holds the worktree lock already, so it never waits for a rebase that
  waits for it. Locks of other modules (projects.py, collab.py) are taken on either side of these: a waiting rebase
  steps back every `TreeLock.PRIORITY` seconds, so it cannot close a circle with them.
- A write that fails validation, or
  whose commit fails (hook, identity, a stale index.lock, a merge someone left open), is rolled back (new
  files removed, changed files restored), nothing is committed, and the errors go back to the caller.
  Files are replaced whole (`write_atomic`), so no reader sees half a record.
- `GitSync` pulls (rebase) and pushes in a worker thread after commits, so the answer goes out right after
  `git commit`. A conflict keeps the local commit, tells the admin once and shows in the morning brief.

Also here: the small frontmatter reader/writer the bot needs, `table_rows` (the `## 목록` table of a register),
and `State`, the bot's own tables for sent reminders and card messages in the state db (`.aljal/state.db`,
statedb.py).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import importlib.util
import json
import logging
import os
import queue
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .statedb import StateDB

log = logging.getLogger(__name__)

KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
KEY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
BARE_OK = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_.-]*|\d{4}-\d{2}-\d{2})$")
YAML_WORDS = {"true", "false", "null", "yes", "no", "on", "off", "~"}


# --------------------------------------------------------------------------- frontmatter

def _strip_comment(raw: str) -> str:
    quote = None
    for i, ch in enumerate(raw):
        if ch in "\"'":
            quote = None if quote == ch else (quote or ch)
        elif ch == "#" and quote is None and (i == 0 or raw[i - 1] == " "):
            return raw[:i].rstrip()
    return raw


def _scalar(raw: str):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    if raw in ("true", "false"):
        return raw == "true"
    if raw in ("", "~", "null"):
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


def _split_flow(inner: str) -> list[str]:
    items, buf, quote = [], "", None
    for ch in inner:
        if ch in "\"'" and (quote is None or quote == ch):
            quote = None if quote else ch
        if ch == "," and quote is None:
            items.append(buf)
            buf = ""
        else:
            buf += ch
    items.append(buf)
    return items


def _fm_end(lines: list[str]) -> int:
    if not lines or lines[0].lstrip("\ufeff").strip() != "---":   # Notepad may put a byte order mark first
        raise ValueError("no frontmatter")
    return next(i for i in range(1, len(lines)) if lines[i].strip() == "---")


def parse(text: str) -> tuple[dict, str]:
    """(frontmatter, body) for the flat YAML subset aljal records use."""
    lines = text.split("\n")
    end = _fm_end(lines)
    data: dict = {}
    list_key = None
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s*-\s+(.*)$", line)
        if item and list_key:
            data[list_key] = [*(data[list_key] or []), _scalar(_strip_comment(item.group(1)))]
            continue
        m = KEY_LINE.match(line)
        if not m:
            continue
        key, raw = m.group(1), _strip_comment(m.group(2)).strip()
        if raw == "":
            data[key] = None   # as in YAML: a list only once an item follows
            list_key = key
            continue
        list_key = None
        if raw.startswith("[") and raw.endswith("]"):
            inner = raw[1:-1].strip()
            data[key] = [_scalar(x) for x in _split_flow(inner)] if inner else []
        else:
            data[key] = _scalar(raw)
    return data, "\n".join(lines[end + 1:])


def table_rows(text: str, heading: str = "## 목록") -> list[dict]:
    """The rows of the first Markdown table under `heading`, as {header: cell}."""
    lines = text.split("\n")
    start = next((i for i, x in enumerate(lines) if x.strip() == heading), None)
    if start is None:
        return []
    header, out = None, []
    for line in lines[start + 1:]:
        s = line.strip()
        if s.startswith("## ") or (not s.startswith("|") and header is not None and s):
            break
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if header is None:
            header = cells
        elif not all(set(c) <= set("-: ") for c in cells):
            out.append(dict(zip(header, cells)))
    return out


def one_line(value) -> str:
    """`value` without line breaks of any kind (\\r becomes \\n when the file is read back): a value that spans
    lines would add frontmatter keys such as reviewed_by, or close the block."""
    return " ".join(str(value).splitlines()).strip()


def format_value(value) -> str:
    """One frontmatter value. Integers stay bare (the validator checks integer fields);
    anything YAML could read as a number, date-time or keyword is quoted."""
    if value is None:
        return '""'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(format_value(v) for v in value) + "]"
    s = one_line(value)
    if s and BARE_OK.match(s) and s.lower() not in YAML_WORDS:
        return s
    if '"' not in s:
        return f'"{s}"'
    if "'" not in s:
        return f"'{s}'"
    return '"' + s.replace('"', "'") + '"'


def set_fields(text: str, updates: dict) -> str:
    """Change frontmatter keys in place (order and other lines kept). None deletes a key."""
    lines = text.split("\n")
    end = _fm_end(lines)
    for key, value in updates.items():
        if not KEY_NAME.fullmatch(str(key)):
            raise ValueError(f"{key!r} is not a field name")
        idx = next((i for i in range(1, end) if KEY_LINE.match(lines[i])
                    and KEY_LINE.match(lines[i]).group(1) == key), None)
        if idx is None:
            if value is not None:
                lines.insert(end, f"{key}: {format_value(value)}")
                end += 1
            continue
        stop = idx + 1
        if _strip_comment(KEY_LINE.match(lines[idx]).group(2)).strip() == "":
            for i in range(idx + 1, end):   # comments and blank lines between the items go with them
                if re.match(r"^\s*-\s", lines[i]):
                    stop = i + 1
                elif lines[i].strip() and not lines[i].lstrip().startswith("#"):
                    break
        new = [] if value is None else [f"{key}: {format_value(value)}"]
        lines[idx:stop] = new
        end += len(new) - (stop - idx)
    return "\n".join(lines)


def replace_body(text: str, body: str) -> str:
    lines = text.split("\n")
    end = _fm_end(lines)
    return "\n".join(lines[: end + 1]) + "\n\n" + body.strip("\n") + "\n"


def add_body_line(text: str, line: str) -> str:
    """`text` with `line` as a paragraph of its own above the body's first `## ` section (at the end when it has
    none), unless a body line is that already."""
    lines = text.split("\n")
    body = lines[_fm_end(lines) + 1:]
    if line in (x.strip() for x in body):
        return text
    at = next((i for i, x in enumerate(body) if x.startswith("## ")), len(body))
    parts = ("\n".join(body[:at]).strip("\n"), line, "\n".join(body[at:]).strip("\n"))
    return replace_body(text, "\n\n".join(p for p in parts if p))


def drop_placeholder_lines(text: str, keep: set[str]) -> str:
    """Remove optional frontmatter lines still holding a template {{placeholder}}.
    Required keys stay, so the validator names them."""
    lines = text.split("\n")
    end = _fm_end(lines)
    out = [lines[0]]
    for line in lines[1:end]:
        m = KEY_LINE.match(line)
        if m and "{{" in m.group(2) and m.group(1) not in keep:
            continue
        out.append(line)
    return "\n".join(out + lines[end:])


def write_atomic(path: Path, data: str | bytes) -> None:
    """Replace `path` with `data` whole: a reader, a crash or a full disk sees the old file or the new one."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        if isinstance(data, bytes):
            tmp.write_bytes(data)
        else:
            tmp.write_text(data, encoding="utf-8")
        with contextlib.suppress(FileNotFoundError):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------- store

@dataclass
class WriteResult:
    ok: bool
    ids: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    committed: bool = False

    @property
    def id(self) -> str | None:
        return self.ids[0] if self.ids else None


@dataclass
class Change:
    """One record edit inside a write. `create` holds new.py arguments for a new record."""
    doc_id: str | None = None
    fields: dict = field(default_factory=dict)
    body: str | None = None
    create: dict | None = None
    line: str = ""   # a line the body must hold, whatever `body` says (add_body_line)
    remove: bool = False   # delete the record; refused while another names it or git does not have it as it is


class ScriptError(RuntimeError):
    pass


class QueryError(ValueError):
    """search.py or prep.py refused the query (empty, not one SELECT, an SQL error)."""


class GitError(ScriptError):
    """git refused or failed a commit. The message is git's own words and paths: for the log, not for staff."""


NOT_STORED = ("서버의 기록 저장소에 문제가 있어 저장하지 못했어요. 잠시 뒤에 다시 해 보고, 계속 안 되면 관리자에게 알려 "
              "주세요.")


class LockBusy(RuntimeError):
    """A document stayed locked by another request past the deadline."""


# --------------------------------------------------------------------------- locks

class DocLocks:
    """One reentrant lock per key (a document id, or `new:<type>` / `file:<path>`). Locks live only while
    someone holds or waits for them (weak registry), so the table stays as small as the work in flight.

    Several keys are taken all-or-nothing: the first one waits, the rest are only tried; when one is taken,
    everything is let go and tried again after a short pause. Two requests that each hold one document and
    want the other's therefore cannot deadlock; past `timeout` the request gets LockBusy."""

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout
        self._locks: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()
        self._guard = threading.Lock()

    def _get(self, key: str):
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._locks[key] = lock
            return lock

    def __len__(self) -> int:
        return len(self._locks)

    @contextlib.contextmanager
    def hold(self, *keys: str):
        locks = [self._get(k) for k in sorted({k for k in keys if k})]
        deadline = time.monotonic() + self.timeout
        while True:
            got = []
            for lock in locks:
                wait = 0.05 if got else max(0.0, min(0.5, deadline - time.monotonic()))
                if not lock.acquire(timeout=wait):
                    break
                got.append(lock)
            if len(got) == len(locks):
                break
            for lock in reversed(got):
                lock.release()
            if time.monotonic() >= deadline:
                raise LockBusy(f"{', '.join(sorted(set(keys)))} is busy; try again in a moment")
            time.sleep(random.uniform(0.005, 0.03))
        try:
            yield
        finally:
            for lock in reversed(locks):
                lock.release()


class TreeLock:
    """Shared/exclusive lock over the working tree. Writes and `doc_lock`s hold it shared (reentrant per thread);
    the background rebase holds it alone, so it never stashes or rewrites a write in progress.

    A waiting exclusive holder goes before new shared ones, but only for PRIORITY seconds at a time: a holder may be
    in a slow chat call, and everyone else must not stand still behind it. `urgent` (reads, over at once) steps back
    only when nothing but other reads is in its way: it never waits behind a slow holder, and a stream of reads does
    not keep the rebase out."""

    PRIORITY = 0.25

    def __init__(self):
        self._cond = threading.Condition()
        self._readers = 0    # everyone who shares it, `urgent` ones included
        self._slow = 0       # those who are not
        self._writer = False
        self._waiting = 0
        self._local = threading.local()

    @contextlib.contextmanager
    def shared(self, urgent: bool = False):
        depth = getattr(self._local, "depth", 0)
        if depth == 0:
            with self._cond:
                while self._writer or (self._waiting and not (urgent and self._slow)):
                    self._cond.wait()
                self._readers += 1
                self._slow += not urgent
        self._local.depth = depth + 1
        try:
            yield
        finally:
            self._local.depth -= 1
            if self._local.depth == 0:
                with self._cond:
                    self._readers -= 1
                    self._slow -= not urgent
                    self._cond.notify_all()

    @contextlib.contextmanager
    def exclusive(self, timeout: float | None = None):
        deadline = None if timeout is None else time.monotonic() + timeout

        def turn() -> float:
            return self.PRIORITY if deadline is None else min(self.PRIORITY, max(0.0, deadline - time.monotonic()))

        def free() -> bool:
            return not self._writer and self._readers == 0
        with self._cond:
            while not free():
                if deadline is not None and time.monotonic() >= deadline:
                    raise LockBusy("records are being written")
                self._waiting += 1
                try:
                    if self._cond.wait_for(free, turn()):
                        break
                finally:
                    self._waiting -= 1
                    self._cond.notify_all()
                self._cond.wait(turn())   # those who stood behind us go first now
            self._writer = True
        try:
            yield
        finally:
            with self._cond:
                self._writer = False
                self._cond.notify_all()


# --------------------------------------------------------------------------- in-memory index

_UNSET = object()


@dataclass
class _Entry:
    key: tuple
    text: str
    data: dict | None
    body: str
    row: object = _UNSET   # index.doc_from_text(path, text), made when a search first needs it
    purpose: object = _UNSET   # suggest.purpose_line(body), the same way


class RecordIndex:
    """Every `records/**/*.md` (but README.md) in memory: path -> text, frontmatter, body; file name -> path.

    `rescan` stats every file and re-reads only those whose (mtime, size) changed; `refresh` does the same
    for the files a write touched. The store decides when (git HEAD moved, or after its own write)."""

    MAX_FILES = 50_000   # bound: past this the index stops growing and logs; reads fall back to disk

    def __init__(self, records: Path):
        self.records = Path(records)
        self.lock = threading.RLock()
        self.loaded = False
        self.head: str | None = None      # git HEAD the entries were last checked against
        self._entries: dict[Path, _Entry] = {}
        self._order: list[Path] | None = None
        self._ids: dict[str, Path] | None = None
        self._full_logged = False

    @staticmethod
    def _key(path: Path) -> tuple | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _files(self) -> list[Path]:
        if not self.records.is_dir():
            return []
        return [f for f in self.records.rglob("*.md") if f.name != "README.md" and f.is_file()]

    def _load(self, path: Path, key: tuple) -> bool:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        try:
            data, body = parse(text)
        except (ValueError, StopIteration):
            data, body = None, text
        if path not in self._entries and len(self._entries) >= self.MAX_FILES:
            if not self._full_logged:
                log.warning("record index is full (%d files); further records are read from disk", self.MAX_FILES)
                self._full_logged = True
            return False
        self._entries[path] = _Entry(key, text, data, body)
        return True

    def _check(self, paths) -> list[Path]:
        changed = []
        for path in paths:
            key = self._key(path)
            entry = self._entries.get(path)
            if key is None:
                if self._entries.pop(path, None) is not None:
                    changed.append(path)
            elif (entry is None or entry.key != key) and self._load(path, key):
                changed.append(path)
        if changed:
            self._order = self._ids = None
        return changed

    def rescan(self) -> list[Path]:
        """Re-read what changed on disk; returns the added, changed and removed paths."""
        with self.lock:
            files = set(self._files())
            changed = self._check(sorted(files | set(self._entries)))
            self.loaded = True
            return changed

    def refresh(self, paths) -> list[Path]:
        with self.lock:
            return self._check([Path(p) for p in paths if Path(p).suffix == ".md" and Path(p).name != "README.md"])

    def entries(self) -> list[tuple[Path, _Entry]]:
        with self.lock:
            if self._order is None:
                self._order = sorted(self._entries)
            return [(p, self._entries[p]) for p in self._order]

    def path_of(self, doc_id: str) -> Path | None:
        with self.lock:
            if self._ids is None:
                ids: dict[str, Path] = {}
                for p in sorted(self._entries):
                    ids.setdefault(p.stem, p)
                self._ids = ids
            return self._ids.get(doc_id)

    def __len__(self) -> int:
        return len(self._entries)


# --------------------------------------------------------------------------- git sync

_CREDENTIALS = re.compile(r"(\w+://)[^/\s@]+@")

SYNC_TEXT = {
    "conflict": "원격 동기화 실패: 원격 저장소의 기록과 충돌해서 올리지 못했어요. 이 서버의 기록(커밋)은 그대로 있어요. "
                "기록 레포에서 `git pull --rebase`로 충돌을 풀고 push해 주세요.",
    "push": "원격 동기화 실패: 원격 저장소에 기록을 올리지 못했어요(네트워크, 권한 또는 upstream 설정). "
            "이 서버의 기록(커밋)은 그대로 있고, 봇이 계속 다시 시도해요.",
    "unfinished": "원격 동기화 실패: 기록 레포에 끝나지 않은 merge/rebase나 충돌 난 파일이 있어요. 그동안은 새 기록을 "
                  "저장하지 못해요. 서버의 기록 레포에서 `git status`로 확인하고 마무리해 주세요.",
    "locked": "기록 저장 막힘: 기록 레포에 git 잠금 파일(`index.lock` 같은 `*.lock`)이 남아 있어서 새 기록을 저장하지 못해요. "
              "실행 중인 git이 없으면 서버의 기록 레포 `.git`에서 그 파일을 지워 주세요.",
}
COPY_TEXT = ("봇이 멈춘 사이 기록 레포에서 고친 파일이 있어서, 멈추기 전 상태로 되돌리기 전에 사본을 `{ref}`에 남겨 두었어요.")


def _is_git(name: str) -> bool:
    return name == "git" or name.startswith("git-")


def redact(text: str) -> str:
    """Git output without the credentials a remote URL may carry (https://user:token@host/...)."""
    return _CREDENTIALS.sub(r"\1***@", text or "")


class GitSync:
    """Pull (rebase) and push in one worker thread. Requests coalesce in a queue of one, so a burst of
    commits is one sync. `fetch` and `push` run outside the store's locks; only the local rebase takes them.
    A network or push error is retried after each of `delays`; a rebase conflict is aborted at once (the
    local commits stay). A sync after which a lock file still blocks writes is a failed one.
    Entering a failed state calls `store.on_sync_failure(text)` once."""

    DELAYS = (5, 30, 120)
    INTERVAL = 300        # idle: sync this often anyway, so records others pushed arrive
    NET_TIMEOUT = 60      # seconds for one fetch or push
    LOCK_TIMEOUT = 60     # seconds the rebase waits for writes in progress

    def __init__(self, store: "RecordStore", delays: tuple[float, ...] = DELAYS, interval: float = INTERVAL,
                 net_timeout: float = NET_TIMEOUT):
        self.store = store
        self.delays = tuple(delays)
        self.interval = interval
        self.net_timeout = net_timeout
        self.problem: str | None = None
        self.kind: str | None = None
        self.since: dt.datetime | None = None
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._state_lock = threading.Lock()

    def request(self) -> None:
        self._ensure_thread()
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(True)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(True)
        if self._thread is not None:
            self._thread.join(timeout)

    def _ensure_thread(self) -> None:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, name="aljal-git-sync", daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(queue.Empty):
                self._queue.get(timeout=self.interval)
            if self._stop.is_set():
                break
            try:
                self.run_once()
            except Exception:  # the worker must outlive one bad run
                log.exception("git sync failed")

    def _net(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            return subprocess.run(["git", "-C", str(self.store.root), *args], capture_output=True, text=True,
                                  timeout=self.net_timeout, env=env, check=False)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} timed out")

    def _attempt(self) -> str:
        s = self.store
        if not s.recover_rebase():
            return "retry"
        if s.unfinished():   # a person's merge or rebase: rebasing or aborting here would destroy their work
            return "unfinished"
        if s._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False).returncode != 0:
            log.error("git sync: the records branch has no upstream; set one with git push -u")
            return "retry"
        fetch = self._net("fetch", "-q")
        if fetch.returncode != 0:
            log.warning("git fetch failed: %s", redact(fetch.stderr.strip())[-500:])
            return "retry"
        with s._tree.exclusive(timeout=self.LOCK_TIMEOUT), s.git_lock:
            if s.unfinished():
                return "unfinished"
            behind = s._git("rev-list", "--count", "HEAD..@{u}", check=False)
            if behind.returncode == 0 and behind.stdout.strip() not in ("", "0"):
                with s.own_rebase() as env:
                    rebase = s._git("rebase", "--autostash", "-q", "@{u}", check=False, env=env)
                    if rebase.returncode < 0:   # killed (out of memory): the next try takes it back
                        return "retry"
                    if rebase.returncode != 0:
                        if "index.lock" in rebase.stderr:   # someone else's git is running: not a conflict
                            return "retry"
                        log.error("git rebase onto the remote failed; local commits kept: %s",
                                  redact((rebase.stderr or rebase.stdout).strip())[-500:])
                        s._git("rebase", "--abort", check=False)
                        return "conflict"
                if s.unfinished():   # --autostash exits 0 when putting a hand edit back conflicts
                    return "unfinished"
            ahead = s._git("rev-list", "--count", "@{u}..HEAD", check=False)
        if ahead.returncode == 0 and ahead.stdout.strip() == "0":
            return "ok"
        push = self._net("push", "-q")
        if push.returncode != 0:
            log.warning("git push failed: %s", redact(push.stderr.strip())[-500:])
            return "retry"
        return "ok"

    def run_once(self) -> bool:
        """One sync with its retries. True when local and remote ended up the same and records can be written."""
        try:
            return self._sync()
        finally:
            self.store.tell_copies()

    def _sync(self) -> bool:
        for attempt in range(len(self.delays) + 1):
            try:
                outcome = self._attempt()
            except LockBusy:
                outcome = "retry"
            except subprocess.TimeoutExpired:
                outcome = "retry"
            if outcome == "ok" and not self.store.write_locks():
                self._recovered()
                return True
            if outcome in ("conflict", "unfinished"):
                self._failed(outcome)
                return False
            if attempt < len(self.delays) and self._stop.wait(self.delays[attempt]):
                return False
        self._failed("unfinished" if self.store.unfinished() else "locked" if self.store.write_locks() else "push")
        return False

    def _failed(self, kind: str) -> None:
        text = SYNC_TEXT[kind]
        with self._state_lock:
            first = self.kind != kind
            self.problem, self.kind = text, kind
            self.since = self.since or dt.datetime.now(dt.timezone.utc)
        log.error("git sync failed (%s); records stay committed locally", kind)
        callback = self.store.on_sync_failure
        if first and callback is not None:
            try:
                callback(text)
            except Exception:  # a failed DM must not stop the worker
                log.exception("telling the admin about the git sync failure failed")

    def _recovered(self) -> None:
        with self._state_lock:
            if self.problem:
                log.info("git sync works again")
            self.problem = self.kind = self.since = None


# --------------------------------------------------------------------------- the store

class RecordStore:
    SQL_SECONDS = 5.0               # one SELECT from the model: a recursive one would otherwise never end
    SQL_MAX_BYTES = 1_000_000       # one value
    SQL_MAX_COLUMNS = 64
    GIT_TIMEOUT = 120               # seconds for one local git command
    INDEX_LOCK_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.5)   # waits for another git process to let index.lock go
    UNFINISHED = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")

    def __init__(self, records_dir: Path, git_push: bool = False, python: str | None = None,
                 scripts_dir: Path | None = None, lock_timeout: float = 30.0):
        self.root = Path(records_dir)
        self.records = self.root / "records"
        self.scripts = Path(scripts_dir) if scripts_dir else self.root / "scripts"
        self.git_push = git_push
        self.python = python or sys.executable
        self.locks = DocLocks(lock_timeout)
        self.git_lock = threading.RLock()
        self._tree = TreeLock()
        self.index = RecordIndex(self.records)
        self.index_db = self.root / ".aljal" / "index.db"
        self._db_lock = threading.Lock()
        self._db_stale = False                  # an index.db update failed: rebuild it whole next time
        self._pending: set[Path] = set()        # files of writes in progress (not committed or rolled back)
        self._pending_lock = threading.Lock()
        self._modules: dict[str, object] = {}
        self._module_lock = threading.Lock()
        self._stamp = self._scripts_stamp()
        self._validator = None
        self._validator_lock = threading.Lock()
        self._git_dirs: tuple[Path, Path] | None = None
        self.on_sync_failure: Callable[[str], bool | None] | None = None   # False: there is nobody to tell
        self.sync = GitSync(self) if git_push else None

    # ---------------------------------------------------------------- locks

    @contextlib.contextmanager
    def doc_lock(self, *keys: str):
        """Hold these documents (ids, or `file:<path>`) for a read-check-write; raises LockBusy past the deadline.
        The background rebase waits: what was read stays true until the write."""
        with self._tree.shared(), self.locks.hold(*keys):
            yield

    def writing(self):
        """Hold while files you write are not committed yet (the background rebase waits)."""
        return self._tree.shared()

    def reading(self):
        """Hold while reading files of the repo: waits only while a rebase is changing them."""
        return self._tree.shared(urgent=True)

    # ---------------------------------------------------------------- scripts as modules

    def _script(self, name: str):
        """scripts/<name>.py of the records repo as a module, or None (missing, or it does not import)."""
        path = self.scripts / f"{name}.py"
        with self._module_lock:
            if name in self._modules:
                return self._modules[name]
            if not path.exists():
                return None
            module_name = f"aljal_{name}_{hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:10]}"
            # no __pycache__ in the records repo (it is a git working tree others pull)
            bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
            try:
                spec = importlib.util.spec_from_file_location(module_name, path)
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                spec.loader.exec_module(module)
            except (Exception, SystemExit) as e:   # an old CLI-only script: the subprocess path stays
                log.warning("scripts/%s.py does not import (%s); running it as a script", name, type(e).__name__)
                sys.modules.pop(module_name, None)
                module = None
            finally:
                sys.dont_write_bytecode = bytecode
            self._modules[name] = module
            return module

    def script(self, name: str, *needs: str):
        """scripts/<name>.py as a module when it has every name in `needs`, else None (missing, or an older
        records repo's script: run it with `run_script` as before)."""
        module = self._script(name)
        return module if module is not None and all(hasattr(module, n) for n in needs) else None

    def _scripts_stamp(self) -> tuple:
        try:
            return tuple(sorted((f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in self.scripts.glob("*.py")))
        except OSError:
            return ()

    def _forget_scripts_if_changed(self) -> None:
        """A pull changed scripts/*.py: import them again (and the siblings they import by bare name)."""
        stamp = self._scripts_stamp()
        with self._module_lock:
            if stamp == self._stamp:
                return
            self._stamp = stamp
            if not self._modules:
                return
            self._modules.clear()
            scripts = str(self.scripts.resolve())
            for name, module in list(sys.modules.items()):
                file = getattr(module, "__file__", None) or ""
                if file and str(Path(file).resolve().parent) == scripts:
                    sys.modules.pop(name, None)

    def _validator_obj(self):
        mod = self.script("validate", "Validator")
        if mod is None:
            return None
        with self._validator_lock:
            if self._validator is None:
                self._validator = mod.Validator()
            return self._validator

    # ---------------------------------------------------------------- freshness

    def _git_dir(self) -> tuple[Path, Path] | None:
        """(git dir, common dir) of the records repo, read from `.git` (a folder, or a worktree's file)."""
        if self._git_dirs is not None:
            return self._git_dirs
        dot = self.root / ".git"
        try:
            if dot.is_dir():
                gitdir = dot
            elif dot.is_file():
                line = dot.read_text(encoding="utf-8").strip()
                if not line.startswith("gitdir:"):
                    return None
                gitdir = Path(line[7:].strip())
                gitdir = gitdir if gitdir.is_absolute() else (self.root / gitdir).resolve()
            else:
                return None
            common = gitdir
            if (gitdir / "commondir").exists():
                c = Path((gitdir / "commondir").read_text(encoding="utf-8").strip())
                common = c if c.is_absolute() else (gitdir / c).resolve()
        except OSError:
            return None
        self._git_dirs = (gitdir, common)
        return self._git_dirs

    def head(self) -> str | None:
        """The commit HEAD points at, read from files (no subprocess); None when unknown."""
        dirs = self._git_dir()
        if dirs is None:
            return None
        gitdir, common = dirs
        try:
            head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
            if not head.startswith("ref: "):
                return head
            ref = head[5:].strip()
            for base in (gitdir, common):
                f = base / ref
                if f.is_file():
                    return f"{ref}@{f.read_text(encoding='utf-8').strip()}"
            packed = common / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if line.endswith(" " + ref):
                        return f"{ref}@{line.split()[0]}"
            return f"{ref}@unborn"
        except OSError:
            return None

    def _fresh(self) -> None:
        """Before a read: load the index once, and again (changed files only) when git HEAD moved."""
        with self.reading():
            self._refresh_index()

    def _refresh_index(self) -> None:
        head = self.head()
        with self.index.lock:
            if self.index.loaded and head is not None and head == self.index.head:
                return
            first = not self.index.loaded
            changed = self.index.rescan()
            moved = not first and head != self.index.head
            self.index.head = head
        if moved and head is not None:
            self._forget_scripts_if_changed()
            with self._validator_lock:
                self._validator = None   # a pull may change schemas too: re-read everything once
        if first:
            self._update_db(None)
        elif changed:
            self._update_db(changed)

    def refresh(self) -> None:
        """Re-read changed records now (after something outside the store changed them)."""
        with self.index.lock:
            self.index.head = None
        self._fresh()

    # ---------------------------------------------------------------- reading

    def path_of(self, doc_id: str) -> Path | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", doc_id or ""):
            return None
        with self.reading():
            return self._path_of(doc_id)

    def _path_of(self, doc_id: str) -> Path | None:
        self._fresh()
        path = self.index.path_of(doc_id)
        if path is not None and path.exists():
            return path
        # not committed yet, or the index is full: look on disk like before the index
        path = next(iter(sorted(self.records.rglob(f"{doc_id}.md"))), None)
        if path is not None:
            self.index.refresh([path])
        return path

    def read(self, doc_id: str) -> tuple[dict, str] | None:
        with self.reading():
            path = self.path_of(doc_id)
            if path is None:
                return None
            try:
                return parse(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None

    def bodies(self) -> dict[str, str]:
        """{file name without .md: body} of every record as it is now (the strings the index holds, no copies)."""
        self._fresh()
        return {path.stem: e.body for path, e in self.index.entries()}

    def all_of(self, doc_type: str) -> list[dict]:
        self._fresh()
        return [{k: list(v) if isinstance(v, list) else v for k, v in e.data.items()}
                for _, e in self.index.entries() if e.data is not None and e.data.get("type") == doc_type]

    def _rows(self, index_mod, view: Callable[[str, dict], dict | None] | None = None) -> list[dict]:
        """The records as index.load_docs shapes them, for search.search_docs and prep.brief_docs. `view` (reach.py)
        gives each, by its repo-relative path, as the asker may see it, or None to leave it out."""
        self._fresh()
        rows = []
        for path, e in self.index.entries():
            if e.row is _UNSET:
                e.row = index_mod.doc_from_text(path, e.text) if index_mod._indexed(path) else None
            row = e.row
            if row is not None and view is not None:
                row = view(path.relative_to(self.root).as_posix(), row)
            if row is not None:
                rows.append(row)
        return rows

    def suggest(self, merchant: str | None = None, owner: str | None = None, card: str | None = None,
                biz_no: str | None = None) -> dict:
        """scripts/suggest.py's answer from the in-memory records; {} when the repo has none or it fails (the draft
        is made without it)."""
        mod = self.script("suggest", "suggest", "purpose_line")
        if mod is None:
            return {}
        try:
            self._fresh()
            recorded = []
            for _, e in self.index.entries():
                if e.data and e.data.get("type") == "expense" and e.data.get("status") == "recorded":
                    if e.purpose is _UNSET:
                        e.purpose = mod.purpose_line(e.body)
                    recorded.append({**e.data, "_purpose": e.purpose})
            recorded.sort(key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")), reverse=True)
            return mod.suggest(recorded, merchant, biz_no, card, owner)
        except Exception:
            log.exception("suggest failed")
            return {}

    def _search_modules(self, *names: str) -> list:
        mods = [self._script(n) for n in ("index", *names)]
        if any(m is None for m in mods) or not hasattr(mods[0], "doc_from_text"):
            raise ScriptError("search is not installed in this records repo (scripts/index.py, search.py)")
        return mods

    def search(self, query: str, doc_type: str | None = None, limit: int = 20, view: Callable | None = None) -> list[dict]:
        """scripts/search.py over the in-memory records (search.search_docs). Raises QueryError for an empty
        query and ScriptError when the repo has no search."""
        index_mod, search_mod = self._search_modules("search")
        if not hasattr(search_mod, "search_docs"):
            raise ScriptError("scripts/search.py has no search_docs; update the records repo's scripts")
        try:
            return search_mod.search_docs(self._rows(index_mod, view), query, doc_type, limit)
        except search_mod.SearchError as e:
            raise QueryError(str(e)) from None

    def prep(self, query: str, today: dt.date, days: int | None = None, view: Callable | None = None) -> dict:
        """scripts/prep.py's pre-meeting brief over the in-memory records (prep.brief_docs)."""
        index_mod, prep_mod = self._search_modules("prep")
        if not hasattr(prep_mod, "brief_docs"):
            raise ScriptError("scripts/prep.py has no brief_docs; update the records repo's scripts")
        try:
            return prep_mod.brief_docs(self._rows(index_mod, view), query, today, days or prep_mod.DEFAULT_DAYS)
        except prep_mod.search.SearchError as e:
            raise QueryError(str(e)) from None

    def search_sql(self, sql: str, limit: int = 200, view: Callable | None = None) -> tuple[list[str], list[tuple]]:
        """One read-only SELECT on .aljal/index.db (search.run_sql), which every write keeps current; with `view`,
        on a database that holds nothing else."""
        index_mod, search_mod = self._search_modules("search")
        if view is not None:
            if not hasattr(index_mod, "in_memory"):
                raise ScriptError("scripts/index.py has no in_memory; update the records repo's scripts")
            con = index_mod.in_memory(self._rows(index_mod, view))
        else:
            self._fresh()
            if self._db_stale or not self.index_db.exists():
                self._update_db(None)
            try:
                con = search_mod.connect(self.index_db)
            except search_mod.SearchError as e:
                raise QueryError(str(e)) from None
        # here too, not only in search.py: an older records repo's copy sets no limit
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, self.SQL_MAX_BYTES)
        con.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, self.SQL_MAX_COLUMNS)
        deadline = time.monotonic() + self.SQL_SECONDS
        con.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
        try:
            return search_mod.run_sql(con, sql, limit)
        except search_mod.SearchError as e:
            raise QueryError(str(e)) from None
        finally:
            con.close()

    def schema(self, doc_type: str) -> dict:
        path = self.root / "schemas" / f"{doc_type}.schema.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def required_keys(self, doc_type: str) -> set[str]:
        common = self.root / "schemas" / "_common.schema.json"
        keys = set(self.schema(doc_type).get("required", []))
        if common.exists():
            keys |= set(json.loads(common.read_text(encoding="utf-8")).get("required", []))
        return keys

    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(self.root.resolve()))

    # ---------------------------------------------------------------- scripts

    def run_script(self, name: str, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
        script = self.scripts / name
        if not script.exists():
            raise ScriptError(f"scripts/{name} is missing in the records repo")
        with self._tree.shared():
            return subprocess.run([self.python, str(script), *args], cwd=self.root, capture_output=True,
                                  text=True, timeout=timeout)

    def validate(self, paths: list[Path], hold: list[Path] = ()) -> dict[Path, list[str]]:
        """Errors of `paths`, checked with every record under records/ (so references resolve). In process
        (validate.Validator: only changed files are read again) when the repo's validate.py has it."""
        validator = self._validator_obj()
        if validator is not None:
            try:
                with self._validator_lock:
                    return validator.errors(self.records, list(paths), hold=list(hold))
            except Exception as e:  # a validator bug must refuse the write, not crash the bot
                log.exception("validate.Validator failed")
                return {p: [f"validate.py failed: {type(e).__name__}: {e}"] for p in paths}
        proc = self.run_script("validate.py", "--format", "json", str(self.records))
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            msg = (proc.stderr or proc.stdout).strip()[-1500:] or f"validate.py exited {proc.returncode}"
            return {p: [f"validate.py failed: {msg}"] for p in paths}
        wanted = {Path(p).resolve(): Path(p) for p in paths}
        out: dict[Path, list[str]] = {}
        for key, errs in report.get("errors", {}).items():
            resolved = (self.root / key).resolve()
            if resolved in wanted:
                out[wanted[resolved]] = list(errs)
        return out

    def check_all(self) -> dict[Path, list[str]]:
        """{path: errors} of every record, as `validate.py records/` reports them; a write in progress is left out."""
        with self.reading(), self.git_lock:
            pending = set(self._pend([], False))
            paths = [p for p in sorted(self.records.rglob("*.md")) if p.name != "README.md" and p not in pending]
            return self.validate(paths, hold=list(pending))

    def _update_db(self, paths: list[Path] | None) -> None:
        """Keep .aljal/index.db current for the CLI and SQL search: the rows of `paths`, or all (None).
        The index is disposable, so failures only log."""
        mod = self.script("index", "update")
        if mod is None:
            if paths and (self.scripts / "index.py").exists():
                self._reindex()   # an older records repo: the whole index, as before
            return
        try:
            with self._db_lock:
                if paths is None or self._db_stale:
                    mod.build(self.records, self.index_db)
                    self._db_stale = False
                else:
                    mod.update(self.records, self.index_db, paths)
        except Exception as e:  # sqlite errors, a full disk: search falls back to the in-memory index
            self._db_stale = True
            log.warning("index.db update failed: %s", type(e).__name__)

    def _reindex(self) -> None:
        """An older records repo: rebuild .aljal/index.db with scripts/index.py."""
        try:
            proc = self.run_script("index.py", timeout=120)
            if proc.returncode != 0:
                log.warning("index.py failed: %s", proc.stderr.strip()[-500:])
        except subprocess.TimeoutExpired:
            log.warning("index.py timed out")

    # ---------------------------------------------------------------- git

    def _git(self, *args: str, check: bool = True, env: dict | None = None,
             text: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=text,
                              timeout=self.GIT_TIMEOUT, check=check, env={**os.environ, **env} if env else None)

    def is_git(self) -> bool:
        if self._git_dirs is not None:
            return True
        ok = self._git("rev-parse", "--is-inside-work-tree", check=False).returncode == 0
        if ok:
            self._git_dir()
        return ok

    def start_sync(self) -> None:
        """Bot start: pull and push once now, then after every commit and every few minutes."""
        if not self.is_git():
            return
        if self.sync is not None:
            self.sync.request()
        else:   # in a thread: Discord starts the scheduler on its event loop, where a DM cannot be sent
            threading.Thread(target=self._tell_at_start, name="aljal-start", daemon=True).start()

    def _tell_at_start(self) -> None:
        """Without a sync nothing else finds a lock file that a kill during a commit left: every write is refused."""
        self.tell_copies()
        if self.write_locks() and self.on_sync_failure is not None:
            try:
                self.on_sync_failure(SYNC_TEXT["locked"])
            except Exception:   # the log has it (write_locks)
                log.exception("telling the admin about a lock file failed")

    def sync_problem(self) -> str | None:
        """The 원격 동기화 실패 line for the morning brief while the last sync failed, else None."""
        return self.sync.problem if self.sync is not None else None

    def unfinished(self, *paths: str) -> str | None:
        """What a person (or a sync) left half done: a merge, rebase, cherry-pick or revert, or unmerged files
        among `paths` (all files without any). None when the repo takes commits."""
        if not self.is_git():
            return None
        dirs = self._git_dir()
        found = next((n for n in self.UNFINISHED if dirs and (dirs[0] / n).exists()), None)
        if found:
            return found
        return "unmerged files" if self._git("ls-files", "-u", "--", *paths, check=False).stdout.strip() else None

    # A rebase of ours that was killed is told from a person's by HEAD's reflog: before ours, its last line goes into
    # the REBASING file of the git dir, and ours logs its steps as SYNC_ACTION. Any other step after that line is a
    # person's (their abort, their own rebase): then the repo is theirs and is left alone.
    # That file's time also tells what the killed git left: lock files and a half-written file are ours only when
    # they were made within GIT_TIMEOUT after it, as a rebase of ours never runs longer.
    REBASING = "aljal-rebase"
    SYNC_ACTION = "aljal sync"
    COPIES = "aljal-copies"         # in the git dir: refs of copies (_keep_copy) the admin has not been told about
    COPY_REF = "refs/aljal/cut-rebase-"

    def _head_log(self) -> list[str]:
        try:
            return (self._git_dir()[0] / "logs" / "HEAD").read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, TypeError):   # no reflog, no git dir
            return []

    @contextlib.contextmanager
    def own_rebase(self):
        """Around the background rebase, under its locks: leaves the mark `recover_rebase` needs if it is cut off."""
        gitdir = self._git_dir()[0]
        mark = gitdir / self.REBASING
        write_atomic(mark, (self._head_log() or [""])[-1])
        yield {"GIT_REFLOG_ACTION": self.SYNC_ACTION}
        if not (gitdir / "rebase-merge").exists() and not self._cut_locks(mark.stat().st_mtime):
            mark.unlink(missing_ok=True)

    def recover_rebase(self) -> bool:
        """Take back a background rebase that a kill or a timeout cut off: until then the records read as the
        remote's and every write is refused. The local commits and a person's stashed edits come back; what a person
        changed since is kept in a copy. False: something of it is still there, to be tried again."""
        dirs = self._git_dir()
        if dirs is None or not (dirs[0] / self.REBASING).exists():
            return True
        mark, state = dirs[0] / self.REBASING, dirs[0] / "rebase-merge"
        with self._tree.exclusive(GitSync.LOCK_TIMEOUT), self.git_lock:
            for delay in (*self.INDEX_LOCK_DELAYS, None):   # killed alone, the bot leaves a git that finishes by itself
                if not self._git_running(ours=True):
                    break
                if delay is None:
                    log.warning("the git of the last background rebase is still running")
                    return False
                time.sleep(delay)
            if not state.exists() or self._is_own_rebase(mark.read_text(encoding="utf-8", errors="replace")):
                since = mark.stat().st_mtime
                if not self._drop_locks(since):
                    log.warning("the last background rebase left lock files, and another git is running: left alone")
                    return False
                if state.exists() and not self._take_back(state, mark, since):
                    return False
            mark.unlink(missing_ok=True)
            with self.index.lock:
                self.index.head = None
        return True

    def _take_back(self, state: Path, mark: Path, since: float) -> bool:
        log.warning("the last background rebase was cut off; taking it back")
        env = {"GIT_REFLOG_ACTION": self.SYNC_ACTION}   # cut off itself, this is still ours
        onto = self._word(state / "onto")
        moved = (state / "head-name").exists()          # else cut before it moved HEAD: at most edits are stashed
        whole, half = self._leftovers(onto, since) if moved and onto else ([], [])
        try:
            copy, in_the_way = self._keep_copy(state, half)
        except (GitError, OSError, subprocess.TimeoutExpired) as e:
            log.error("could not copy what changed since; the rebase stays as it is: %s", redact(str(e))[-500:])
            return False
        for path in (self.root / rel for rel in whole + in_the_way):   # git refuses to overwrite them
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
        os.utime(mark)   # the locks a kill from here on leaves are ours too
        if moved:
            r = self._git_wait("rebase", "--abort", env=env)
        else:
            stashed = (state / "autostash").exists()
            r = self._git_wait("rebase", "--quit", env=env)
            if r.returncode == 0 and stashed:
                r = self._git("stash", "pop", "-q", check=False)
                if r.returncode != 0 and not copy:   # cut while stashing: some of the edits are still in the files
                    self._git_wait("reset", "-q", "--hard", env=env)
                    r = self._git("stash", "pop", "-q", check=False)
        if r.returncode != 0:
            log.error("could not take back the rebase: %s", redact((r.stderr or r.stdout).strip())[-500:])
        return not state.exists()

    @staticmethod
    def _word(path: Path) -> str:
        """The one line of a file of git's, "" without it."""
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _blobs(self, *args: str, env: dict | None = None) -> list[tuple[str, str]]:
        """(path, blob) of `git ls-tree -r <tree>` or `git ls-files -s`."""
        out = self._git(*args, "-z", check=False, env=env, text=False).stdout
        rows = [os.fsdecode(row).partition("\t") for row in out.split(b"\0") if row]
        return [(path, info.split()[2 if args[0] == "ls-tree" else 1]) for info, _, path in rows]

    def _leftovers(self, onto: str, since: float) -> tuple[list[str], list[str]]:
        """New files of the remote that a cut checkout wrote but did not list yet: untracked, they would refuse every
        later pull. (whole ones, the one it was writing). Whole: byte for byte the remote's. Half: the beginning of
        the remote's, written while our rebase ran and after all the others."""
        theirs, whole, half = dict(self._blobs("ls-tree", "-r", onto)), [], []
        out = self._git("ls-files", "-o", "-z", "--exclude-standard", check=False, text=False).stdout
        for rel in (os.fsdecode(x) for x in out.split(b"\0") if x):
            path = self.root / rel
            if rel not in theirs or path.is_symlink() or not path.is_file():
                continue
            if self._git("hash-object", "--", rel, check=False).stdout.strip() == theirs[rel]:
                whole.append(rel)
            elif since <= path.stat().st_mtime <= since + self.GIT_TIMEOUT:
                full = self._git("cat-file", "--filters", f"{onto}:{rel}", check=False, text=False)
                if full.returncode == 0 and full.stdout.startswith(path.read_bytes()):
                    half.append(rel)
        last = max((self.root / rel).stat().st_mtime_ns for rel in whole + half) if half else 0
        return whole, half if len(half) == 1 and (self.root / half[0]).stat().st_mtime_ns == last else []

    def _keep_copy(self, state: Path, half: list[str]) -> tuple[str, list[str]]:
        """Before the abort resets the files: when a person changed some since the rebase was cut off, commit all
        tracked files, and untracked ones in the abort's way, to a ref of their own (never pushed). Returns
        it, or "" when every file is as the rebase left it, and those untracked files (`half` included). Uses an index
        of its own; raises GitError when it cannot."""
        ours = self._word(state / "orig-head")
        stashed = self._word(state / "autostash")
        steps = [x.split() for x in self._word(state / "done").splitlines()]
        picked = steps[-1][1] if steps and len(steps[-1]) > 1 else ""
        known: dict[str, set[str]] = {}
        for tree in filter(None, ("HEAD", self._word(state / "onto"), ours, stashed, "AUTO_MERGE", picked)):
            for path, blob in self._blobs("ls-tree", "-r", tree):
                known.setdefault(path, set()).add(blob)
        with tempfile.TemporaryDirectory(prefix="aljal-copy-", dir=state.parent) as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), "GIT_LITERAL_PATHSPECS": "1"}

            def run(*args: str) -> str:
                r = self._git(*args, check=False, env=env)
                if r.returncode != 0:
                    raise GitError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()}")
                return r.stdout.strip()
            if (state.parent / "index").exists():   # it lists new files a person staged
                shutil.copy2(state.parent / "index", env["GIT_INDEX_FILE"])
            else:
                run("read-tree", "HEAD")
            run("add", "-u")
            listed = {path for path, _ in self._blobs("ls-files", "-s", env=env)}
            back = {path for tree in (ours, stashed) if tree for path, _ in self._blobs("ls-tree", "-r", tree)}
            loose = [p for p in sorted(back - listed) if os.path.lexists(self.root / p)] + half
            for n in range(0, len(loose), 500):
                run("add", "-f", "--", *loose[n:n + 500])
            changed = [path for path, blob in self._blobs("ls-files", "-s", env=env) if blob not in known.get(path, ())
                       and not ((self.root / path).is_file() and (self.root / path).stat().st_size == 0)]
            if not changed:
                return "", loose
            tree = run("write-tree")
            for line in run("for-each-ref", "--format=%(tree) %(refname)", self.COPY_REF + "*").splitlines():
                if line.startswith(tree + " "):   # kept by an earlier try
                    return line.partition(" ")[2], loose
            commit = run("commit-tree", tree, "-p", "HEAD", "-m", "aljal: files before a cut-off rebase was taken back")
            ref = f"{self.COPY_REF}{dt.datetime.now():%Y%m%d-%H%M%S}"
            run("update-ref", ref, commit, "")   # "": it must not exist yet
        log.warning("%d files changed since the rebase was cut off; copied to %s", len(changed), ref)
        copies = state.parent / self.COPIES
        write_atomic(copies, "\n".join(filter(None, (self._word(copies), ref))))
        return ref, loose

    def tell_copies(self) -> None:
        """Tell the admin once of each copy; kept for the next sync while the messenger cannot send."""
        dirs = self._git_dir()
        refs = self._word(dirs[0] / self.COPIES).splitlines() if dirs else []
        if not refs or self.on_sync_failure is None:
            return
        try:
            told = self.on_sync_failure(COPY_TEXT.format(ref="`, `".join(refs)))
        except Exception:  # a failed DM must not stop the worker
            log.exception("telling the admin about a copy failed")
            return
        if told is not False:   # False: the admin has no messenger ID
            (dirs[0] / self.COPIES).unlink(missing_ok=True)

    # ---- lock files

    @staticmethod
    def _stats(paths) -> dict[Path, os.stat_result]:
        out = {}
        for path in paths:
            with contextlib.suppress(OSError):
                out[path] = path.stat()
        return out

    def _branch_lock(self) -> Path:
        gitdir, common = self._git_dir()
        ref = self._word(gitdir / "rebase-merge" / "head-name") or self._word(gitdir / "HEAD").removeprefix("ref: ")
        return common / f"{ref}.lock"

    def _cut_locks(self, since: float) -> dict[Path, os.stat_result]:
        """Lock files made while the rebase begun at `since` may have run."""
        gitdir, common = self._git_dir()
        paths = {*gitdir.glob("*.lock"), *common.glob("*.lock"), self._branch_lock(), common / "refs" / "stash.lock"}
        return {p: st for p, st in self._stats(paths - {common / "config.lock"}).items()
                if since <= st.st_mtime <= since + self.GIT_TIMEOUT}

    def _lasting(self, find: Callable[[], dict[Path, os.stat_result]]) -> list[Path]:
        """The lock files of `find` that stay the same for the whole INDEX_LOCK_DELAYS."""
        def seen() -> dict:
            return {path: (st.st_ino, st.st_mtime_ns) for path, st in find().items()}
        locks = seen()
        for delay in self.INDEX_LOCK_DELAYS:
            if not locks:
                break
            time.sleep(delay)
            now = seen()
            locks = {path: key for path, key in locks.items() if now.get(path) == key}
        return list(locks)

    def write_locks(self) -> list[Path]:
        """Lock files that refuse every write now, whoever left them; not one that is held for a moment."""
        dirs = self._git_dir()
        if dirs is None:
            return []

        def find():
            return self._stats((dirs[0] / "index.lock", dirs[0] / "HEAD.lock", self._branch_lock()))
        locks = self._lasting(find)
        if locks:
            with self.git_lock:   # a commit of ours with a slow hook is over now
                locks = [p for p in locks if p.exists()]
        if locks:
            log.error("lock files refuse every write: %s", ", ".join(map(str, locks)))
        return locks

    def _drop_locks(self, since: float) -> bool:
        """Remove what the killed git of the rebase begun at `since` left. False: a running git may hold them."""
        locks = self._lasting(lambda: self._cut_locks(since))
        if locks and self._git_running():
            return False
        for path in locks:
            log.warning("removing %s, left by the last background rebase", path.name)
            path.unlink(missing_ok=True)
        return True

    def _git_running(self, ours: bool = False) -> bool:
        """Whether a git process may be working in this repo (`ours`: one of the background rebase). When it cannot
        be told, yes; for `ours`, no."""
        if not Path("/proc/self/cwd").exists():
            if ours:
                return False
            try:
                names = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=10, check=True)
            except (OSError, subprocess.SubprocessError):
                return True
            return any(_is_git(Path(x.strip()).name) for x in names.stdout.splitlines())
        places = [str(p.resolve()) for p in (self.root, *self._git_dir())]
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if not _is_git((proc / "comm").read_text(errors="replace").strip()):
                    continue
                if ours and f"GIT_REFLOG_ACTION={self.SYNC_ACTION}".encode() not in (proc / "environ").read_bytes():
                    continue
                cwd = os.readlink(proc / "cwd")
                words = [cwd, *os.fsdecode((proc / "cmdline").read_bytes()).split("\0"), self._word(Path(cwd) / ".git")]
            except PermissionError:   # another user's
                if ours:
                    continue
                return True
            except OSError:   # it has ended
                continue
            # the last word is the .git file of a linked worktree: it names this repo
            if any(f"{place}/" in f"{word}/" for word in words for place in places):
                return True
        return False

    def _is_own_rebase(self, before: str) -> bool:
        lines = self._head_log()
        if before:
            if before not in lines:
                return False
            lines = lines[len(lines) - lines[::-1].index(before):]
        elif not lines:   # no reflog to tell by
            return False
        return all(x.partition("\t")[2].startswith(self.SYNC_ACTION) for x in lines)

    def _git_wait(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        """`_git`, tried again while another git process (a person's, an editor's) holds index.lock."""
        for delay in (*self.INDEX_LOCK_DELAYS, None):
            r = self._git(*args, check=False, env=env)
            if r.returncode == 0 or delay is None or "index.lock" not in r.stderr:
                return r
            time.sleep(delay)

    def commit(self, paths: list[str], message: str) -> bool:
        """Commit exactly `paths` with the records repo's own author settings; the push follows in the
        background (GitSync). Raises GitError when it cannot, leaving nothing of `paths` staged."""
        if not self.is_git():
            log.warning("%s is not a git repository; writes are not committed", self.root)
            return False
        with self.git_lock:
            if what := self.unfinished(*paths):
                raise GitError(f"git commit refused: the records repo has an unfinished {what}; "
                               "finish or abort it (git status)")
            before = self.head()
            try:
                r = self._git_wait("add", "--", *paths)
                if r.returncode != 0:
                    raise GitError(f"git add failed: {r.stderr.strip()}")
                if self._git("diff", "--cached", "--quiet", "--", *paths, check=False).returncode == 0:
                    return False  # the write changed nothing
                r = self._git_wait("commit", "-q", "-m", message, "--", *paths)
                if r.returncode != 0:
                    self._git_wait("reset", "-q", "--", *paths)
                    raise GitError(f"git commit failed: {(r.stderr or r.stdout).strip()}")
            except subprocess.TimeoutExpired as e:
                if self.head() == before:   # else the commit is in and only something after it hung
                    self._git_wait("reset", "-q", "--", *paths)
                    raise GitError(f"git timed out: {e}") from None
            after = self.head()
            with self.index.lock:
                if self.index.loaded and before is not None and self.index.head == before:
                    self.index.head = after   # our own commit: the entries are refreshed by the caller
        if self.sync is not None:
            self.sync.request()
        return True

    # ---------------------------------------------------------------- writing

    def _new(self, args: dict) -> Path:
        new = self.script("new", "create")
        args = {**args, "title": one_line(args["title"])}   # an older new.py writes the title as given
        if new is not None:
            try:
                _, path = new.create(args["type"], title=args["title"], owner=args["owner"], date=args["date"],
                                     by=args.get("by", "agent"), handle=args.get("handle") or None,
                                     root=self.records)
            except (ValueError, FileExistsError, KeyError) as e:
                raise ScriptError(str(e)) from None
            return Path(path)
        # --flag=value keeps a title that starts with "-" from being read as an option
        cmd = [args["type"], f"--title={args['title']}", f"--owner={args['owner']}", f"--date={args['date']}",
               f"--by={args.get('by', 'agent')}", f"--root={self.records}", "--format=json"]
        if args.get("handle"):
            cmd.append(f"--handle={args['handle']}")
        proc = self.run_script("new.py", *cmd)
        if proc.returncode != 0:
            raise ScriptError((proc.stderr or proc.stdout).strip() or "new.py failed")
        out = json.loads(proc.stdout)
        path = Path(out["path"])
        return path if path.is_absolute() else self.root / path

    def _pend(self, paths, on: bool) -> list[Path]:
        """Mark files as written but not committed; returns the other writes' pending files."""
        with self._pending_lock:
            if on:
                self._pending.update(paths)
            else:
                self._pending.difference_update(paths)
            return [p for p in self._pending if p not in set(paths)]

    def write(self, changes: list[Change], message: str, extra_paths: list[str] | None = None) -> WriteResult:
        """Apply all changes, validate, then commit them together (or roll all back)."""
        keys = [f"new:{ch.create.get('type')}" if ch.create is not None else (ch.doc_id or "") for ch in changes]
        try:
            with self.doc_lock(*keys), self.writing():
                return self._write(changes, message, extra_paths)
        except LockBusy as e:
            return WriteResult(False, errors=[str(e)])

    def _write(self, changes: list[Change], message: str, extra_paths: list[str] | None) -> WriteResult:
        created: list[Path] = []
        backups: dict[Path, str] = {}
        touched: list[Path] = []
        removed: list[Path] = []
        ids: list[str] = []
        try:
            try:
                for ch in changes:
                    if ch.create is not None:
                        path = self._new(ch.create)
                        created.append(path)
                        self._pend([path], True)
                        text = path.read_text(encoding="utf-8")
                        if ch.body is not None:
                            title = one_line(ch.create["title"])
                            body = ch.body if re.search(r"^# ", ch.body, re.M) else f"# {title}\n\n{ch.body}"
                            text = replace_body(text, body)
                        text = set_fields(text, ch.fields)
                        text = drop_placeholder_lines(text, self.required_keys(ch.create["type"]))
                    else:
                        path = self.path_of(ch.doc_id or "")
                        if path is None:
                            raise ScriptError(f"{ch.doc_id} does not exist")
                        text = path.read_text(encoding="utf-8")
                        if ch.remove and not self.in_git(path):
                            raise ScriptError(f"{ch.doc_id} is not removed: git does not have it as it is now")
                        backups.setdefault(path, text)
                        self._pend([path], True)
                        if ch.remove:
                            path.unlink()
                            removed.append(path)
                            continue
                        if ch.body is not None:
                            text = replace_body(text, ch.body)
                        text = set_fields(text, ch.fields)
                    if ch.line:
                        text = add_body_line(text, ch.line)
                    write_atomic(path, text)
                    touched.append(path)
                    ids.append(parse(text)[0].get("id") or path.stem)

                with self.git_lock:   # validate and commit as one step: the next write's check sees this one
                    errors = self.validate(touched, hold=self._pend(created + touched + removed, True))
                    for p in removed:
                        if used := self.referring(p.stem):
                            errors[p] = [f"not removed: {', '.join(used)} refers to it"]
                    if errors:
                        self._rollback(created, backups)
                        flat = [f"{self.rel(p)}: {e}" for p, errs in errors.items() for e in errs]
                        return WriteResult(False, ids, [self.rel(p) for p in touched], flat)
                    message = message.replace("{ids}", ", ".join(ids))
                    rel_paths = [self.rel(p) for p in touched + removed] + list(extra_paths or [])
                    committed = self.commit(rel_paths, message)
                    return WriteResult(True, ids, rel_paths, committed=committed)
            except (ScriptError, ValueError, KeyError, StopIteration, OSError, subprocess.TimeoutExpired) as e:
                log.warning("write refused: %s", e)
                self._rollback(created, backups)
                return WriteResult(False, ids, errors=[self._why(e)])
            except BaseException:   # a bug or a shutdown: still leave no half-done write behind
                self._rollback(created, backups)
                raise
        finally:
            self._pend(created + list(backups) + touched, False)
            changed = self.index.refresh(set(created) | set(backups) | set(touched))
            if changed:
                self._update_db(changed)

    def create(self, doc_type: str, *, title: str, owner: str, date: str, fields: dict | None = None,
               body: str | None = None, by: str = "agent", message: str | None = None,
               extra_paths: list[str] | None = None, line: str = "", handle: str = "") -> WriteResult:
        """`handle`: whose onboarding or offboarding it is; it goes into the id ("" = the owner's, as in new.py)."""
        change = Change(fields=fields or {}, body=body, line=line,
                        create={"type": doc_type, "title": title, "owner": owner, "date": date, "by": by,
                                "handle": handle})
        return self.write([change], message or f"records: add {doc_type} by {by}", extra_paths)

    def update(self, doc_id: str, fields: dict, *, body: str | None = None, message: str | None = None,
               line: str = "") -> WriteResult:
        return self.write([Change(doc_id=doc_id, fields=fields, body=body, line=line)],
                          message or f"records: update {doc_id}")

    def edit_file(self, rel: str, edit: Callable[[str], str], message: str) -> WriteResult:
        """Rewrite one non-record file of the repo (records/memory.md) from its current text ("" when missing),
        then validate and commit it, or put it back. `edit` raises ValueError to refuse."""
        path = self.root / rel
        try:
            with self.doc_lock(f"file:{rel}"), self.writing():
                try:
                    old = path.read_text(encoding="utf-8") if path.exists() else None
                    text = edit(old or "")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    write_atomic(path, text)
                except (OSError, ValueError) as e:
                    log.warning("write of %s refused: %s", rel, e)
                    return WriteResult(False, errors=[self._why(e)])
                back = ([path], {}) if old is None else ([], {path: old})
                with self.git_lock:
                    try:
                        errors = self.validate([path], hold=self._pend([path], True))
                        if errors:
                            self._rollback(*back)
                            return WriteResult(False, paths=[rel], errors=[e for errs in errors.values() for e in errs])
                        return WriteResult(True, paths=[rel], committed=self.commit([rel], message))
                    except (ScriptError, OSError, subprocess.TimeoutExpired) as e:
                        log.warning("write of %s refused: %s", rel, e)
                        self._rollback(*back)
                        return WriteResult(False, paths=[rel], errors=[self._why(e)])
                    except BaseException:
                        self._rollback(*back)
                        raise
                    finally:
                        self._pend([path], False)
                        self.index.refresh([path])
        except LockBusy as e:
            return WriteResult(False, errors=[str(e)])

    def referring(self, doc_id: str) -> list[str]:
        """The other files under records/ that name this record, by id, as they are on disk."""
        named = re.compile(rf"(?<![\w-]){re.escape(doc_id)}(?![\w-])")
        return [p.stem for p in sorted(self.records.rglob("*.md"))
                if p.stem != doc_id and named.search(p.read_text(encoding="utf-8", errors="replace"))]

    def in_git(self, path: Path) -> bool:
        """Whether git holds the file exactly as it is on disk: deleted, it can be brought back."""
        rel = self.rel(path)
        return self.is_tracked(rel) and not self._git("status", "--porcelain", "--", rel, check=False).stdout.strip()

    def first_version(self, doc_id: str) -> tuple[dict, str] | None:
        """The record as it was first committed: what a person changed since differs from it. None: git cannot say."""
        path = self.path_of(doc_id)
        if path is None or not self.is_git():
            return None
        rel = self.rel(path)
        made = self._git("log", "-1", "--diff-filter=A", "--format=%H", "--", rel, check=False).stdout.strip()
        shown = self._git("show", f"{made}:./{rel}", check=False) if made else None
        return parse(shown.stdout) if shown is not None and shown.returncode == 0 else None

    @staticmethod
    def _why(e: Exception) -> str:
        """An error as people may read it: git's words, and a failed file's path on the server, stay in the log."""
        return NOT_STORED if isinstance(e, (GitError, OSError, subprocess.TimeoutExpired)) else str(e)

    def _rollback(self, created: list[Path], backups: dict[Path, str]) -> None:
        """Best effort, file by file: one that cannot be put back does not keep the rest from it."""
        for p, text in [(p, None) for p in created] + list(backups.items()):
            try:
                if text is None:
                    p.unlink(missing_ok=True)
                else:
                    write_atomic(p, text)
            except OSError as e:
                log.error("rollback of %s failed: %s", p, e)

    # ---------------------------------------------------------------- attachments

    def save_attachment(self, data: bytes, ext: str, kind: str, when: dt.date) -> tuple[str, str]:
        """Write attachments/<kind>/YYYY/MM/<sha256>.<ext>; returns (repo-relative path, sha256)."""
        sha = hashlib.sha256(data).hexdigest()
        ext = re.sub(r"[^a-z0-9]", "", ext.lower()) or "bin"
        rel = Path("attachments") / kind / f"{when:%Y}" / f"{when:%m}" / f"{sha}.{ext}"
        path = self.root / rel
        with self.doc_lock(f"file:{rel}"):
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                write_atomic(path, data)
        return str(rel), sha

    def is_tracked(self, rel: str) -> bool:
        if not self.is_git():
            return False
        return self._git("ls-files", "--error-unmatch", "--", rel, check=False).returncode == 0

    def discard_attachment(self, rel: str) -> None:
        """Remove an attachment no record ended up using (never one already committed)."""
        with self.doc_lock(f"file:{rel}"), self.writing(), self.git_lock:
            if not self.is_tracked(rel):
                (self.root / rel).unlink(missing_ok=True)


# --------------------------------------------------------------------------- state.db

class State(StateDB):
    """The bot's own bookkeeping. Not records: never committed, safe to delete."""

    TABLES = (
        "CREATE TABLE IF NOT EXISTS sent (key TEXT PRIMARY KEY, at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS cards (doc_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
        "ts TEXT NOT NULL, at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS photo_waits (user TEXT PRIMARY KEY, doc_id TEXT NOT NULL, "
        "at TEXT NOT NULL)",
    )

    def was_sent(self, key: str) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM sent WHERE key = ?", (key,)).fetchone() is not None

    def mark_sent(self, key: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO sent (key, at) VALUES (?, ?)", (key, self._now()))

    def unmark_sent(self, key: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM sent WHERE key = ?", (key,))

    def card(self, doc_id: str) -> tuple[str, str] | None:
        with self._db() as db:
            row = db.execute("SELECT channel, ts FROM cards WHERE doc_id = ?", (doc_id,)).fetchone()
        return (row[0], row[1]) if row else None

    def set_card(self, doc_id: str, channel: str, ts: str, at: dt.datetime | None = None) -> None:
        when = at.astimezone(dt.timezone.utc).isoformat(timespec="seconds") if at else self._now()
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO cards (doc_id, channel, ts, at) VALUES (?, ?, ?, ?)",
                       (doc_id, channel, ts, when))

    # a person pressed [사진 보낼게요]: their next photo is the receipt of that expense
    def wait_photo(self, user: str, doc_id: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO photo_waits (user, doc_id, at) VALUES (?, ?, ?)",
                       (user, doc_id, self._now()))

    def wait_photo_again(self, user: str, doc_id: str) -> None:
        """The photo that ended this wait was not its receipt. The button pressed for another expense meanwhile counts."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO photo_waits (user, doc_id, at) VALUES (?, ?, ?)",
                       (user, doc_id, self._now()))

    def photo_wait(self, user: str, hours: int = 24) -> str | None:
        """The expense `user`'s next photo belongs to, if they pressed [사진 보낼게요] within `hours`."""
        with self._db() as db:
            row = db.execute("SELECT doc_id, at FROM photo_waits WHERE user = ?", (user,)).fetchone()
        if not row:
            return None
        age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(row[1])
        return row[0] if age <= dt.timedelta(hours=hours) else None

    def clear_photo_wait(self, user: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM photo_waits WHERE user = ?", (user,))

    def forget_card(self, doc_id: str) -> None:
        """The next card of this record is a new message: the record is gone and its id free again, or its card is in
        the DM of someone who left. What approvals.py told about that approver may be told again."""
        with self._db() as db:
            db.execute("DELETE FROM cards WHERE doc_id = ?", (doc_id,))
            db.execute("DELETE FROM sent WHERE key LIKE ?", (f"approval-left:{doc_id}:%",))

    def card_sent_at(self, doc_id: str) -> dt.datetime | None:
        """When the record's current card went out (aware, UTC), or None."""
        with self._db() as db:
            row = db.execute("SELECT at FROM cards WHERE doc_id = ?", (doc_id,)).fetchone()
        try:
            return dt.datetime.fromisoformat(row[0]) if row else None
        except ValueError:
            return None
