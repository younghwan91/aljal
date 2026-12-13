"""The only way the bot writes records: write -> scripts/validate.py -> git commit (-> push).

One lock serialises every write, so commits land in order. A write that fails
validation is rolled back (new files removed, changed files restored), nothing is
committed, and the validator's errors are returned to the caller (the agent reads
them and fixes its input).

Also here: the small frontmatter reader/writer the bot needs, and `State`, the
bot's own SQLite file (`.aljal/state.db`) for sent reminders and card messages.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import logging
import re
import sqlite3
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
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
    if not lines or lines[0].strip() != "---":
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
            data[list_key].append(_scalar(_strip_comment(item.group(1))))
            continue
        m = KEY_LINE.match(line)
        if not m:
            continue
        key, raw = m.group(1), _strip_comment(m.group(2)).strip()
        if raw == "":
            data[key] = []
            list_key = key
            continue
        list_key = None
        if raw.startswith("[") and raw.endswith("]"):
            inner = raw[1:-1].strip()
            data[key] = [_scalar(x) for x in _split_flow(inner)] if inner else []
        else:
            data[key] = _scalar(raw)
    return data, "\n".join(lines[end + 1:])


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
    s = str(value).replace("\n", " ").strip()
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
        idx = next((i for i in range(1, end) if KEY_LINE.match(lines[i])
                    and KEY_LINE.match(lines[i]).group(1) == key), None)
        if idx is None:
            if value is not None:
                lines.insert(end, f"{key}: {format_value(value)}")
                end += 1
            continue
        stop = idx + 1
        if _strip_comment(KEY_LINE.match(lines[idx]).group(2)).strip() == "":
            while stop < end and re.match(r"^\s*-\s", lines[stop]):
                stop += 1
        new = [] if value is None else [f"{key}: {format_value(value)}"]
        lines[idx:stop] = new
        end += len(new) - (stop - idx)
    return "\n".join(lines)


def replace_body(text: str, body: str) -> str:
    lines = text.split("\n")
    end = _fm_end(lines)
    return "\n".join(lines[: end + 1]) + "\n\n" + body.strip("\n") + "\n"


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


class ScriptError(RuntimeError):
    pass


class RecordStore:
    def __init__(self, records_dir: Path, git_push: bool = False, python: str | None = None,
                 scripts_dir: Path | None = None):
        self.root = Path(records_dir)
        self.records = self.root / "records"
        self.scripts = Path(scripts_dir) if scripts_dir else self.root / "scripts"
        self.git_push = git_push
        self.python = python or sys.executable
        self.lock = threading.RLock()

    # ---------------------------------------------------------------- reading

    def path_of(self, doc_id: str) -> Path | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", doc_id or ""):
            return None
        return next(iter(sorted(self.records.rglob(f"{doc_id}.md"))), None)

    def read(self, doc_id: str) -> tuple[dict, str] | None:
        path = self.path_of(doc_id)
        if path is None:
            return None
        return parse(path.read_text(encoding="utf-8"))

    def all_of(self, doc_type: str) -> list[dict]:
        out = []
        for f in sorted(self.records.rglob("*.md")):
            if f.name == "README.md":
                continue
            try:
                data, _ = parse(f.read_text(encoding="utf-8"))
            except (ValueError, StopIteration, UnicodeDecodeError):
                continue
            if data.get("type") == doc_type:
                out.append(data)
        return out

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
        return subprocess.run([self.python, str(script), *args], cwd=self.root, capture_output=True,
                              text=True, timeout=timeout)

    def validate(self, paths: list[Path]) -> dict[Path, list[str]]:
        """Run scripts/validate.py over records/ (so references resolve) and keep the errors of `paths`."""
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

    # ---------------------------------------------------------------- git

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True,
                              timeout=120, check=check)

    def is_git(self) -> bool:
        return self._git("rev-parse", "--is-inside-work-tree", check=False).returncode == 0

    def _sync(self) -> None:
        if self.git_push and self.is_git():
            r = self._git("pull", "--rebase", "--autostash", "-q", check=False)
            if r.returncode != 0:
                log.warning("git pull failed: %s", r.stderr.strip())

    def commit(self, paths: list[str], message: str) -> bool:
        """Commit exactly `paths` with the records repo's own author settings."""
        if not self.is_git():
            log.warning("%s is not a git repository; writes are not committed", self.root)
            return False
        r = self._git("add", "--", *paths, check=False)
        if r.returncode != 0:
            raise ScriptError(f"git add failed: {r.stderr.strip()}")
        if self._git("diff", "--cached", "--quiet", "--", *paths, check=False).returncode == 0:
            return False  # the write changed nothing
        r = self._git("commit", "-q", "-m", message, "--", *paths, check=False)
        if r.returncode != 0:
            raise ScriptError(f"git commit failed: {(r.stderr or r.stdout).strip()}")
        if self.git_push:
            push = self._git("push", "-q", check=False)
            if push.returncode != 0:
                self._git("pull", "--rebase", "-q", check=False)
                push = self._git("push", "-q", check=False)
                if push.returncode != 0:
                    log.error("git push failed (commit kept locally): %s", push.stderr.strip())
        return True

    # ---------------------------------------------------------------- writing

    def _new(self, args: dict) -> Path:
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

    def write(self, changes: list[Change], message: str, extra_paths: list[str] | None = None) -> WriteResult:
        """Apply all changes, validate, then commit them together (or roll all back)."""
        with self.lock:
            self._sync()
            created: list[Path] = []
            backups: dict[Path, str] = {}
            touched: list[Path] = []
            ids: list[str] = []
            try:
                for ch in changes:
                    if ch.create is not None:
                        path = self._new(ch.create)
                        created.append(path)
                        text = path.read_text(encoding="utf-8")
                        if ch.body is not None:
                            title = ch.create["title"]
                            body = ch.body if re.search(r"^# ", ch.body, re.M) else f"# {title}\n\n{ch.body}"
                            text = replace_body(text, body)
                        text = set_fields(text, ch.fields)
                        text = drop_placeholder_lines(text, self.required_keys(ch.create["type"]))
                    else:
                        path = self.path_of(ch.doc_id or "")
                        if path is None:
                            raise ScriptError(f"{ch.doc_id} does not exist")
                        text = path.read_text(encoding="utf-8")
                        backups.setdefault(path, text)
                        if ch.body is not None:
                            text = replace_body(text, ch.body)
                        text = set_fields(text, ch.fields)
                    path.write_text(text, encoding="utf-8")
                    touched.append(path)
                    ids.append(parse(text)[0].get("id") or path.stem)
            except (ScriptError, ValueError, KeyError, StopIteration, subprocess.TimeoutExpired) as e:
                self._rollback(created, backups)
                return WriteResult(False, ids, errors=[str(e)])

            errors = self.validate(touched)
            if errors:
                self._rollback(created, backups)
                flat = [f"{self.rel(p)}: {e}" for p, errs in errors.items() for e in errs]
                return WriteResult(False, ids, [self.rel(p) for p in touched], flat)

            message = message.replace("{ids}", ", ".join(ids))
            rel_paths = [self.rel(p) for p in touched] + list(extra_paths or [])
            try:
                committed = self.commit(rel_paths, message)
            except ScriptError as e:
                log.error("%s", e)
                return WriteResult(True, ids, rel_paths, [str(e)], committed=False)
            self._reindex()
            return WriteResult(True, ids, rel_paths, committed=committed)

    def create(self, doc_type: str, *, title: str, owner: str, date: str, fields: dict | None = None,
               body: str | None = None, by: str = "agent", message: str | None = None,
               extra_paths: list[str] | None = None) -> WriteResult:
        change = Change(fields=fields or {}, body=body,
                        create={"type": doc_type, "title": title, "owner": owner, "date": date, "by": by})
        return self.write([change], message or f"records: add {doc_type} by {by}", extra_paths)

    def update(self, doc_id: str, fields: dict, *, body: str | None = None, message: str | None = None) -> WriteResult:
        return self.write([Change(doc_id=doc_id, fields=fields, body=body)], message or f"records: update {doc_id}")

    def edit_file(self, rel: str, edit: Callable[[str], str], message: str) -> WriteResult:
        """Rewrite one non-record file of the repo (records/memory.md) from its current text ("" when missing),
        after a pull, then validate and commit it, or put it back. `edit` raises ValueError to refuse."""
        path = self.root / rel
        with self.lock:
            self._sync()
            old = path.read_text(encoding="utf-8") if path.exists() else None
            try:
                text = edit(old or "")
            except ValueError as e:
                return WriteResult(False, errors=[str(e)])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            errors = self.validate([path])
            if errors:
                self._rollback([path] if old is None else [], {} if old is None else {path: old})
                return WriteResult(False, paths=[rel], errors=[e for errs in errors.values() for e in errs])
            try:
                committed = self.commit([rel], message)
            except ScriptError as e:
                log.error("%s", e)
                return WriteResult(True, paths=[rel], errors=[str(e)], committed=False)
            return WriteResult(True, paths=[rel], committed=committed)

    def _rollback(self, created: list[Path], backups: dict[Path, str]) -> None:
        for p in created:
            p.unlink(missing_ok=True)
        for p, text in backups.items():
            p.write_text(text, encoding="utf-8")

    def _reindex(self) -> None:
        """Keep .aljal/index.db fresh for search; the index is disposable, so failures only log."""
        if not (self.scripts / "index.py").exists():
            return
        try:
            proc = self.run_script("index.py", timeout=120)
            if proc.returncode != 0:
                log.warning("index.py failed: %s", proc.stderr.strip()[-500:])
        except subprocess.TimeoutExpired:
            log.warning("index.py timed out")

    # ---------------------------------------------------------------- attachments

    def save_attachment(self, data: bytes, ext: str, kind: str, when: dt.date) -> tuple[str, str]:
        """Write attachments/<kind>/YYYY/MM/<sha256>.<ext>; returns (repo-relative path, sha256)."""
        sha = hashlib.sha256(data).hexdigest()
        ext = re.sub(r"[^a-z0-9]", "", ext.lower()) or "bin"
        rel = Path("attachments") / kind / f"{when:%Y}" / f"{when:%m}" / f"{sha}.{ext}"
        path = self.root / rel
        with self.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(data)
        return str(rel), sha

    def is_tracked(self, rel: str) -> bool:
        if not self.is_git():
            return False
        return self._git("ls-files", "--error-unmatch", "--", rel, check=False).returncode == 0

    def discard_attachment(self, rel: str) -> None:
        """Remove an attachment no record ended up using (never one already committed)."""
        with self.lock:
            if not self.is_tracked(rel):
                (self.root / rel).unlink(missing_ok=True)


# --------------------------------------------------------------------------- state.db

class State:
    """The bot's own bookkeeping. Not records: never committed, safe to delete."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS sent (key TEXT PRIMARY KEY, at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS cards (doc_id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
                       "ts TEXT NOT NULL, at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS photo_waits (user TEXT PRIMARY KEY, doc_id TEXT NOT NULL, "
                       "at TEXT NOT NULL)")

    @contextlib.contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _now() -> str:
        return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    def was_sent(self, key: str) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM sent WHERE key = ?", (key,)).fetchone() is not None

    def mark_sent(self, key: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO sent (key, at) VALUES (?, ?)", (key, self._now()))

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

    def card_sent_at(self, doc_id: str) -> dt.datetime | None:
        """When the record's current card went out (aware, UTC), or None."""
        with self._db() as db:
            row = db.execute("SELECT at FROM cards WHERE doc_id = ?", (doc_id,)).fetchone()
        try:
            return dt.datetime.fromisoformat(row[0]) if row else None
        except ValueError:
            return None
