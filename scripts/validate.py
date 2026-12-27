#!/usr/bin/env python3
"""Validate aljal documents.

Checks, for every Markdown file under the given paths:
  - frontmatter against schemas/<type>.schema.json (+ schemas/_common.schema.json)
  - required `## ` sections and per-section line rules (action items, tables)
  - conditional rules from the schema: `x-required-when` (a field is required
    when another field has one of some values, e.g. blocked_reason when a task
    is blocked) and `x-require-equal` (decided_by must equal approver)
  - records only: id matches the file name (and the `date` field for date ids),
    no leftover {{placeholders}}, ids are unique, referenced ids exist, an
    agent-written document cannot reach a final status without `reviewed_by`,
    and no two expenses share a receipt image (sha256), a card approval
    (approval_no + card_last4) or an invoice (a 국세청 approval number, or an
    invoice_no at the same merchant). Same date, amount and merchant is a warning only.

Id uniqueness and references are checked per records root (the nearest
ancestor directory named `records`), so `examples/records/` and a company's
`records/` never collide or resolve each other's ids.

Files under a `templates/` directory are checked in template mode: keys and
sections must exist, values may still be {{placeholders}}.

`memory.md` (team memory, records/memory.md) is not a record and has no
frontmatter: headings, blank lines and <!-- comments --> are free, every other
line is `- <text> (@handle, YYYY-MM-DD)`, at most MEMORY_MAX_ENTRIES lines of
at most MEMORY_MAX_TEXT characters of text. The bot adds and removes lines only
when a person presses its button.

Standard library only. Exit code 1 when any error is found.

    python3 scripts/validate.py                 # templates/ examples/ records/
    python3 scripts/validate.py records/decisions/DEC-0003.md
    python3 scripts/validate.py --format json   # machine-readable for agents
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = ROOT / "schemas"
DEFAULT_PATHS = ["templates", "examples", "records"]
PLACEHOLDER = re.compile(r"\{\{[^}]*\}\}")
MEMORY_NAME = "memory.md"
NOTES_NAME = "notes.md"
SKIP_NAMES = {"README.md", MEMORY_NAME, NOTES_NAME}   # not records: other scripts skip them; they have their own check


def is_memory_file(f: Path) -> bool:
    """records/memory.md, or a team's records/teams/<team>/notes.md: lines, not a frontmatter document."""
    return f.name == MEMORY_NAME or (f.name == NOTES_NAME and f.parent.parent.name == "teams")

MEMORY_LINE = re.compile(r"^- (?P<text>\S.*?) \((?P<by>@[A-Za-z0-9_.-]+), (?P<date>\d{4}-\d{2}-\d{2})\)$")
MEMORY_MAX_ENTRIES = 30
MEMORY_MAX_TEXT = 150


# --------------------------------------------------------------------------- frontmatter

class FrontmatterError(ValueError):
    pass


INTEGER = re.compile(r"^-?(0|[1-9][0-9]*)$")


def _scalar(raw: str):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    if raw[:1] in ("@", "`", "{", "*", "&", "!", "%", "|", ">"):
        # these start a special token in real YAML; GitHub and other tools would fail to parse
        raise FrontmatterError(f"value {raw!r} must be quoted (YAML reserves {raw[0]!r} at the start)")
    if raw in ("true", "false"):
        return raw == "true"
    if raw in ("", "~", "null"):
        return None
    if INTEGER.match(raw):
        return int(raw)  # real YAML reads unquoted digits as a number too
    if re.match(r"^\d{1,2}:\d{2}(:\d{2})?$", raw):
        # YAML 1.1 reads 23:14 as the base-60 number 1394
        raise FrontmatterError(f"value {raw!r} must be quoted (YAML reads an unquoted time as a number)")
    if re.match(r"^-?0[0-9]+$", raw):
        # YAML 1.1 reads 0123 as octal 83: a card's last 4 digits would silently change
        raise FrontmatterError(f"value {raw!r} must be quoted (a leading zero makes it an octal number in YAML)")
    return raw


def _strip_comment(raw: str) -> str:
    """Drop a trailing ` # comment` that is not inside quotes."""
    quote = None
    for i, ch in enumerate(raw):
        if ch in "\"'":
            quote = None if quote == ch else (quote or ch)
        elif ch == "#" and quote is None and (i == 0 or raw[i - 1] == " "):
            return raw[:i].rstrip()
    return raw


def _split_flow(inner: str) -> list[str]:
    """Split the inside of `[a, "b, c"]` on commas that are not inside quotes."""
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


def parse_frontmatter(text: str) -> tuple[dict, str, int]:
    """Parse the flat YAML subset aljal uses. Returns (data, body, body_start_line)."""
    lines = text.removeprefix("\ufeff").split("\n")   # Notepad may put a byte order mark first
    if not lines or lines[0].strip() != "---":
        raise FrontmatterError("file must start with a '---' frontmatter block")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise FrontmatterError("frontmatter block is not closed with '---'") from None

    data: dict = {}
    list_key = None
    for n, line in enumerate(lines[1:end], start=2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s*-\s+(.*)$", line)
        if item:
            if list_key is None:
                raise FrontmatterError(f"line {n}: list item without a key")
            data[list_key] = [*(data[list_key] or []), _scalar(_strip_comment(item.group(1)))]
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if not m:
            raise FrontmatterError(f"line {n}: expected 'key: value', got {line!r}")
        key, raw = m.group(1), _strip_comment(m.group(2)).strip()
        if key in data:
            raise FrontmatterError(f"line {n}: duplicate key {key!r}")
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
    body = "\n".join(lines[end + 1:])
    return data, body, end + 2


# --------------------------------------------------------------------------- schemas

@dataclass
class Schema:
    name: str
    required: list[str]
    properties: dict
    id_pattern: re.Pattern
    final_statuses: list[str]
    sections: list[str]
    section_rules: dict
    raw: dict = field(repr=False, default_factory=dict)


def load_schemas(schema_dir: Path = SCHEMA_DIR) -> dict[str, Schema]:
    common = json.loads((schema_dir / "_common.schema.json").read_text(encoding="utf-8"))
    out = {}
    for path in sorted(schema_dir.glob("*.schema.json")):
        if path.name.startswith("_"):
            continue
        s = json.loads(path.read_text(encoding="utf-8"))
        if "x-id-pattern" not in s:  # a config schema (role.schema.json), not a document type
            continue
        props = {**common["properties"], **s["properties"]}
        out[s["$id"]] = Schema(
            name=s["$id"],
            required=list(dict.fromkeys(common["required"] + s["required"])),
            properties=props,
            id_pattern=re.compile(s["x-id-pattern"]),
            final_statuses=s["x-final-statuses"],
            sections=s["x-sections"],
            section_rules=s["x-section-rules"],
            raw=s,
        )
    return out


def id_regex(schemas: dict[str, Schema]) -> re.Pattern:
    """One unanchored regex that finds any aljal id inside text. The name of a draft or an attachment is no id: the
    handle at the end of an ONB or OFF id takes dots and hyphens, so it would take the rest of the file name too."""
    parts = [s.id_pattern.pattern.strip("^$") for s in schemas.values()]
    return re.compile(r"(?<![A-Za-z0-9-])(?<!drafts/)(?<!attachments/)(?:" + "|".join(parts)
                      + r")(?<!\.)(?<!\.md)(?![A-Za-z0-9_-])")


# --------------------------------------------------------------------------- checks

def is_date(text: str) -> bool:
    """A real day written YYYY-MM-DD (fromisoformat alone also takes 20261124)."""
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) and dt.date.fromisoformat(text))
    except ValueError:
        return False


def _check_value(key: str, value, spec: dict, template: bool) -> list[str]:
    if template and isinstance(value, str) and PLACEHOLDER.search(value):
        return []
    if template and isinstance(value, list) and any(isinstance(v, str) and PLACEHOLDER.search(v) for v in value):
        return []
    errs = []
    t = spec.get("type")
    if "const" in spec and value != spec["const"]:
        return [f"{key}: must be {spec['const']!r}, got {value!r}"]
    if t == "string":
        if not isinstance(value, str):
            return [f"{key}: must be a string, got {value!r}" + (" (quote it)" if isinstance(value, int) else "")]
        if "enum" in spec and value not in spec["enum"]:
            errs.append(f"{key}: {value!r} is not one of {spec['enum']}")
        if "pattern" in spec and not re.search(spec["pattern"], value):
            errs.append(f"{key}: {value!r} does not match {spec['pattern']}")
        if spec.get("format") == "date":
            if not is_date(value):
                errs.append(f"{key}: {value!r} is not a YYYY-MM-DD date")
    elif t == "integer":
        if isinstance(value, str) and re.fullmatch(r"\d+", value):
            return [f"{key}: remove the quotes around the number ({key}: {value})"]
        if isinstance(value, bool) or not isinstance(value, int):
            return [f"{key}: must be a whole number without commas or units (3780000), got {value!r}"]
        if "minimum" in spec and value < spec["minimum"]:
            errs.append(f"{key}: must be at least {spec['minimum']}, got {value}")
    elif t == "boolean":
        if not isinstance(value, bool):
            errs.append(f"{key}: must be true or false, got {value!r}")
    elif t == "array":
        if not isinstance(value, list):
            return [f"{key}: must be a list, got {value!r}"]
        for i, item in enumerate(value):
            errs += _check_value(f"{key}[{i}]", item, spec.get("items", {}), template)
    return errs


def sections_of(body: str) -> dict[str, list[str]]:
    """Map each `## heading` to its content lines (sub-headings stay inside)."""
    out: dict[str, list[str]] = {}
    current = None
    in_code = False
    for line in body.split("\n"):
        if line.startswith("```"):
            in_code = not in_code
        if not in_code and line.startswith("## "):
            current = line[3:].strip()
            out[current] = []
        elif current is not None:
            out[current].append(line)
    return out


def _strip_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def check_sections(schema: Schema, body: str, template: bool) -> list[str]:
    errs = []
    secs = sections_of(body)
    for name in schema.sections:
        if name not in secs:
            errs.append(f"missing section '## {name}'")
    for name, rule in schema.section_rules.items():
        if name not in secs:
            continue
        content = _strip_html_comments("\n".join(secs[name])).split("\n")
        if "item_pattern" in rule:
            pat = re.compile(rule["item_pattern"])
            for line in content:
                s = line.rstrip()
                if not s.lstrip().startswith("- "):
                    continue
                if template and PLACEHOLDER.search(s):
                    continue
                if s.strip() == "- 없음":
                    continue
                if not pat.match(s.strip()):
                    errs.append(f"'## {name}': item does not match the required format: {s.strip()!r}")
                elif (due := re.search(r", ~(\d{4}-\d{2}-\d{2})\)$", s)) and not is_date(due.group(1)):
                    errs.append(f"'## {name}': {due.group(1)} is not a day in the calendar: {s.strip()!r}")
        if "table_header" in rule:
            errs += _check_table(name, rule, content, template)
    return errs


def _row_cells(line: str) -> list[str]:
    """Cells of `| a | b |  |`: drop one outer pipe on each side, so an empty last cell stays a cell."""
    inner = line.strip()
    inner = inner[1:] if inner.startswith("|") else inner
    inner = inner[:-1] if inner.endswith("|") else inner
    return inner.split("|")


def table_rows(content: list[str], header: list[str]) -> list[dict] | None:
    """Rows of the table whose header row equals `header`, as {column: cell}. None if no such table."""
    want = "| " + " | ".join(header) + " |"
    lines = [line.strip() for line in content]
    if want not in lines:
        return None
    rows = []
    for line in lines[lines.index(want) + 1:]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in _row_cells(line)]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        rows.append(dict(zip(header, cells)) | ({"__extra__": cells[len(header):]} if len(cells) > len(header) else {})
                    | ({"__short__": True} if len(cells) < len(header) else {}))
    return rows


def _check_table(name: str, rule: dict, content: list[str], template: bool) -> list[str]:
    header = rule["table_header"]
    rows = table_rows(content, header)
    if rows is None:
        return [f"'## {name}': table header must be exactly: | " + " | ".join(header) + " |"]
    errs = []
    for i, row in enumerate(rows, start=1):
        if template and any(PLACEHOLDER.search(v) for v in row.values() if isinstance(v, str)):
            continue
        if "__extra__" in row or "__short__" in row:
            errs.append(f"'## {name}' row {i}: needs exactly {len(header)} cells")
            continue
        for col, pattern in rule.get("column_patterns", {}).items():
            if not re.match(pattern, row[col]):
                errs.append(f"'## {name}' row {i} ({row[header[0]]}): '{col}' cell {row[col]!r} does not match {pattern}")
    return errs


@dataclass
class Doc:
    path: Path
    data: dict
    body: str
    template: bool


def is_template(path: Path) -> bool:
    # only the folder that directly holds the file counts; a company repo living under
    # some ~/templates/ directory must still get full record checks
    return path.parent.name == "templates"


# the registers a company makes once; templates name them
MADE_ONCE = {"INV-SAAS": 'saas-inventory --title "SaaS 목록"', "INV-PEOPLE": 'people --title "구성원"'}


def _unreadable(e: Exception) -> str:
    return "file is not UTF-8: save it again as UTF-8" if isinstance(e, UnicodeDecodeError) else f"file cannot be read: {e}"


def check_file(path: Path, schemas: dict[str, Schema]) -> tuple[Doc | None, list[str]]:
    template = is_template(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:   # one bad file must not stop every other check
        return None, [_unreadable(e)]
    try:
        data, body, _ = parse_frontmatter(text)
    except FrontmatterError as e:
        return None, [str(e)]
    doc_type = data.get("type")
    if doc_type not in schemas:
        return None, [f"type: unknown document type {doc_type!r}; one of {sorted(schemas)}"]
    schema = schemas[doc_type]
    errs = []
    # `key: []` on a field that is no list, and `key: ""` on a number or list field, mean "empty" like `key:`.
    for k, v in data.items():
        t = schema.properties.get(k, {}).get("type")
        if (v == [] and t != "array") or (v == "" and t in ("integer", "array", "boolean")):
            data[k] = None
    for key in schema.required:
        if key not in data or data[key] in (None, "", []) and not (template and key in data):
            errs.append(f"{key}: required field is missing or empty")
    for key, value in data.items():
        if key not in schema.properties:
            errs.append(f"{key}: unknown field (allowed: {', '.join(schema.properties)})")
            continue
        if value is None:
            continue
        errs += _check_value(key, value, schema.properties[key], template)
    errs += check_sections(schema, body, template)
    for a, b in schema.raw.get("x-distinct", []):
        if data.get(a) and data.get(a) == data.get(b) and not (template and PLACEHOLDER.search(str(data.get(a)))):
            errs.append(f"{b}: must be a different person from {a} ({data.get(a)})")
    if not template:
        if doc_type == "people":
            errs += check_shared_ids(schema, body)
        errs += check_conditional(schema, data)
        errs += check_title_excludes(schema, data)
        for m in PLACEHOLDER.finditer(text):
            errs.append(f"unfilled placeholder {m.group(0)}")
            break
        doc_id = data.get("id")
        if isinstance(doc_id, str):
            if not schema.id_pattern.match(doc_id):
                errs.append(f"id: {doc_id!r} does not match {schema.id_pattern.pattern}")
            if path.stem != doc_id:
                errs.append(f"file name must be {doc_id}.md")
            stamp = re.search(r"-(\d{8})(?:-|$)", doc_id) if "{date}" in schema.raw.get("x-id-format", "") else None
            if stamp and isinstance(data.get("date"), str) and data["date"].replace("-", "") != stamp.group(1):
                errs.append(f"date: {data['date']} must be the day in the id ({stamp.group(1)})")
        status = data.get("status")
        if (data.get("created_by") == "agent" and status in schema.final_statuses
                and not data.get("reviewed_by")):
            errs.append(f"status: an agent-written document cannot be '{status}' "
                        f"until a person sets reviewed_by (policy.yaml: review-before-final)")
    return Doc(path, data, body, template), errs


def check_shared_ids(schema: Schema, body: str) -> list[str]:
    """Two people of the register with one chat id: the bot cannot tell them apart, so one could approve as the other.
    Who left does not count (up to the last working day in `퇴사 <날짜>` they are current, as in bot/people.py), and one
    person may have two rows."""
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()   # in Korea

    def left(status: str) -> bool:
        day = status.removeprefix("퇴사").strip()
        return status.startswith("퇴사") and not (is_date(day) and today <= day)
    header = schema.section_rules["목록"]["table_header"]
    rows = [r for r in table_rows(sections_of(body).get("목록", []), header) or []
            if not left(r.get("상태", ""))]
    errs = []
    for column in (c for c in header if c.endswith(" ID")):
        who: dict[str, dict[str, None]] = {}
        for r in rows:
            if r.get(column):
                who.setdefault(r[column], {})[r["핸들"]] = None
        errs += [f"'## 목록': {', '.join(handles)} have the same {column} ({i}); write each person's own"
                 for i, handles in who.items() if len(handles) > 1]
    return errs


def check_conditional(schema: Schema, data: dict) -> list[str]:
    """Schema rules that depend on other fields.

    x-required-when: [{"field": "status", "in": ["blocked"], "require": ["blocked_reason"]}]
        optional "when_status": ["recorded"] -- only then (a draft may still be missing it)
    x-require-equal: [["decided_by", "approver"]]   # when decided_by is set it must equal approver
    """
    errs = []
    for rule in schema.raw.get("x-required-when", []):
        value = data.get(rule["field"])
        if "when_status" in rule and data.get("status") not in rule["when_status"]:
            continue
        if value in rule["in"]:
            also = f" and status is {data.get('status')}" if "when_status" in rule else ""
            for f in rule["require"]:
                if data.get(f) in (None, "", []):
                    errs.append(f"{f}: required when {rule['field']} is {value}{also}")
    for a, b in schema.raw.get("x-require-equal", []):
        if data.get(a) and data.get(b) and data[a] != data[b]:
            errs.append(f"{a}: must be {b} ({data[b]}), got {data[a]}")
    return errs


def check_title_excludes(schema: Schema, data: dict) -> list[str]:
    """x-title-excludes: ["amount"] -- the title must not repeat these fields.

    The morning brief prints the title next to the field, so a title like
    "카페 18,500원" shows the amount twice ("18,500원 18,500원").
    """
    errs = []
    title = str(data.get("title") or "")
    for f in schema.raw.get("x-title-excludes", []):
        v = data.get(f)
        if not isinstance(v, int) or isinstance(v, bool) or v < 1000:
            continue  # small numbers ("2대") would match by accident
        if re.search(rf"(?<![\d,])({v:,}|{v})(?![\d,])", title):
            errs.append(f"title: do not repeat {f} ({v:,}) in the title; it is its own field")
    return errs


def records_root(path: Path) -> Path | None:
    """The nearest ancestor directory named `records` (None when there is none)."""
    return next((p for p in path.parents if p.name == "records"), None)


def _groups(docs: list[Doc]) -> list[list[Doc]]:
    groups: dict[Path | None, list[Doc]] = {}
    for d in docs:
        if not d.template:
            groups.setdefault(records_root(d.path), []).append(d)
    return list(groups.values())


def check_references(docs: list[Doc], schemas: dict[str, Schema]) -> dict[Path, list[str]]:
    """Ids must be unique and every id mentioned in a record must exist.

    Both checks run per records root: `examples/records/` and a company's `records/`
    are separate id spaces, so the default run over both does not mix them.
    """
    out: dict[Path, list[str]] = {}
    for records in _groups(docs):
        for path, errs in _check_group(records, schemas).items():
            out.setdefault(path, []).extend(errs)
        for path, errs in check_duplicate_expenses(records)[0].items():
            out.setdefault(path, []).extend(errs)
    return out


# 국세청 전자세금계산서 승인번호: YYYYMMDD-NNNNNNNN-XXXXXXXX, unique across all issuers
NTS_INVOICE_NO = re.compile(r"^\d{8}-?\d{8}-?[0-9A-Za-z]{8}$")


def invoice_key(data: dict) -> tuple:
    """What makes two invoice numbers the same document: a 국세청 approval number alone,
    any other invoice number together with its merchant (two vendors may both have INV-0001)."""
    raw = str(data.get("invoice_no") or "").strip()
    no = re.sub(r"[\s-]", "", raw).upper()
    if NTS_INVOICE_NO.match(raw):
        return ("nts", no)
    merchant = re.sub(r"\(주\)|㈜|주식회사|유한회사|\(유\)", "", str(data.get("merchant") or "").lower())
    return ("invoice", no, re.sub(r"[^0-9a-z가-힣]", "", merchant))


def norm_approval(v) -> str:
    """A card approval number as it is compared, however the card company wrote it (="41000001", 41-000001,
    41000001(신용)); Excel drops leading zeros when it reads one as a number. "" when nobody can tell which it is:
    masked (4100****) or without a digit (-, 없음)."""
    v = str(v or "")
    s = "" if "*" in v else re.sub(r"[^0-9A-Za-z]", "", re.sub(r"\.0+$", "", v.strip()))
    return s.lstrip("0") if re.search(r"\d", s) else ""


def same_approval(a: dict, b: dict) -> bool:
    """Whether two expenses hold the same card approval: the number and the card's last 4 digits. Where a receipt
    masks them (one has none), the number with the same amount and day: numbers repeat between cards."""
    no = norm_approval(a.get("approval_no"))
    if not no or no != norm_approval(b.get("approval_no")):
        return False
    if a.get("card_last4") and b.get("card_last4"):
        return str(a["card_last4"]) == str(b["card_last4"])
    return a.get("amount") == b.get("amount") and str(a.get("date")) == str(b.get("date"))


def check_duplicate_expenses(records: list[Doc]) -> tuple[dict[Path, list[str]], dict[Path, list[str]]]:
    """(errors, warnings) for expenses that record the same payment twice.

    The same receipt image (sha256), the same card approval (`same_approval`)
    or the same invoice (`invoice_key`) is an error. The same date, amount and merchant
    is only a warning: two coffees on one day are real.
    """
    errors: dict[Path, list[str]] = {}
    warnings: dict[Path, list[str]] = {}
    seen: dict[tuple, str] = {}
    approvals: dict[str, list[dict]] = {}
    expenses = sorted((d for d in records if d.data.get("type") == "expense"), key=lambda d: str(d.data.get("id")))
    for d in expenses:
        x = d.data
        keys = []
        if x.get("sha256"):
            keys.append((errors, ("sha256", x["sha256"]), "the same receipt image (sha256) as"))
        if no := norm_approval(x.get("approval_no")):
            first = next((e for e in approvals.get(no, []) if same_approval(e, x)), None)
            if first:
                by = "card_last4" if first.get("card_last4") and x.get("card_last4") else "amount + date"
                errors.setdefault(d.path, []).append(
                    f"duplicate: the same card approval (approval_no + {by}) as {first.get('id')}")
            approvals.setdefault(no, []).append(x)
        if x.get("invoice_no"):
            keys.append((errors, invoice_key(x), "the same invoice (invoice_no) as"))
        if x.get("date") and x.get("amount") is not None and x.get("merchant"):
            keys.append((warnings, ("same", x["date"], x["amount"], x["merchant"]),
                         "the same date, amount and merchant as"))
        for bucket, key, what in keys:
            if key in seen:
                bucket.setdefault(d.path, []).append(f"duplicate: {what} {seen[key]}")
            else:
                seen[key] = x.get("id")
    return errors, warnings


def _check_group(records: list[Doc], schemas: dict[str, Schema]) -> dict[Path, list[str]]:
    out: dict[Path, list[str]] = {}
    known: dict[str, Path] = {}
    for d in records:
        i = d.data.get("id")
        if not isinstance(i, str):
            continue
        if i in known:
            out.setdefault(d.path, []).append(f"id: {i} is already used by {known[i]}")
        else:
            known[i] = d.path
    rx = id_regex(schemas)
    for d in records:
        own = d.data.get("id")
        text = json.dumps(d.data, ensure_ascii=False) + "\n" + _strip_html_comments(d.body)
        for ref in sorted(set(rx.findall(text))):
            if ref != own and ref not in known:
                make = MADE_ONCE.get(ref, "")
                out.setdefault(d.path, []).append(f"reference {ref} does not exist in the records" + (
                    f"; make it: python3 scripts/new.py {make} --owner @<handle> --by human" if make else ""))
    return out


def check_memory(path: Path) -> list[str]:
    """Errors of a team memory file (records/memory.md): one `- text (@handle, YYYY-MM-DD)` line per entry."""
    errs, entries = [], 0
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return [_unreadable(e)]
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    for n, line in enumerate(text.split("\n"), start=1):
        line = line.rstrip()
        if not line.strip() or line.startswith("#"):
            continue
        m = MEMORY_LINE.match(line)
        if not m:
            errs.append(f"line {n}: expected '- <text> (@handle, YYYY-MM-DD)', got {line[:80]!r}")
            continue
        entries += 1
        try:
            dt.date.fromisoformat(m["date"])
        except ValueError:
            errs.append(f"line {n}: {m['date']} is not a date")
        if len(m["text"]) > MEMORY_MAX_TEXT:
            errs.append(f"line {n}: at most {MEMORY_MAX_TEXT} characters of text ({len(m['text'])})")
    if entries > MEMORY_MAX_ENTRIES:
        errs.append(f"at most {MEMORY_MAX_ENTRIES} lines ({entries}); remove old ones")
    return errs


def collect(paths: list[str]) -> list[Path]:
    files = []
    for p in paths:
        path = Path(p)
        if not path.is_absolute():
            path = (Path.cwd() / path)
        if path.is_dir():
            files += [f for f in sorted(path.rglob("*.md")) if f.name not in SKIP_NAMES or is_memory_file(f)]
        elif path.is_file():
            files.append(path)
    return files


def check(paths: list[str], schemas: dict[str, Schema] | None = None
          ) -> tuple[dict[Path, list[str]], dict[Path, list[str]]]:
    """(errors, warnings) for every document under `paths`. Warnings never fail a run.
    Ids and duplicates are checked against the whole records folder, even when `paths` names one file of it."""
    schemas = schemas or load_schemas()
    errors: dict[Path, list[str]] = {}
    warnings: dict[Path, list[str]] = {}
    docs = []
    for f in collect(paths):
        if is_memory_file(f):
            if errs := check_memory(f):
                errors[f] = errs
            continue
        doc, errs = check_file(f, schemas)
        if errs:
            errors[f] = errs
        if doc:
            docs.append(doc)
    asked = {d.path.resolve() for d in docs}
    for root in {records_root(d.path) for d in docs if not d.template} - {None}:
        for f in collect([str(root)]):
            if f.resolve() not in asked and not is_memory_file(f):
                doc, _ = check_file(f, schemas)
                if doc:
                    docs.append(doc)
    for path, errs in check_references(docs, schemas).items():
        if path.resolve() in asked:
            errors.setdefault(path, []).extend(errs)
    for records in _groups(docs):
        for path, warns in check_duplicate_expenses(records)[1].items():
            if path.resolve() in asked:
                warnings.setdefault(path, []).extend(warns)
    return errors, warnings


def run(paths: list[str], schemas: dict[str, Schema] | None = None) -> dict[Path, list[str]]:
    return check(paths, schemas)[0]


class Validator:
    """The same checks as `check`, for a long-running caller (the bot) that writes a few files at a time.

    Every record is parsed once and read again only when its size or mtime changed (or the caller names it),
    so one write costs its own files plus the cross-file rules (unique ids, references, duplicate expenses)
    over the parsed rest. `hold` names files another write is still changing: they count as their last
    checked version, or as absent when this validator has not seen them yet."""

    def __init__(self, schemas: dict[str, Schema] | None = None):
        self.schemas = schemas or load_schemas()
        self._roots: dict[Path, dict[Path, tuple[tuple, Doc | None, list[str]]]] = {}

    @staticmethod
    def _key(path: Path) -> tuple | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def errors(self, records: Path | str, paths: list[Path], hold: list[Path] = ()
               ) -> dict[Path, list[str]]:
        """{path: errors} of `paths` (only those with errors), checked against every record under `records`."""
        root = Path(records).resolve()
        cache = self._roots.setdefault(root, {})
        want = {Path(p).resolve(): Path(p) for p in paths}
        held = {Path(p).resolve() for p in hold} - set(want)
        seen = set()
        for f in collect([str(root)]):
            if is_memory_file(f):
                continue
            if f in held:
                if f in cache:
                    seen.add(f)
                continue
            key = self._key(f)
            if key is None:
                continue
            seen.add(f)
            cached = cache.get(f)
            if cached is None or cached[0] != key or f in want:
                cache[f] = (key, *check_file(f, self.schemas))
        for f in list(cache):
            if f not in seen and f not in held:
                del cache[f]
        refs = check_references([doc for _, doc, _ in cache.values() if doc], self.schemas)
        out: dict[Path, list[str]] = {}
        for resolved, given in want.items():
            if is_memory_file(resolved):
                errs = check_memory(resolved) if resolved.exists() else []
            elif resolved in cache:
                errs = list(cache[resolved][2]) + refs.get(resolved, [])
            else:
                errs = ["file does not exist under " + str(root)]
            if errs:
                out[given] = errs
        return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*", help="files or directories (default: templates examples records)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    paths = args.paths or [str(ROOT / p) for p in DEFAULT_PATHS if (ROOT / p).exists()]
    checked = collect(paths)
    errors, warnings = check(paths)

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(Path.cwd()))
        except ValueError:
            return str(p)

    if args.format == "json":
        print(json.dumps({"checked": len(checked), "ok": not errors,
                          "errors": {rel(p): e for p, e in errors.items()},
                          "warnings": {rel(p): w for p, w in warnings.items()}}, ensure_ascii=False, indent=2))
    else:
        for p, errs in errors.items():
            for e in errs:
                print(f"{rel(p)}: {e}")
        for p, warns in warnings.items():
            for w in warns:
                print(f"{rel(p)}: warning: {w}")
        n = sum(len(e) for e in errors.values())
        print(f"{len(checked)} files checked, {n} errors" if n else f"{len(checked)} files checked, ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
