"""Test doubles: a throwaway records repo with stand-in scripts, and a recording Slack client.

The stand-in `scripts/*.py` speak the CLI contract of design.md §4 (`new.py <type> ... --format json`,
`validate.py --format json <path>`, `report.py --format slack|json [--owner @x]`), so the bot is tested
without depending on the real scripts other branches are still changing. test_store.py also runs the
real scripts for the record types that already exist.
"""
from __future__ import annotations

import atexit
import datetime as dt
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PEOPLE = """\
---
type: people
id: INV-PEOPLE
title: 구성원 목록
date: 2026-12-07
owner: "@minji"
status: active
created_by: human
reviewed_by: ""
---

# 구성원 목록

## 목록

| 핸들 | 이름 | 부르는 이름 | 역할 | 입사일 | 상태 | Slack ID | Discord ID | Telegram ID | KakaoWork ID | Teams ID | NAVER WORKS ID |
|---|---|---|---|---|---|---|---|---|---|---|---|
| @minji | 김민지 | 민지, 대표님 | 대표 | 2025-09-01 | 재직 | U0MINJI | 100000000000000001 | 5000000001 | 8000001 | 29:1minji-TeAmS01 | 0a000000-0000-4000-8000-000000000001 |
| @jun | 박준 | 준 | CTO | 2025-09-01 | 재직 | U0JUN | 100000000000000002 | 5000000002 | 8000002 | 29:1jun-TeAmS02 | 0a000000-0000-4000-8000-000000000002 |
| @seoyeon | 이서연 | 서연 | 운영 | 2026-02-02 | 재직 | U0SEO | 100000000000000003 | 5000000003 | 8000003 | 29:1seo-TeAmS03 | 0a000000-0000-4000-8000-000000000003 |
| @hana | 최하나 | 하나 | 인턴 | 2026-07-01 | 재직 | | | | | | |
"""
# Discord user ids of the people above (fictional snowflakes)
D_MINJI, D_JUN, D_SEO = "100000000000000001", "100000000000000002", "100000000000000003"
# Telegram user ids of the people above (fictional)
T_MINJI, T_JUN, T_SEO = "5000000001", "5000000002", "5000000003"
# KakaoWork user ids of the people above (fictional)
K_MINJI, K_JUN, K_SEO = "8000001", "8000002", "8000003"
# Teams user ids of the people above (fictional)
MS_MINJI, MS_JUN, MS_SEO = "29:1minji-TeAmS01", "29:1jun-TeAmS02", "29:1seo-TeAmS03"
# NAVER WORKS userIds of the people above (fictional)
N_MINJI, N_JUN, N_SEO = (f"0a000000-0000-4000-8000-00000000000{n}" for n in (1, 2, 3))

TOML = """\
timezone = "Asia/Seoul"

[approval]
threshold = 300000
approver = "@minji"
second_approver = "@jun"
second_over = 3000000

[brief]
time = "08:30"
channel = "#ops"
"""

COMMON_PARSER = r'''
import json, re, sys
from pathlib import Path

def scalar(raw):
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

def parse(text):
    lines = text.split("\n")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    data = {}
    for line in lines[1:end]:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if not m:
            continue
        raw = m.group(2).split(" #")[0].strip()
        if raw.startswith("[") and raw.endswith("]"):
            inner = raw[1:-1].strip()
            data[m.group(1)] = [scalar(x) for x in inner.split(",")] if inner else []
        else:
            data[m.group(1)] = scalar(raw)
    return data
'''

TYPES = {
    "task": ("tasks", "TASK-{seq:04d}", ["proposed", "open", "doing", "blocked", "done", "dropped"], ["done", "dropped"],
             ["requested_by", "due", "source"]),
    "approval": ("approvals", "APR-{seq:04d}",
                 ["draft", "requested", "approved", "rejected", "cancelled", "purchased", "closed"],
                 ["approved", "rejected", "cancelled", "purchased", "closed"], ["approver", "amount", "payment_method"]),
    "expense": ("expenses", "EXP-{date}-{seq:02d}", ["needs_info", "recorded"], ["recorded"],
                ["amount", "merchant", "payment_method", "evidence", "category", "match_state"]),
    "meeting": ("meetings", "MTG-{date}-{seq:02d}", ["draft", "final"], ["final"], ["attendees"]),
    "external-meeting": ("external-meetings", "EXT-{date}-{seq:02d}", ["draft", "final"], ["final"],
                         ["company", "attendees"]),
    "decision": ("decisions", "DEC-{seq:04d}", ["proposed", "accepted", "rejected", "superseded"],
                 ["accepted", "rejected"], ["deciders"]),
}

NEW_PY = COMMON_PARSER + r'''
import argparse
TYPES = __TYPES__


class NewError(ValueError):
    pass


def create(doc_type, *, title, owner, date=None, by="agent", handle=None, root):
    if doc_type not in TYPES:
        raise NewError(f"unknown type {doc_type!r}")
    folder, fmt, statuses, final, required = TYPES[doc_type]
    root = Path(root) / folder
    root.mkdir(parents=True, exist_ok=True)
    day = date.replace("-", "")
    seq = 1
    while True:
        doc_id = fmt.format(date=day, seq=seq)
        if not (root / f"{doc_id}.md").exists():
            break
        seq += 1
    lines = ["---", f"type: {doc_type}", f"id: {doc_id}", f'title: "{title}"', f"date: {date}",
             f'owner: "{owner}"', f"status: {statuses[0]}  # " + " | ".join(statuses), f"created_by: {by}",
             'reviewed_by: ""']
    lines += [f'{k}: "{{{{{k}}}}}"' for k in required]
    lines += ['note: "{{optional, delete if unused}}"', "---", "", "<!-- 작성 규칙 -->", "", "# {{title}}", "",
              "## 내용", "", "{{내용}}", ""]
    path = root / f"{doc_id}.md"
    with open(path, "x", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return doc_id, path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("type"); ap.add_argument("--title"); ap.add_argument("--owner"); ap.add_argument("--date")
    ap.add_argument("--by", default="agent"); ap.add_argument("--root"); ap.add_argument("--format", default="text")
    ap.add_argument("--handle")
    a = ap.parse_args()
    doc_id, path = create(a.type, title=a.title, owner=a.owner, date=a.date, by=a.by, handle=a.handle, root=a.root)
    print(json.dumps({"id": doc_id, "path": str(path)}) if a.format == "json" else path)


if __name__ == "__main__":
    main()
'''

VALIDATE_PY = COMMON_PARSER + r'''
TYPES = __TYPES__
INTS = {"amount", "vat", "approved_amount"}


def file_errors(f):
    text = f.read_text(encoding="utf-8")
    errs = []
    try:
        d = parse(text)
    except StopIteration:
        return ["no frontmatter"]
    t = d.get("type")
    if t == "people":
        return []
    if t not in TYPES:
        errs.append(f"unknown type {t}")
    else:
        folder, fmt, statuses, final, required = TYPES[t]
        if d.get("status") not in statuses:
            errs.append(f"status: {d.get('status')!r} is not one of {statuses}")
        for k in required:
            if d.get(k) in (None, "", []):
                errs.append(f"{k}: required field is missing or empty")
        if d.get("created_by") == "agent" and d.get("status") in final and not d.get("reviewed_by"):
            errs.append("status: an agent-written document cannot be final until a person sets reviewed_by")
        if t == "approval" and d.get("status") in ("approved", "rejected") and d.get("decided_by") != d.get("approver"):
            errs.append("decided_by: must equal approver")
        if t == "task" and d.get("status") == "blocked" and not d.get("blocked_reason"):
            errs.append("blocked_reason: required when blocked")
    for k in INTS:
        if k in d and d[k] is not None and not isinstance(d[k], int):
            errs.append(f"{k}: must be an integer, got {d[k]!r}")
    errs += [f"{k}: unfilled placeholder" for k, v in d.items() if "{{" in str(v)]
    if "{{" in text.split("---", 2)[-1]:
        errs.append("unfilled placeholder in the body")
    if d.get("id") and f.stem != d.get("id"):
        errs.append(f"file name must be {d.get('id')}.md")
    return errs


__VALIDATOR__

def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--") and x != "json"]
    files = []
    for p in args:
        p = Path(p)
        files += [f for f in sorted(p.rglob("*.md")) if f.name != "README.md"] if p.is_dir() else [p]
    errors = {}
    for f in files:
        errs = file_errors(f)
        if errs:
            try:
                key = str(f.resolve().relative_to(Path.cwd().resolve()))
            except ValueError:
                key = str(f)
            errors[key] = errs
    print(json.dumps({"checked": len(files), "ok": not errors, "errors": errors}, ensure_ascii=False))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
'''

# the in-process API bot/store.py imports (validate.Validator); without it the store runs validate.py
VALIDATOR = '''
class Validator:
    calls = 0

    def errors(self, records, paths, hold=()):
        Validator.calls += 1
        out = {}
        for p in paths:
            errs = file_errors(Path(p))
            if errs:
                out[p] = errs
        return out
'''

REPORT_PY = r'''
import json, sys
argv = sys.argv[1:]
fmt = argv[argv.index("--format") + 1] if "--format" in argv else "markdown"
owner = argv[argv.index("--owner") + 1] if "--owner" in argv else None
items = {"@jun": [{"doc": "TASK-0001", "due": "2026-12-08"}]}
if owner is None:
    print("*오늘 챙길 일*\n• TASK-0001 @jun" if fmt in ("slack", "discord") else json.dumps({"overdue": items["@jun"]}))
elif fmt == "json":
    print(json.dumps({"today": "2026-12-08", "overdue": items.get(owner, []), "upcoming": []}))
else:
    print(f"*{owner} 오늘 챙길 일*\n• TASK-0001" if owner in items else "")
'''


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def _identity() -> tuple[str, str]:
    """Commit as whoever commits in this repository (so local identity hooks accept the throwaway
    repos); CI has no identity configured, so fall back to a fixture one there."""
    def get(key: str) -> str:
        r = subprocess.run(["git", "-C", str(REPO), "config", "--get", key], capture_output=True, text=True)
        return r.stdout.strip()
    return get("user.name") or "Records Bot", get("user.email") or "records-bot@example.com"


def _init(root: Path) -> None:
    name, email = _identity()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", name)
    _git(root, "config", "user.email", email)
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")


def author(root: Path) -> str:
    return f"{_git(root, 'config', 'user.name').strip()} <{_git(root, 'config', 'user.email').strip()}>"


_TEMP: list[Path] = []
atexit.register(lambda: [shutil.rmtree(p, ignore_errors=True) for p in _TEMP])


def _tempdir(prefix: str) -> Path:
    path = Path(tempfile.mkdtemp(prefix=prefix))
    _TEMP.append(path)
    return path


def make_repo(with_git: bool = True, in_process: bool = True) -> Path:
    """A records repo in a temp dir, with stand-in scripts, INV-PEOPLE, aljal.toml and one commit.
    `in_process=False`: scripts without the import API (an older records repo; the store runs them)."""
    root = _tempdir("aljal-bot-")
    (root / "scripts").mkdir()
    types = repr(TYPES)
    (root / "scripts" / "new.py").write_text(NEW_PY.replace("__TYPES__", types), encoding="utf-8")
    validator = VALIDATE_PY.replace("__TYPES__", types).replace("__VALIDATOR__", VALIDATOR if in_process else "")
    (root / "scripts" / "validate.py").write_text(validator, encoding="utf-8")
    if not in_process:   # an older new.py: no create()
        (root / "scripts" / "new.py").write_text(NEW_PY.replace("__TYPES__", types).replace("def create(", "def _create("
                                                 ).replace("= create(", "= _create("), encoding="utf-8")
    (root / "scripts" / "report.py").write_text(REPORT_PY, encoding="utf-8")
    from bot.main import SCRIPTS_NEED
    for name in ("report", "validate"):   # as new as the bot (main._old_scripts)
        with (root / "scripts" / f"{name}.py").open("a", encoding="utf-8") as f:
            f.writelines(f"def {n}(): ...\n" for n in SCRIPTS_NEED[name])
    (root / "schemas").mkdir()
    (root / "schemas" / "_common.schema.json").write_text(
        '{"required": ["type", "id", "title", "date", "owner", "status", "created_by"]}', encoding="utf-8")
    for t, spec in TYPES.items():
        (root / "schemas" / f"{t}.schema.json").write_text('{"required": %s}' % repr(spec[4]).replace("'", '"'),
                                                           encoding="utf-8")
    (root / "records" / "inventory").mkdir(parents=True)
    (root / "records" / "inventory" / "INV-PEOPLE.md").write_text(PEOPLE, encoding="utf-8")
    (root / "aljal.toml").write_text(TOML, encoding="utf-8")
    (root / ".gitignore").write_text(".aljal/\n", encoding="utf-8")
    if with_git:
        _init(root)
    return root


def keep_imports(test) -> None:
    """The scripts of a temporary repo put themselves first on sys.path and import each other by bare name: undo both
    after `test`, or a later one imports from a folder that is gone."""
    path, modules = list(sys.path), dict(sys.modules)

    def undo():
        sys.path[:] = path
        for name in ("config", "validate"):
            sys.modules.pop(name, None)
            if name in modules:
                sys.modules[name] = modules[name]
    test.addCleanup(undo)


def real_repo() -> Path:
    """A records repo using this repository's real scripts, schemas and templates (for the existing types)."""
    root = _tempdir("aljal-real-")
    for d in ("scripts", "schemas", "templates"):
        shutil.copytree(REPO / d, root / d)
    (root / "records" / "inventory").mkdir(parents=True)
    (root / "records" / "inventory" / "INV-PEOPLE.md").write_text(PEOPLE, encoding="utf-8")
    (root / "aljal.toml").write_text(TOML, encoding="utf-8")
    (root / ".gitignore").write_text(".aljal/\n__pycache__/\n", encoding="utf-8")
    _init(root)
    return root


def example_repo(team_toml: str | None = None) -> Path:
    """A copy of the example company (examples/records) with this repository's real scripts, schemas, templates,
    roles, skills, AGENTS.md and policy.yaml, and the shipped aljal.toml; `team_toml` is appended to it."""
    root = _tempdir("aljal-example-")
    for d in ("scripts", "schemas", "templates", "roles", "skills"):
        shutil.copytree(REPO / d, root / d, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "examples" / "records", root / "records")
    for name in ("AGENTS.md", "policy.yaml"):
        shutil.copy(REPO / name, root / name)
    toml = (REPO / "aljal.toml").read_text(encoding="utf-8")
    (root / "aljal.toml").write_text(toml + ("\n" + team_toml if team_toml else ""), encoding="utf-8")
    (root / ".gitignore").write_text(".aljal/\n__pycache__/\n", encoding="utf-8")
    _init(root)
    return root


def set_status(root: Path, handle: str, status: str) -> None:
    """Write `status` in the 상태 column of `handle`'s row in INV-PEOPLE."""
    path = root / "records" / "inventory" / "INV-PEOPLE.md"
    lines = path.read_text(encoding="utf-8").split("\n")
    column = next([c.strip() for c in x.split("|")].index("상태") for x in lines if x.startswith("| 핸들"))
    at = next(n for n, x in enumerate(lines) if x.startswith(f"| {handle} |"))
    cells = lines[at].split("|")
    cells[column] = f" {status} "
    lines[at] = "|".join(cells)
    path.write_text("\n".join(lines), encoding="utf-8")


def git_log(root: Path) -> list[str]:
    return _git(root, "log", "--format=%an <%ae>|%s").strip().splitlines()


def git_status(root: Path) -> str:
    return _git(root, "status", "--porcelain").strip()


def write_record(root: Path, folder: str, fields: dict, body: str = "# 제목\n\n## 내용\n\n본문\n", commit: bool = True) -> Path:
    from bot.store import format_value
    lines = ["---"] + [f"{k}: {format_value(v)}" for k, v in fields.items()] + ["---", "", body]
    path = root / "records" / folder / f"{fields['id']}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    if commit and (root / ".git").exists():
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", f"add {fields['id']}")
    return path


def refuse(client, call: str, channels: set[str] | None = None) -> None:
    """Make `client.call` raise, as a messenger does for closed DMs (`channels`) or a deleted card (None: always)."""
    real = getattr(client, call)

    def fail(**kw):
        if channels is None or kw.get("channel") in channels:
            raise RuntimeError(f"{call} refused")
        return real(**kw)
    setattr(client, call, fail)


class FakeSlack:
    """Records every Web API call the bot makes; returns just enough for the code to continue."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self._ts = 1000
        self.threads: dict[tuple[str, str], list[dict]] = {}   # (channel, thread ts) -> messages, for replies
        self.channels: dict[str, list[dict]] = {}   # channel -> its messages (oldest first), for history

    def _record(self, name: str, kwargs: dict) -> dict:
        self.calls.append((name, kwargs))
        return kwargs

    def conversations_open(self, **kw):
        self._record("conversations_open", kw)
        return {"channel": {"id": "D" + kw["users"]}}

    def chat_postMessage(self, **kw):
        self._record("chat_postMessage", kw)
        self._ts += 1
        return {"ts": f"{self._ts}.000100", "channel": kw.get("channel")}

    def chat_update(self, **kw):
        return self._record("chat_update", kw)

    def chat_postEphemeral(self, **kw):
        return self._record("chat_postEphemeral", kw)

    def views_open(self, **kw):
        return self._record("views_open", kw)

    def reactions_add(self, **kw):
        return self._record("reactions_add", kw)

    def views_publish(self, **kw):
        return self._record("views_publish", kw)

    def conversations_replies(self, **kw):
        """Two messages a page, so the adapter's paging is exercised."""
        self._record("conversations_replies", kw)
        msgs = self.threads.get((kw["channel"], kw["ts"]), [])
        start = int(kw.get("cursor") or 0)
        page = msgs[start:start + min(2, kw.get("limit", 200))]
        more = start + len(page) < len(msgs)
        return {"messages": page, "response_metadata": {"next_cursor": str(start + len(page)) if more else ""}}

    def conversations_history(self, **kw):
        """Newest first after `oldest`, two messages a page, like conversations.history."""
        self._record("conversations_history", kw)
        msgs = [m for m in reversed(self.channels.get(kw["channel"], []))
                if float(m["ts"]) > float(kw.get("oldest") or 0)]
        start = int(kw.get("cursor") or 0)
        page = msgs[start:start + min(2, kw.get("limit", 100))]
        more = start + len(page) < len(msgs)
        return {"messages": page, "response_metadata": {"next_cursor": str(start + len(page)) if more else ""}}

    def files_info(self, **kw):
        self._record("files_info", kw)
        return {"file": {"id": kw["file"], "url_private": f"https://files.example/{kw['file']}"}}

    def named(self, name: str) -> list[dict]:
        return [kw for n, kw in self.calls if n == name]

    def posts_to(self, channel: str) -> list[dict]:
        return [kw for kw in self.named("chat_postMessage") if kw.get("channel") == channel]


def wait_until(cond, timeout: float = 10.0, step: float = 0.005) -> bool:
    """Poll `cond` until it is true; fail loudly on timeout instead of falling through to a racy assert."""
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    raise AssertionError("condition not met within %.0fs" % timeout)


def unstamped(value: str) -> str:
    """A button id or value without the fingerprint of what its card showed (cards.stamped)."""
    return re.sub(r"~[0-9a-f]{8}", "", value)


def fixed_clock(year=2026, month=12, day=8, hour=10, minute=0):
    kst = dt.timezone(dt.timedelta(hours=9))
    return lambda: dt.datetime(year, month, day, hour, minute, tzinfo=kst)


def dedent(s: str) -> str:
    return textwrap.dedent(s).strip("\n") + "\n"


# --------------------------------------------------------------------------- L1 (bot/l1.py)

def expense_answer(**over) -> dict:
    """An L1 `Expense` answer: a readable card slip of 12,000 won at 카페, 회의비; `over` replaces fields."""
    answer = {"is_expense": True, "reason": None, "title": "카페 · 회의 커피", "date": "2026-12-07", "time": None,
              "amount": 12000, "currency": "KRW", "vat": None, "merchant": "카페", "merchant_biz_no": None, "card_last4": None,
              "approval_no": None, "invoice_no": None, "evidence": "card_slip", "payment_method": "corp_card",
              "category": "회의비", "attendees": [], "counterparty": None, "service": None, "owner": None,
              "from_message": [], "approval": None, "purpose": "회의", "notes": []}
    return {**answer, **over}


def not_an_expense(reason: str = "영수증이 아니에요.") -> dict:
    return expense_answer(is_expense=False, reason=reason, amount=None, date=None, merchant=None)


class FakeL1:
    """Stands in for l1.L1Runner. `answers[flow]` is the answer: a dict (validated into the flow's shape, as
    LLM.parse does), a callable(prompt, ctx) giving one, or an exception to raise. No answer: L1Error.
    `runs` records (flow, prompt, model) of every call."""

    def __init__(self, settings, answers: dict | None = None):
        from bot.l1 import L1Runner
        self._real = L1Runner(settings)   # prompts and models come from the real runner
        self.settings = settings
        self.answers = dict(answers or {})
        self.runs: list[tuple[str, str, str]] = []
        self.ctxs = []

    def prompt(self, flow, platform, **values):
        return self._real.prompt(flow, platform, **values)

    def run(self, flow, prompt, ctx, output, model=None):
        from bot import flows
        from bot.l1 import FAILED, L1Error
        self.runs.append((flow, prompt, model or flows.model_for(flow, self.settings)))
        self.ctxs.append(ctx)
        answer = self.answers.get(flow)
        if callable(answer):
            answer = answer(prompt, ctx)
        if answer is None:
            raise L1Error(FAILED)
        if isinstance(answer, Exception):
            raise answer
        return output.model_validate(answer)
