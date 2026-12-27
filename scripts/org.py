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
import re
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
        "recent_turns": 20,        # most messages sent raw; past it, older turns are summarized down to the newest 10
        "max_input_tokens": 40000,
        "summary_model": "claude-haiku-5-5",
        "summary_schema": ["결정", "바뀐 파일", "남은 일", "막힌 것", "근거 ID·경로"],
    },
}

LEAD_ONLY: tuple[str, ...] = ("assign", "forward", "ask_team", "decline_request", "report", "discuss", "bring",
                             "conclude", "agree")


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


# ---- org settings from aljal.toml: [company], [[team]], [[staff]] ----

HANDLE = re.compile(r"^@[A-Za-z0-9_.-]+$")
CHANNEL = re.compile(r"[0-9]+")   # a Discord channel id (team mode is Discord only)
MAX_MEMBERS, MAX_TOOLS, MAX_SPONSORED = 3, 20, 5
TURN_USD = 0.12   # what a staff turn is taken to cost before any has run (bot/dispatcher.py TURN_COST_DEFAULT)


def label(name: str, team: str, role_name: str, title: str) -> str:
    """The name people see: `aljal (Secretary · Lead)`, `Mika (Marketing · Marketer)`. One format for every role
    and language (`role_name` is kept for callers); the old `{team}장` form only read right for Korean team names."""
    return f"{name} ({team} · {title})"


def _skills_dir(root: Path) -> Path:
    return root / "skills" if (root / "roles").is_dir() else KIT / "skills"


def load(cfg: dict, root: Path) -> dict:
    """Teams, staff and their roles from the merged config. Problems found while reading go to `errors`."""
    errors: list[str] = []
    company = cfg.get("company") or {}
    if not isinstance(company, dict):
        errors.append(f"company: must be a table ([company]), got {company!r}")
        company = {}
    teams_raw, staff_raw = cfg.get("team") or [], cfg.get("staff") or []
    owners = company.get("owners") or []
    if not isinstance(owners, list) or not all(isinstance(o, str) for o in owners):
        errors.append(f"company.owners: must be a list of @handles, got {owners!r}")
        owners = []
    if not isinstance(company.get("leads_channel", ""), str):
        errors.append(f"company.leads_channel: must be a string, got {company['leads_channel']!r}")
        company = {**company, "leads_channel": ""}
    company_day = company.get("budget_usd_per_day", 10.0)   # all teams together
    if isinstance(company_day, bool) or not isinstance(company_day, (int, float)) or company_day < 0:
        errors.append(f"company.budget_usd_per_day: must be a number of dollars, got {company_day!r}")
        company_day = 10.0
    if not isinstance(teams_raw, list) or not isinstance(staff_raw, list):
        raise OrgError("[[team]] and [[staff]] must be arrays of tables")
    skills_known = {p.name for p in _skills_dir(root).iterdir() if p.is_dir()} if _skills_dir(root).is_dir() else set()
    tool_enum = set(role_schema(root)["properties"]["tools"]["items"]["enum"])
    teams = []
    for t in teams_raw:
        if not isinstance(t, dict):
            errors.append(f"[[team]]: each entry must be a table, got {t!r}")
            continue
        tname = str(t.get("name", ""))
        team = {
            "name": tname, "channel": str(t.get("channel", "")), "lead": str(t.get("lead", "")),
            "sponsor": str(t.get("sponsor") or (owners[0] if owners else "")), "active": True,
        }
        active = t.get("active", True)   # off: checked and shown, but the bot does not run it
        if not isinstance(active, bool):
            errors.append(f"[[team]] {tname} active: must be true or false, got {active!r}")
        else:
            team["active"] = active
        for key, default in (("budget_usd_per_day", 5.0), ("budget_usd_per_project", 10.0)):
            value = t.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                errors.append(f"[[team]] {tname} {key}: must be a number of dollars, got {value!r}")
                value = default
            team[key] = float(value)
        for key in ("skills", "tools"):
            value = t.get(key, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                errors.append(f"[[team]] {tname} {key}: must be a list of names, got {value!r}")
                value = []
            team[key] = list(value)
        for skill in team["skills"]:
            if skill not in skills_known:
                errors.append(f"[[team]] {team['name']} skills: unknown skill {skill!r}")
        for tool in team["tools"]:
            if tool not in tool_enum:
                errors.append(f"[[team]] {team['name']} tools: unknown tool {tool!r}")
        teams.append(team)
    for m in staff_raw:
        if not isinstance(m, dict):
            errors.append(f"[[staff]]: each entry must be a table, got {m!r}")
    staff = [{"handle": str(m.get("handle", "")), "name": str(m.get("name", "")), "role": str(m.get("role", "")),
              "team": str(m.get("team", "")), "avatar": str(m.get("avatar", ""))}
             for m in staff_raw if isinstance(m, dict)]
    roles: dict[str, dict] = {}
    for name in sorted({m["role"] for m in staff}):
        try:
            roles[name] = load_role(root, name)
        except OrgError as e:
            errors.append(f"[[staff]] role: {e}")
    return {"owners": owners, "leads_channel": str(company.get("leads_channel", "")), "teams": teams,
            "staff": staff, "roles": roles, "budget_usd_per_day": float(company_day), "errors": errors}


def people(root: Path) -> dict[str, str]:
    """INV-PEOPLE handle -> 상태. Empty when the register does not exist."""
    path = root / "records" / "inventory" / "INV-PEOPLE.md"
    if not path.is_file():
        return {}
    try:
        _, body, _ = validate.parse_frontmatter(path.read_text(encoding="utf-8"))
    except validate.FrontmatterError:
        return {}
    header = people_header(root)
    rows = validate.table_rows(body.split("\n"), header) or []
    return {r["핸들"]: r["상태"] for r in rows if r.get("핸들")}


def people_header(root: Path) -> list[str]:
    path = root / "schemas" / "people.schema.json"
    if not path.is_file():
        path = KIT / "schemas" / "people.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))["x-section-rules"]["목록"]["table_header"]


def _tool_names(org: dict, member: dict) -> list[str]:
    names = list(org["roles"].get(member["role"], {}).get("tools", []))
    if member["role"] == "lead":
        for team in org["teams"]:
            if team["name"] == member["team"]:
                names += [t for t in team["tools"] if t not in names]
    return names


def check(org: dict, people: dict[str, str]) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors recorded by `load` come first."""
    errs, warns = list(org.get("errors", [])), []
    teams, staff = org["teams"], org["staff"]
    if teams and not org["leads_channel"]:
        errs.append("company.leads_channel: required when [[team]] is used")
    for o in org["owners"]:
        if people.get(o) != "재직":
            errs.append(f"company.owners: {o} is not 재직 in INV-PEOPLE")
    if org["leads_channel"] and not CHANNEL.fullmatch(org["leads_channel"]):
        errs.append(f"company.leads_channel: must be a Discord channel id (digits), got {org['leads_channel']!r}")
    for t in teams:
        if t["channel"] and not CHANNEL.fullmatch(t["channel"]):
            errs.append(f"[[team]] {t['name']} channel: must be a Discord channel id (digits), got {t['channel']!r}")
        elif not t["channel"] and t.get("active", True):
            errs.append(f"[[team]] {t['name']} channel: required (the Discord channel id), or set active = false")
    team_names = [t["name"] for t in teams]
    for n in team_names:
        if not n or "/" in n or "\\" in n or ".." in n or n.startswith("."):
            errs.append(f"[[team]] name: {n!r} must be one plain folder name (no / \\ .. and no leading dot)")
    for name in {n for n in team_names if team_names.count(n) > 1}:
        errs.append(f"[[team]] name: {name!r} is used twice")
    seen: set[str] = set()
    for m in staff:
        h = m["handle"]
        if not HANDLE.match(h):
            errs.append(f"[[staff]] handle: {h!r} must look like @handle")
        if h in people:
            errs.append(f"[[staff]] handle: {h} is a person in INV-PEOPLE")
        elif h in seen:
            errs.append(f"[[staff]] handle: {h} is used twice")
        seen.add(h)
        if not m["name"].strip():   # people address staff as `@name`: an empty one would match `@님`
            errs.append(f"[[staff]] {h} name: required")
        if m["team"] not in team_names:
            errs.append(f"[[staff]] {h} team: unknown team {m['team']!r}")
        if m["avatar"] and not m["avatar"].startswith("https://"):
            errs.append(f"[[staff]] {h} avatar: must start with https://")
        if m["role"] not in org["roles"] and not any(f"role {m['role']!r}" in e for e in org.get("errors", [])):
            errs.append(f"[[staff]] {h} role: unknown role {m['role']!r}")
    sponsored: dict[str, int] = {}
    for t in teams:
        n = t["name"]
        members = [m for m in staff if m["team"] == n]
        leads = [m for m in members if m["role"] == "lead"]
        if not t["lead"]:
            errs.append(f"[[team]] {n} lead: required")
        elif not any(m["handle"] == t["lead"] for m in staff):
            errs.append(f"[[team]] {n} lead: {t['lead']} is not in [[staff]]")
        elif not any(m["handle"] == t["lead"] for m in members):
            errs.append(f"[[team]] {n} lead: {t['lead']} belongs to another team")
        else:
            named = next(m for m in members if m["handle"] == t["lead"])
            if named["role"] != "lead":
                errs.append(f"[[team]] {n} lead: {t['lead']} has role {named['role']!r}, not 'lead'")
        if not leads:
            errs.append(f"[[team]] {n} lead: no staff member with role 'lead' in this team")
        if len(leads) > 1:
            errs.append(f"[[team]] {n} lead: {len(leads)} staff have role lead, want exactly one")
        elif leads and leads[0]["handle"] != t["lead"]:
            errs.append(f"[[team]] {n} lead: role lead is {leads[0]['handle']}, not {t['lead']}")
        if t["sponsor"] not in org["owners"]:
            errs.append(f"[[team]] {n} sponsor: {t['sponsor']!r} is not one of company.owners")
        sponsored[t["sponsor"]] = sponsored.get(t["sponsor"], 0) + 1
        others = [m for m in members if m["handle"] != t["lead"]]
        if others and leads and t.get("active", True) and "assign" not in _tool_names(org, leads[0]):
            warns.append(f"team {n}: the lead role lists no assign, so it cannot hand work to its members "
                         "(update roles/lead/role.toml)")
        if leads and t.get("active", True) and len([x for x in teams if x.get("active", True)]) > 1 \
                and "ask_team" not in _tool_names(org, leads[0]):
            warns.append(f"team {n}: the lead role lists no ask_team, so it cannot ask another team "
                         "(update roles/lead/role.toml)")
        if leads and t.get("active", True) and len([x for x in teams if x.get("active", True)]) > 1 \
                and not {"discuss", "conclude"} <= set(_tool_names(org, leads[0])):
            warns.append(f"team {n}: the lead role lists no discuss or conclude, so it cannot hold a discussion with "
                         "other leads (update roles/lead/role.toml)")
        if leads and t.get("active", True) and not {"board_check", "agree"} <= set(_tool_names(org, leads[0])):
            warns.append(f"team {n}: the lead role lists no board_check or agree, so it cannot check project work or "
                         "record a team agreement (update roles/lead/role.toml)")
        if leads and t.get("active", True) and "report" not in _tool_names(org, leads[0]):
            warns.append(f"team {n}: the lead role lists no report, so it cannot report finished work or ask a "
                         "decision with buttons (update roles/lead/role.toml)")
        if len(others) > MAX_MEMBERS:
            warns.append(f"team {n}: {len(others)} members besides the lead, more than {MAX_MEMBERS}")
    active = [t for t in teams if t.get("active", True)]
    for t in active:
        if t["channel"] and t["channel"] == org["leads_channel"]:
            warns.append(f"company.leads_channel is also the channel of team {t['name']}: a message there that names no "
                         "staff member goes to that team. Give the leads a channel of their own")
    days = [("company.budget_usd_per_day", org.get("budget_usd_per_day", 10.0)),
            *((f"[[team]] {t['name']} budget_usd_per_day", t["budget_usd_per_day"]) for t in active)]
    for key, usd in days if active else []:
        if usd < TURN_USD:
            warns.append(f"{key}: ${usd:.2f} is less than one staff turn is expected to cost (${TURN_USD}), so work may "
                         "never start. Raise it, or set active = false for a team that should not work")
    for who, count in sponsored.items():
        if count > MAX_SPONSORED:
            warns.append(f"sponsor {who}: sponsors {count} teams, more than {MAX_SPONSORED}")
    for m in staff:
        n = len(_tool_names(org, m))
        if n > MAX_TOOLS:
            warns.append(f"staff {m['handle']}: {n} tools, more than {MAX_TOOLS}")
    return errs, warns


def table(org: dict) -> list[dict]:
    active = {t["name"]: t.get("active", True) for t in org["teams"]}
    rows = []
    for m in org["staff"]:
        role = org["roles"].get(m["role"], {})
        rows.append({"팀": m["team"], "상태": "켬" if active.get(m["team"], True) else "꺼짐", "직원": m["handle"],
                     "이름": label(m["name"], m["team"], m["role"], role.get("title", m["role"])),
                     "직무": role.get("title", m["role"]), "도구 수": len(_tool_names(org, m))})
    return rows


if __name__ == "__main__":
    print(json.dumps(load_role(KIT, sys.argv[1]), ensure_ascii=False, indent=2))
