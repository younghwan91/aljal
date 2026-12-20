#!/usr/bin/env python3
"""Roles of the AI team: `roles/<name>/role.toml` (settings) and `role.md` (job description).

    python3 scripts/org.py lead          # print the loaded role as JSON

`load_role(root, name)` reads `root/roles/<name>/` when `root/roles` exists, otherwise the roles
shipped with the kit. Defaults are filled in; any problem raises `OrgError`.
Standard library only.
"""
from __future__ import annotations

import copy
import json
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate  # noqa: E402

KIT = Path(__file__).resolve().parent.parent

ROLE_DEFAULTS: dict = {
    "effort": "medium",
    "skills": [],
    "workspace": "none",
    "memory": {"team_notes": "read_write", "company_read": True},
    "context": {
        "recent_turns": 20,
        "max_input_tokens": 40000,
        "summary_model": "claude-haiku-5-5",
        "summary_schema": ["결정", "바뀐 파일", "남은 일", "막힌 것", "근거 ID·경로"],
    },
}

LEAD_ONLY: tuple[str, ...] = ("assign", "forward", "ask_team", "report", "discuss", "conclude")


class OrgError(ValueError):
    pass


def role_schema(root: Path) -> dict:
    path = root / "schemas" / "role.schema.json"
    if not path.is_file():
        path = KIT / "schemas" / "role.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _walk(data: dict, spec: dict, prefix: str) -> list[str]:
    errs = []
    props = spec.get("properties", {})
    for key in data:
        if key not in props:
            errs.append(f"{prefix}{key}: unknown key (allowed: {', '.join(props)})")
    for key, sub in props.items():
        if key not in data:
            continue
        if sub.get("type") == "object":
            if not isinstance(data[key], dict):
                errs.append(f"{prefix}{key}: must be a table, got {data[key]!r}")
            else:
                errs += _walk(data[key], sub, f"{prefix}{key}.")
        else:
            errs += validate._check_value(f"{prefix}{key}", data[key], sub, False)
    return errs


def role_errors(data: dict, schema: dict, name: str) -> list[str]:
    """Problems of one role.toml (already parsed); an empty list means it is fine."""
    errs = [f"{k}: required" for k in schema.get("required", []) if k not in data]
    tools = data.get("tools")
    if isinstance(tools, list):
        if not tools:
            errs.append("tools: must list at least one tool")
        if name != "lead":
            for tool in tools:
                if tool in schema.get("x-lead-only", LEAD_ONLY):
                    errs.append(f"tools: {tool!r} is for the lead only, role {name!r} cannot list it")
    lead_only = set(schema.get("x-lead-only", LEAD_ONLY))
    # lead-only names are not in the tool enum: report them once, as the lead-only error above
    scrubbed = dict(data)
    if isinstance(tools, list):
        scrubbed["tools"] = [t for t in tools if not (isinstance(t, str) and t in lead_only)]
    errs += _walk(scrubbed, schema, "")
    return errs


def load_role(root: Path, name: str) -> dict:
    roles = root / "roles" if (root / "roles").is_dir() else KIT / "roles"
    folder = roles / name
    toml_path = folder / "role.toml"
    if not toml_path.is_file():
        raise OrgError(f"role {name!r}: {toml_path} not found")
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as e:
        raise OrgError(f"role {name!r}: cannot read role.toml: {e}") from e
    errs = role_errors(data, role_schema(root), name)
    if errs:
        raise OrgError(f"role {name!r}: " + "; ".join(errs))
    md = folder / "role.md"
    text = md.read_text(encoding="utf-8") if md.is_file() else ""
    out = copy.deepcopy(ROLE_DEFAULTS)
    for key, value in data.items():
        if isinstance(value, dict):
            out[key].update(value)
        else:
            out[key] = value
    out["name"] = name
    out["text"] = text
    return out


if __name__ == "__main__":
    print(json.dumps(load_role(KIT, sys.argv[1]), ensure_ascii=False, indent=2))
