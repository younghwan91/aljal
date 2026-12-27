#!/usr/bin/env python3
"""Create a new record from a template, with the next free id.

Agents should call this instead of inventing ids or copying templates by hand.

    python3 scripts/new.py decision --title "가격 정책을 좌석제로" --owner @minji
    python3 scripts/new.py meeting --title "주간 회의" --owner @minji --date 2026-12-07 --by agent
    python3 scripts/new.py onboarding --title "@dohyun 온보딩" --owner @jun --handle dohyun --date 2027-01-04

Prints the new file path (or JSON with --format json). Never overwrites a file.
Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schemas"
TEMPLATE_DIR = ROOT / "templates"


class NewError(ValueError):
    """Why a record could not be created (the CLI prints it and exits 1)."""


def load_schema(doc_type: str) -> dict:
    path = SCHEMA_DIR / f"{doc_type}.schema.json"
    if not re.fullmatch(r"[a-z][a-z-]*", doc_type or "") or not path.exists():
        types = sorted(p.name.removesuffix(".schema.json") for p in SCHEMA_DIR.glob("[!_]*.schema.json"))
        raise NewError(f"unknown type {doc_type!r}; one of: {', '.join(types)}")
    return json.loads(path.read_text(encoding="utf-8"))


# repository -> (the commit read last, names of every file deleted up to it): a long-running caller (the bot) reads
# the whole history once, then only what is new
_gone: dict[str, tuple[str, frozenset[str]]] = {}


def _git(folder: Path, *args: str) -> list[str] | None:
    try:
        out = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, encoding="utf-8")
    except OSError:   # no git here
        return None
    return out.stdout.splitlines() if out.returncode == 0 else None


def _deleted(folder: Path) -> frozenset[str]:
    """Ids git remembers as deleted. Their number stays taken: a card, a link or a message that names the old
    record would otherwise mean the new one. Empty outside a git repository."""
    at = _git(folder, "rev-parse", "--show-toplevel", "HEAD")
    if not at or len(at) != 2:
        return frozenset()
    top, head = at
    seen, ids = _gone.get(top, ("", frozenset()))
    if seen == head:
        return ids
    # no path given: git would compare every commit's folders with it, which takes twice as long
    log = ("log", "--diff-filter=D", "--no-renames", "--name-only", "--format=")
    lines = _git(folder, *log, f"{seen}..{head}") if seen else None
    if lines is None:   # the first time, or a rebase left the commit behind and git dropped it
        lines = _git(folder, *log, head) or []
    ids |= {Path(line).stem for line in lines if line.endswith(".md")}
    _gone[top] = (head, ids)
    return ids


def next_id(schema: dict, folder: Path, date: dt.date, handle: str) -> str:
    fmt = schema["x-id-format"]
    iso = date.isocalendar()
    fields = {"date": date.strftime("%Y%m%d"), "isoweek": f"{iso.year}W{iso.week:02d}", "handle": handle}
    if "{seq" not in fmt:
        return fmt.format(**fields)
    # find the highest sequence number ever used for the same prefix
    prefix = fmt.split("{seq")[0].format(**fields)
    used = []
    if folder.exists():
        for name in {f.stem for f in folder.glob(f"{prefix}*.md")} | _deleted(folder):
            tail = name.removeprefix(prefix)
            if tail != name and tail.isdigit():
                used.append(int(tail))
    return fmt.format(**fields, seq=max(used, default=0) + 1)


def fill(template: str, values: dict) -> str:
    """Set frontmatter keys in the template; leave every other {{placeholder}} for the writer."""
    lines = template.split("\n")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    for i in range(1, end):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):", lines[i])
        if m and m.group(1) in values:
            v = values[m.group(1)]
            comment = re.search(r"\s+#.*$", lines[i])
            lines[i] = f"{m.group(1)}: {v}" + (comment.group(0) if comment else "")
    if "title" in values:
        for i in range(end + 1, len(lines)):
            if lines[i].startswith("# "):
                lines[i] = "# " + values["title"].strip('"')
                break
    return "\n".join(lines)


def create(doc_type: str, *, title: str, owner: str, date: str | None = None, by: str = "agent",
           handle: str | None = None, root: Path | str = ROOT / "records") -> tuple[str, Path]:
    """Write a new record from its template with the next free id. Returns (id, path).
    The import path for long-running callers (the bot); raises NewError where the CLI exits."""
    if not re.fullmatch(r"@[A-Za-z0-9_.-]+", owner or ""):
        raise NewError("--owner must look like @handle")
    if by not in ("human", "agent"):
        raise NewError("--by is human or agent")
    schema = load_schema(doc_type)
    if date is None:
        if "{date}" in schema["x-id-format"]:
            # silently using today would put the wrong date into a permanent id
            raise NewError(f"--date is required for {doc_type}: pass the day it happened, not the day you write it")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import config   # only here: the bot always gives the date
        try:
            date = config.today(config.load(start=Path(root))).isoformat()
        except config.ConfigError as e:
            raise NewError(f"config error: {e}") from None
    try:
        day = dt.date.fromisoformat(date)
    except ValueError:
        raise NewError(f"--date {date!r} is not YYYY-MM-DD") from None
    handle = (handle or owner).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", handle):   # it goes into the file name
        raise NewError(f"--handle {handle!r} must look like a handle")
    folder = Path(root) / schema["x-dir"]
    # one line: a line break would add frontmatter keys (reviewed_by) or close the block
    title = " ".join(title.splitlines()).strip().replace('"', "'")
    template = (TEMPLATE_DIR / f"{doc_type}.md").read_text(encoding="utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    for _ in range(100):   # another process may take the same number first: look again
        doc_id = next_id(schema, folder, day, handle)
        target = folder / f"{doc_id}.md"
        try:
            f = open(target, "x", encoding="utf-8")   # "x": never overwrite, even when two callers race
        except FileExistsError:
            if "{seq" in schema["x-id-format"]:
                continue
            raise NewError(f"{target} already exists; not overwriting") from None
        break
    else:
        raise NewError(f"no free id for {doc_type} in {folder}; try again")

    values = {"id": doc_id, "title": f'"{title}"', "date": date, "owner": f'"{owner}"',
              "created_by": by, "reviewed_by": '""'}
    if doc_type in ("onboarding", "offboarding") and handle:
        values["person"] = f'"@{handle}"'
    if doc_type == "onboarding":
        values["start_date"] = date
    if doc_type == "offboarding":
        values["last_day"] = date
    try:
        with f:
            f.write(fill(template, values))
    except BaseException:   # a full disk: no empty or half record keeps the number
        target.unlink(missing_ok=True)
        raise
    return doc_id, target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Create a new aljal record from a template.")
    ap.add_argument("type")
    ap.add_argument("--title", required=True)
    ap.add_argument("--owner", required=True, help="@handle of the person responsible")
    ap.add_argument("--date", help="YYYY-MM-DD: the day it happened (meeting day, incident day, first/last work day). "
                                   "Required for types whose id contains a date; otherwise defaults to today.")
    ap.add_argument("--by", choices=["human", "agent"], default="agent", help="created_by (default: agent)")
    ap.add_argument("--handle", help="for onboarding/offboarding ids: the person's handle without @")
    ap.add_argument("--root", default=str(ROOT / "records"), help="records folder (default: records/)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    try:
        doc_id, target = create(args.type, title=args.title, owner=args.owner, date=args.date, by=args.by,
                                handle=args.handle, root=args.root)
    except (NewError, FileExistsError) as e:
        sys.exit(str(e))
    if args.format == "json":
        print(json.dumps({"id": doc_id, "path": str(target)}, ensure_ascii=False))
    else:
        print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
