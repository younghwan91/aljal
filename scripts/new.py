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
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schemas"
TEMPLATE_DIR = ROOT / "templates"


def load_schema(doc_type: str) -> dict:
    path = SCHEMA_DIR / f"{doc_type}.schema.json"
    if not path.exists():
        types = sorted(p.name.removesuffix(".schema.json") for p in SCHEMA_DIR.glob("[!_]*.schema.json"))
        sys.exit(f"unknown type {doc_type!r}; one of: {', '.join(types)}")
    return json.loads(path.read_text(encoding="utf-8"))


def next_id(schema: dict, folder: Path, date: dt.date, handle: str) -> str:
    fmt = schema["x-id-format"]
    iso = date.isocalendar()
    fields = {"date": date.strftime("%Y%m%d"), "isoweek": f"{iso.year}W{iso.week:02d}", "handle": handle}
    if "{seq" not in fmt:
        return fmt.format(**fields)
    # find the highest existing sequence number for the same prefix
    probe = fmt.format(**fields, seq=0)
    width = len(re.search(r"\{seq:0(\d+)d\}", fmt).group(1)) if "{seq:0" in fmt else 1
    prefix = probe[: len(probe) - width]
    used = []
    if folder.exists():
        for f in folder.glob(f"{prefix}*.md"):
            tail = f.stem[len(prefix):]
            if tail.isdigit():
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Create a new aljalttak record from a template.")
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

    if not re.match(r"^@[A-Za-z0-9_.-]+$", args.owner):
        sys.exit("--owner must look like @handle")
    schema = load_schema(args.type)
    if args.date is None:
        if "{date}" in schema["x-id-format"]:
            # silently using today would put the wrong date into a permanent id
            sys.exit(f"--date is required for {args.type}: pass the day it happened, not the day you write it")
        args.date = dt.date.today().isoformat()
    date = dt.date.fromisoformat(args.date)
    handle = (args.handle or args.owner).lstrip("@")
    folder = Path(args.root) / schema["x-dir"]
    doc_id = next_id(schema, folder, date, handle)
    target = folder / f"{doc_id}.md"
    if target.exists():
        sys.exit(f"{target} already exists; not overwriting")

    title = args.title.replace('"', "'")
    values = {"id": doc_id, "title": f'"{title}"', "date": args.date, "owner": f'"{args.owner}"',
              "created_by": args.by, "reviewed_by": '""'}
    if args.type in ("onboarding", "offboarding") and args.handle:
        values["person"] = f'"@{handle}"'
    if args.type == "onboarding":
        values["start_date"] = args.date
    if args.type == "offboarding":
        values["last_day"] = args.date
    text = fill((TEMPLATE_DIR / f"{args.type}.md").read_text(encoding="utf-8"), values)
    folder.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    if args.format == "json":
        print(json.dumps({"id": doc_id, "path": str(target)}, ensure_ascii=False))
    else:
        print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
