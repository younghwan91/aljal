#!/usr/bin/env python3
"""Validate aljalttak documents.

Checks, for every Markdown file under the given paths:
  - frontmatter against schemas/<type>.schema.json (+ schemas/_common.schema.json)
  - required `## ` sections and per-section line rules (action items, tables)
  - records only: id matches the file name, no leftover {{placeholders}},
    ids are unique, referenced ids exist, and an agent-written document
    cannot reach a final status without `reviewed_by`

Id uniqueness and references are checked per records root (the nearest
ancestor directory named `records`), so `examples/records/` and a company's
`records/` never collide or resolve each other's ids.

Files under a `templates/` directory are checked in template mode: keys and
sections must exist, values may still be {{placeholders}}.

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
SKIP_NAMES = {"README.md"}


# --------------------------------------------------------------------------- frontmatter

class FrontmatterError(ValueError):
    pass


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
    """Parse the flat YAML subset aljalttak uses. Returns (data, body, body_start_line)."""
    lines = text.split("\n")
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
            data[list_key].append(_scalar(_strip_comment(item.group(1))))
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if not m:
            raise FrontmatterError(f"line {n}: expected 'key: value', got {line!r}")
        key, raw = m.group(1), _strip_comment(m.group(2)).strip()
        if key in data:
            raise FrontmatterError(f"line {n}: duplicate key {key!r}")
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
    """One unanchored regex that finds any aljalttak id inside text."""
    parts = [s.id_pattern.pattern.strip("^$") for s in schemas.values()]
    return re.compile(r"(?<![A-Za-z0-9-])(?:" + "|".join(parts) + r")(?![A-Za-z0-9_-])")


# --------------------------------------------------------------------------- checks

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
            return [f"{key}: must be a string, got {value!r}"]
        if "enum" in spec and value not in spec["enum"]:
            errs.append(f"{key}: {value!r} is not one of {spec['enum']}")
        if "pattern" in spec and not re.search(spec["pattern"], value):
            errs.append(f"{key}: {value!r} does not match {spec['pattern']}")
        if spec.get("format") == "date":
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                errs.append(f"{key}: {value!r} is not a YYYY-MM-DD date")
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
        if "table_header" in rule:
            errs += _check_table(name, rule, content, template)
    return errs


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
        cells = [c.strip() for c in line.strip("|").split("|")]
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


def check_file(path: Path, schemas: dict[str, Schema]) -> tuple[Doc | None, list[str]]:
    template = is_template(path)
    text = path.read_text(encoding="utf-8")
    try:
        data, body, _ = parse_frontmatter(text)
    except FrontmatterError as e:
        return None, [str(e)]
    doc_type = data.get("type")
    if doc_type not in schemas:
        return None, [f"type: unknown document type {doc_type!r}; one of {sorted(schemas)}"]
    schema = schemas[doc_type]
    errs = []
    # `key:` with nothing after it parses as []; for a non-list field that means "empty"
    for k, v in data.items():
        if v == [] and schema.properties.get(k, {}).get("type") != "array":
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
        for m in PLACEHOLDER.finditer(text):
            errs.append(f"unfilled placeholder {m.group(0)}")
            break
        doc_id = data.get("id")
        if isinstance(doc_id, str):
            if not schema.id_pattern.match(doc_id):
                errs.append(f"id: {doc_id!r} does not match {schema.id_pattern.pattern}")
            if path.stem != doc_id:
                errs.append(f"file name must be {doc_id}.md")
        status = data.get("status")
        if (data.get("created_by") == "agent" and status in schema.final_statuses
                and not data.get("reviewed_by")):
            errs.append(f"status: an agent-written document cannot be '{status}' "
                        f"until a person sets reviewed_by (policy.yaml: review-before-final)")
    return Doc(path, data, body, template), errs


def records_root(path: Path) -> Path | None:
    """The nearest ancestor directory named `records` (None when there is none)."""
    return next((p for p in path.parents if p.name == "records"), None)


def check_references(docs: list[Doc], schemas: dict[str, Schema]) -> dict[Path, list[str]]:
    """Ids must be unique and every id mentioned in a record must exist.

    Both checks run per records root: `examples/records/` and a company's `records/`
    are separate id spaces, so the default run over both does not mix them.
    """
    groups: dict[Path | None, list[Doc]] = {}
    for d in docs:
        if not d.template:
            groups.setdefault(records_root(d.path), []).append(d)
    out: dict[Path, list[str]] = {}
    for records in groups.values():
        for path, errs in _check_group(records, schemas).items():
            out.setdefault(path, []).extend(errs)
    return out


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
                out.setdefault(d.path, []).append(f"reference {ref} does not exist in the checked files")
    return out


def collect(paths: list[str]) -> list[Path]:
    files = []
    for p in paths:
        path = Path(p)
        if not path.is_absolute():
            path = (Path.cwd() / path)
        if path.is_dir():
            files += [f for f in sorted(path.rglob("*.md")) if f.name not in SKIP_NAMES]
        elif path.is_file():
            files.append(path)
    return files


def run(paths: list[str], schemas: dict[str, Schema] | None = None) -> dict[Path, list[str]]:
    schemas = schemas or load_schemas()
    errors: dict[Path, list[str]] = {}
    docs = []
    for f in collect(paths):
        doc, errs = check_file(f, schemas)
        if errs:
            errors[f] = errs
        if doc:
            docs.append(doc)
    for path, errs in check_references(docs, schemas).items():
        errors.setdefault(path, []).extend(errs)
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*", help="files or directories (default: templates examples records)")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)
    paths = args.paths or [str(ROOT / p) for p in DEFAULT_PATHS if (ROOT / p).exists()]
    checked = collect(paths)
    errors = run(paths)

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(Path.cwd()))
        except ValueError:
            return str(p)

    if args.format == "json":
        print(json.dumps({"checked": len(checked), "ok": not errors,
                          "errors": {rel(p): e for p, e in errors.items()}}, ensure_ascii=False, indent=2))
    else:
        for p, errs in errors.items():
            for e in errs:
                print(f"{rel(p)}: {e}")
        n = sum(len(e) for e in errors.values())
        print(f"{len(checked)} files checked, {n} errors" if n else f"{len(checked)} files checked, ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
